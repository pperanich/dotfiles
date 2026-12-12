#!/usr/bin/env python3
"""Unit tests for hermes-webhook-relay."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import hermes_webhook_relay as relay


class TestSignV2(unittest.TestCase):
    def test_sign_v2_vector(self) -> None:
        secret = "super-secret-hex"
        body = b'{"hello":"world"}'
        ts, sig = relay.sign_v2(secret, body, timestamp=1700000000)
        self.assertEqual(ts, "1700000000")
        expected = hmac.new(
            b"super-secret-hex", b'1700000000.{"hello":"world"}', hashlib.sha256
        ).hexdigest()
        self.assertEqual(sig, expected)

    def test_expand_listen_specs_ipv4_and_ipv6(self) -> None:
        self.assertEqual(
            relay.expand_listen_specs(
                ["10.0.0.1:2525", "[fd12:3456:789a:bcde::1]:2525"], "127.0.0.1:2525"
            ),
            [("10.0.0.1", 2525), ("fd12:3456:789a:bcde::1", 2525)],
        )
        args = relay.build_parser().parse_args(
            [
                "mail-bridge",
                "--listen",
                "10.0.0.1:2525",
                "--listen",
                "[fd12:3456:789a:bcde::1]:2525",
                "--target-url",
                "https://hermes.example/p/personal/webhooks/mail",
                "--secret-file",
                "/tmp/secret",
            ]
        )
        self.assertEqual(
            args.listen, ["10.0.0.1:2525", "[fd12:3456:789a:bcde::1]:2525"]
        )


class _RecordingReceiver(ThreadingHTTPServer):
    def __init__(self) -> None:
        self.received: list[tuple[dict[str, str], bytes]] = []
        self.next_status = 202

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                headers = {k.lower(): v for k, v in self.headers.items()}
                parent.received.append((headers, body))
                resp = json.dumps({"status": "accepted"}).encode("utf-8")
                self.send_response(parent.next_status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        super().__init__(("127.0.0.1", 0), Handler)


class TestAlertmanagerBridge(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.secret_path = os.path.join(self.tmpdir.name, "secret")
        with open(self.secret_path, "w", encoding="utf-8") as fh:
            fh.write("am-secret-123\n")
        self.receiver = _RecordingReceiver()
        self.recv_thread = threading.Thread(target=self.receiver.serve_forever, daemon=True)
        self.recv_thread.start()
        target_url = f"http://127.0.0.1:{self.receiver.server_address[1]}/p/ops/webhooks/alertmanager"
        handler = relay.make_alertmanager_handler(target_url, self.secret_path, max_bytes=256)
        self.bridge = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.bridge_thread = threading.Thread(target=self.bridge.serve_forever, daemon=True)
        self.bridge_thread.start()
        self.base_url = f"http://127.0.0.1:{self.bridge.server_address[1]}"

    def tearDown(self) -> None:
        self.bridge.shutdown()
        self.bridge.server_close()
        self.receiver.shutdown()
        self.receiver.server_close()
        self.tmpdir.cleanup()

    def test_health(self) -> None:
        with urllib.request.urlopen(f"{self.base_url}/health") as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(json.loads(resp.read().decode("utf-8")), {"status": "ok"})

    def test_forward_and_sign(self) -> None:
        raw = b'{"status":"firing","commonLabels":{"alertname":"HostDown"}}'
        req = urllib.request.Request(
            f"{self.base_url}/alertmanager",
            data=raw,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 202)
        self.assertEqual(len(self.receiver.received), 1)
        headers, body = self.receiver.received[0]
        self.assertEqual(body, raw)
        self.assertEqual(headers["x-webhook-event"], "alertmanager")
        ts = headers["x-webhook-timestamp"]
        expected_sig = hmac.new(
            b"am-secret-123", ts.encode("utf-8") + b"." + raw, hashlib.sha256
        ).hexdigest()
        self.assertEqual(headers["x-webhook-signature-v2"], expected_sig)

    def test_oversized_rejected(self) -> None:
        req = urllib.request.Request(
            f"{self.base_url}/alertmanager",
            data=b"x" * 300,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 413)


class TestMailBridge(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.secret_path = os.path.join(self.tmpdir.name, "secret")
        with open(self.secret_path, "w", encoding="utf-8") as fh:
            fh.write("mail-secret-456\n")
        self.receiver = _RecordingReceiver()
        self.recv_thread = threading.Thread(target=self.receiver.serve_forever, daemon=True)
        self.recv_thread.start()
        self.target_url = f"http://127.0.0.1:{self.receiver.server_address[1]}/p/personal/webhooks/mail"

    def tearDown(self) -> None:
        self.receiver.shutdown()
        self.receiver.server_close()
        self.tmpdir.cleanup()

    def test_parse_multipart_and_attachments(self) -> None:
        raw = (
            b"From: Alice <alice@example.com>\r\n"
            b"To: hermes@prestonperanich.com\r\n"
            b"Subject: Invoice\r\n"
            b"Message-ID: <abc@example.com>\r\n"
            b"MIME-Version: 1.0\r\n"
            b'Content-Type: multipart/mixed; boundary="BOUND"\r\n'
            b"\r\n"
            b"--BOUND\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"\r\n"
            b"Hello Hermes!\r\n"
            b"--BOUND\r\n"
            b"Content-Type: application/pdf; name=bill.pdf\r\n"
            b"Content-Disposition: attachment; filename=bill.pdf\r\n"
            b"\r\n"
            b"%PDF-1.4\r\n"
            b"--BOUND--\r\n"
        )
        parsed = relay.parse_rfc5322_email(raw, "alice@example.com", ["hermes@prestonperanich.com"])
        self.assertEqual(parsed["subject"], "Invoice")
        self.assertEqual(parsed["body"], "Hello Hermes!")
        self.assertEqual(parsed["attachments"], ["bill.pdf"])
        self.assertEqual(parsed["envelope_to"], ["hermes@prestonperanich.com"])

    def test_smtp_session_dot_unstuffing_and_size_limit(self) -> None:
        async def run_test() -> None:
            server = await asyncio.start_server(
                lambda r, w: relay.handle_smtp_client(
                    r, w, self.target_url, self.secret_path, max_bytes=512
                ),
                "127.0.0.1",
                0,
            )
            port = server.sockets[0].getsockname()[1]

            async def smtp_cmd(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, cmd: str | None = None) -> str:
                if cmd is not None:
                    writer.write((cmd + "\r\n").encode("utf-8"))
                    await writer.drain()
                lines = []
                while True:
                    line = (await reader.readline()).decode("utf-8")
                    lines.append(line.strip())
                    if len(line) >= 4 and line[3] == " ":
                        break
                return "\n".join(lines)

            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                self.assertTrue((await smtp_cmd(reader, writer)).startswith("220"))
                self.assertIn("250 SIZE", await smtp_cmd(reader, writer, "EHLO localhost"))
                self.assertTrue((await smtp_cmd(reader, writer, "MAIL FROM:<alice@example.com>")).startswith("250"))
                self.assertTrue((await smtp_cmd(reader, writer, "RCPT TO:<hermes@prestonperanich.com>")).startswith("250"))
                self.assertTrue((await smtp_cmd(reader, writer, "DATA")).startswith("354"))
                writer.write(
                    b"From: alice@example.com\r\n"
                    b"To: hermes@prestonperanich.com\r\n"
                    b"Subject: Dot test\r\n"
                    b"\r\n"
                    b"..leading dot\r\n"
                    b".\r\n"
                )
                await writer.drain()
                self.assertTrue((await smtp_cmd(reader, writer)).startswith("250"))

                # Oversized message triggers 552
                self.assertTrue((await smtp_cmd(reader, writer, "MAIL FROM:<alice@example.com>")).startswith("250"))
                self.assertTrue((await smtp_cmd(reader, writer, "RCPT TO:<hermes@prestonperanich.com>")).startswith("250"))
                self.assertTrue((await smtp_cmd(reader, writer, "DATA")).startswith("354"))
                writer.write(b"Subject: big\r\n\r\n" + (b"a" * 600) + b"\r\n.\r\n")
                await writer.drain()
                self.assertTrue((await smtp_cmd(reader, writer)).startswith("552"))

                # Upstream non-2xx triggers 451
                self.receiver.next_status = 500
                self.assertTrue((await smtp_cmd(reader, writer, "MAIL FROM:<alice@example.com>")).startswith("250"))
                self.assertTrue((await smtp_cmd(reader, writer, "RCPT TO:<hermes@prestonperanich.com>")).startswith("250"))
                self.assertTrue((await smtp_cmd(reader, writer, "DATA")).startswith("354"))
                writer.write(b"Subject: retry\r\n\r\nhi\r\n.\r\n")
                await writer.drain()
                self.assertTrue((await smtp_cmd(reader, writer)).startswith("451"))

                self.assertTrue((await smtp_cmd(reader, writer, "QUIT")).startswith("221"))
            finally:
                writer.close()
                await writer.wait_closed()
                server.close()
                await server.wait_closed()

        asyncio.run(run_test())
        self.assertEqual(len(self.receiver.received), 2)
        headers, body = self.receiver.received[0]
        self.assertEqual(headers["x-webhook-event"], "email")
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["body"], ".leading dot")
        ts = headers["x-webhook-timestamp"]
        expected_sig = hmac.new(
            b"mail-secret-456", ts.encode("utf-8") + b"." + body, hashlib.sha256
        ).hexdigest()
        self.assertEqual(headers["x-webhook-signature-v2"], expected_sig)


class TestPaperlessAndGlitchtipAndBackupAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.secret_path = os.path.join(self.tmpdir.name, "secret")
        self.token_path = os.path.join(self.tmpdir.name, "token")
        with open(self.secret_path, "w", encoding="utf-8") as fh:
            fh.write("probe-secret-789\n")
        with open(self.token_path, "w", encoding="utf-8") as fh:
            fh.write("tok-abc-123\n")
        self.receiver = _RecordingReceiver()
        self.recv_thread = threading.Thread(target=self.receiver.serve_forever, daemon=True)
        self.recv_thread.start()

    def tearDown(self) -> None:
        self.receiver.shutdown()
        self.receiver.server_close()
        self.tmpdir.cleanup()

    def test_paperless_digest_posts_new_docs_and_dedupes(self) -> None:
        docs_payload = {
            "results": [
                {
                    "id": 42,
                    "title": "Electric Bill",
                    "added": "2026-12-12T10:00:00Z",
                    "created": "2026-12-10",
                    "correspondent": 7,
                    "document_type": 2,
                    "tags": [9],
                    "content": "Amount due $125.00 by Dec 20",
                }
            ]
        }

        class PaperlessMock(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:
                assert self.headers.get("Authorization") == "Token tok-abc-123"
                assert self.headers.get("Host") == "paperless.example"
                if self.path.startswith("/api/documents/"):
                    body = json.dumps(docs_payload).encode()
                elif self.path.startswith("/api/correspondents/"):
                    body = json.dumps({"results": [{"id": 7, "name": "Power Co"}]}).encode()
                elif self.path.startswith("/api/document_types/"):
                    body = json.dumps({"results": [{"id": 2, "name": "Bill"}]}).encode()
                elif self.path.startswith("/api/tags/"):
                    body = json.dumps({"results": [{"id": 9, "name": "Utilities"}]}).encode()
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), PaperlessMock)
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()
        try:
            state_file = os.path.join(self.tmpdir.name, "paperless.json")
            target_url = f"http://127.0.0.1:{self.receiver.server_address[1]}/p/personal/webhooks/paperless"
            argv = [
                "paperless-digest",
                "--paperless-url",
                f"http://127.0.0.1:{mock_srv.server_address[1]}",
                "--host-header",
                "paperless.example",
                "--token-file",
                self.token_path,
                "--target-url",
                target_url,
                "--secret-file",
                self.secret_path,
                "--state-file",
                state_file,
            ]
            self.assertEqual(relay.main(argv), 0)
            self.assertEqual(len(self.receiver.received), 1)
            headers, raw = self.receiver.received[0]
            self.assertEqual(headers["x-webhook-event"], "paperless_digest")
            sent = json.loads(raw.decode("utf-8"))
            self.assertEqual(sent["count"], 1)
            self.assertEqual(sent["documents"][0]["correspondent"], "Power Co")
            self.assertEqual(sent["documents"][0]["tags"], ["Utilities"])

            # Second run with same doc ID skips POST cleanly.
            self.assertEqual(relay.main(argv), 0)
            self.assertEqual(len(self.receiver.received), 1)
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_glitchtip_watch_bootstrap_new_and_spike(self) -> None:
        current_issues = [
            {
                "id": "101",
                "shortId": "FM-101",
                "title": "Existing bug",
                "culprit": "api.rs",
                "level": "error",
                "count": "3",
                "project": {"slug": "feedme"},
                "permalink": "https://glitchtip.example/issues/101",
                "firstSeen": "2026-12-10T00:00:00Z",
                "lastSeen": "2026-12-12T00:00:00Z",
            }
        ]
        latest_event = {
            "eventID": "ev-9",
            "dateCreated": "2026-12-12T01:00:00Z",
            "release": "v0.6.1",
            "tags": [{"key": "environment", "value": "prod"}],
            "entries": [
                {
                    "type": "exception",
                    "data": {
                        "values": [
                            {
                                "type": "Panic",
                                "value": "boom",
                                "stacktrace": {
                                    "frames": [
                                        {"filename": "src/main.rs", "lineNo": 42, "function": "handle"}
                                    ]
                                },
                            }
                        ]
                    },
                }
            ],
        }

        class GlitchtipMock(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:
                assert self.headers.get("Authorization") == "Bearer tok-abc-123"
                if self.path.startswith("/api/0/organizations/feedme/issues/"):
                    body = json.dumps(current_issues).encode()
                elif self.path.endswith("/events/latest/"):
                    body = json.dumps(latest_event).encode()
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), GlitchtipMock)
        t = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        t.start()
        try:
            state_file = os.path.join(self.tmpdir.name, "glitchtip.json")
            target_url = f"http://127.0.0.1:{self.receiver.server_address[1]}/p/feedme/webhooks/glitchtip"
            argv = [
                "glitchtip-watch",
                "--glitchtip-url",
                f"http://127.0.0.1:{mock_srv.server_address[1]}",
                "--org-slug",
                "feedme",
                "--token-file",
                self.token_path,
                "--target-url",
                target_url,
                "--secret-file",
                self.secret_path,
                "--state-file",
                state_file,
            ]
            # Bootstrap seeds existing issues silently.
            self.assertEqual(relay.main(argv), 0)
            self.assertEqual(len(self.receiver.received), 0)

            # New issue + spike triggers signed webhook.
            current_issues[0]["count"] = "10"
            current_issues.append(
                {
                    "id": "102",
                    "shortId": "FM-102",
                    "title": "New crash",
                    "culprit": "sync.rs",
                    "level": "error",
                    "count": "1",
                    "project": {"slug": "feedme"},
                    "permalink": "https://glitchtip.example/issues/102",
                    "firstSeen": "2026-12-12T01:00:00Z",
                    "lastSeen": "2026-12-12T01:00:00Z",
                }
            )
            self.assertEqual(relay.main(argv), 0)
            self.assertEqual(len(self.receiver.received), 1)
            headers, raw = self.receiver.received[0]
            self.assertEqual(headers["x-webhook-event"], "glitchtip_alert")
            sent = json.loads(raw.decode("utf-8"))
            self.assertEqual(sent["count"], 2)
            triggers = {i["id"]: i["trigger"] for i in sent["issues"]}
            self.assertEqual(triggers["102"], "new")
            self.assertIn("spike", triggers["101"])
            self.assertEqual(sent["issues"][0]["latest_event"]["release"], "v0.6.1")
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_backup_audit_fresh_and_stale(self) -> None:
        dump = os.path.join(self.tmpdir.name, "all.sql.zst")
        with open(dump, "wb") as fh:
            fh.write(b"backup-data")
        now = 2_000_000_000.0
        os.utime(dump, (now - 3600.0, now - 3600.0))

        fake_disk = lambda _p: os.statvfs_result if False else type("U", (), {"total": 100 * 1024**3, "used": 40 * 1024**3, "free": 60 * 1024**3})()

        healthy = relay.collect_backup_audit(
            host_label="pp-nas1",
            units=["restic.service"],
            fresh_globs=[f"{self.tmpdir.name}:all.sql.*:26"],
            disk_paths=[self.tmpdir.name],
            max_unit_age_hours=30.0,
            now_ts=now,
            unit_inspector=lambda u: {"unit": u, "result": "success", "exit_ts": now - 7200.0},
            disk_inspector=fake_disk,
        )
        self.assertTrue(healthy["ok"])
        self.assertEqual(healthy["problems"], [])

        stale = relay.collect_backup_audit(
            host_label="pp-nas1",
            units=["restic.service"],
            fresh_globs=[f"{self.tmpdir.name}:all.sql.*:26"],
            disk_paths=[self.tmpdir.name],
            max_unit_age_hours=30.0,
            now_ts=now,
            unit_inspector=lambda u: {"unit": u, "result": "exit-code", "exit_ts": now - 40 * 3600.0},
            disk_inspector=fake_disk,
        )
        self.assertFalse(stale["ok"])
        self.assertTrue(any("exit-code" in p for p in stale["problems"]))
        self.assertEqual(relay.parse_systemd_timestamp("@1797050438"), 1797050438.0)
        self.assertEqual(relay.parse_systemd_timestamp(""), 0.0)


if __name__ == "__main__":
    unittest.main()
