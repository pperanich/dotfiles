"""Unit tests for hermes_automation.relay bridges, probes, and CLI."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from hermes_automation import timeutil
from hermes_automation.relay import alertmanager, backup_audit, cli, mail, signing


class _RecordingReceiver(ThreadingHTTPServer):
    def __init__(self) -> None:
        self.received: list[tuple[dict[str, str], bytes]] = []
        self.next_status = 202

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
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


def test_sign_v2_and_listen_specs() -> None:
    secret = "super-secret-hex"
    body = b'{"hello":"world"}'
    ts, sig = signing.sign_v2(secret, body, timestamp=1700000000)
    assert ts == "1700000000"
    expected = hmac.new(b"super-secret-hex", b'1700000000.{"hello":"world"}', hashlib.sha256).hexdigest()
    assert sig == expected

    assert signing.expand_listen_specs(
        ["10.0.0.1:2525", "[fd12:3456:789a:bcde::1]:2525"], "127.0.0.1:2525"
    ) == [("10.0.0.1", 2525), ("fd12:3456:789a:bcde::1", 2525)]

    args = cli.build_parser().parse_args(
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
    assert args.listen == ["10.0.0.1:2525", "[fd12:3456:789a:bcde::1]:2525"]


def test_alertmanager_bridge_health_forward_and_size_limit(tmp_path: Path) -> None:
    secret_path = tmp_path / "secret"
    secret_path.write_text("am-secret-123\n", encoding="utf-8")
    receiver = _RecordingReceiver()
    recv_thread = threading.Thread(target=receiver.serve_forever, daemon=True)
    recv_thread.start()
    target_url = f"http://127.0.0.1:{receiver.server_address[1]}/p/ops/webhooks/alertmanager"
    handler = alertmanager.make_alertmanager_handler(target_url, str(secret_path), max_bytes=256)
    bridge = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    bridge_thread = threading.Thread(target=bridge.serve_forever, daemon=True)
    bridge_thread.start()
    base_url = f"http://127.0.0.1:{bridge.server_address[1]}"

    try:
        with urllib.request.urlopen(f"{base_url}/health") as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8")) == {"status": "ok"}

        raw = b'{"status":"firing","commonLabels":{"alertname":"HostDown"}}'
        req = urllib.request.Request(
            f"{base_url}/alertmanager",
            data=raw,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 202

        assert len(receiver.received) == 1
        headers, body = receiver.received[0]
        assert body == raw
        assert headers["x-webhook-event"] == "alertmanager"
        ts = headers["x-webhook-timestamp"]
        expected_sig = hmac.new(b"am-secret-123", ts.encode("utf-8") + b"." + raw, hashlib.sha256).hexdigest()
        assert headers["x-webhook-signature-v2"] == expected_sig

        big_req = urllib.request.Request(
            f"{base_url}/alertmanager",
            data=b"x" * 300,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(big_req)
        assert exc_info.value.code == 413
    finally:
        bridge.shutdown()
        bridge.server_close()
        receiver.shutdown()
        receiver.server_close()


def test_mail_bridge_parse_and_smtp_session(tmp_path: Path) -> None:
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
    parsed = mail.parse_rfc5322_email(raw, "alice@example.com", ["hermes@prestonperanich.com"])
    assert parsed["subject"] == "Invoice"
    assert parsed["body"] == "Hello Hermes!"
    assert parsed["attachments"] == ["bill.pdf"]
    assert parsed["envelope_to"] == ["hermes@prestonperanich.com"]

    secret_path = tmp_path / "secret"
    secret_path.write_text("mail-secret-456\n", encoding="utf-8")
    receiver = _RecordingReceiver()
    recv_thread = threading.Thread(target=receiver.serve_forever, daemon=True)
    recv_thread.start()
    target_url = f"http://127.0.0.1:{receiver.server_address[1]}/p/personal/webhooks/mail"

    async def run_smtp() -> None:
        server = await asyncio.start_server(
            lambda r, w: mail.handle_smtp_client(r, w, target_url, str(secret_path), max_bytes=512),
            "127.0.0.1",
            0,
        )
        port = server.sockets[0].getsockname()[1]

        async def smtp_cmd(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter, cmd: str | None = None
        ) -> str:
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
            assert (await smtp_cmd(reader, writer)).startswith("220")
            assert "250 SIZE" in await smtp_cmd(reader, writer, "EHLO localhost")
            assert (await smtp_cmd(reader, writer, "MAIL FROM:<alice@example.com>")).startswith("250")
            assert (await smtp_cmd(reader, writer, "RCPT TO:<hermes@prestonperanich.com>")).startswith("250")
            assert (await smtp_cmd(reader, writer, "DATA")).startswith("354")
            writer.write(
                b"From: alice@example.com\r\n"
                b"To: hermes@prestonperanich.com\r\n"
                b"Subject: Dot test\r\n"
                b"\r\n"
                b"..leading dot\r\n"
                b".\r\n"
            )
            await writer.drain()
            assert (await smtp_cmd(reader, writer)).startswith("250")

            # Oversized -> 552
            assert (await smtp_cmd(reader, writer, "MAIL FROM:<alice@example.com>")).startswith("250")
            assert (await smtp_cmd(reader, writer, "RCPT TO:<hermes@prestonperanich.com>")).startswith("250")
            assert (await smtp_cmd(reader, writer, "DATA")).startswith("354")
            writer.write(b"Subject: big\r\n\r\n" + (b"a" * 600) + b"\r\n.\r\n")
            await writer.drain()
            assert (await smtp_cmd(reader, writer)).startswith("552")

            # Upstream 500 -> 451
            receiver.next_status = 500
            assert (await smtp_cmd(reader, writer, "MAIL FROM:<alice@example.com>")).startswith("250")
            assert (await smtp_cmd(reader, writer, "RCPT TO:<hermes@prestonperanich.com>")).startswith("250")
            assert (await smtp_cmd(reader, writer, "DATA")).startswith("354")
            writer.write(b"Subject: retry\r\n\r\nhi\r\n.\r\n")
            await writer.drain()
            assert (await smtp_cmd(reader, writer)).startswith("451")

            assert (await smtp_cmd(reader, writer, "QUIT")).startswith("221")
        finally:
            writer.close()
            await writer.wait_closed()
            server.close()
            await server.wait_closed()

    try:
        asyncio.run(run_smtp())
    finally:
        receiver.shutdown()
        receiver.server_close()

    assert len(receiver.received) == 2
    headers, body = receiver.received[0]
    assert headers["x-webhook-event"] == "email"
    assert json.loads(body.decode("utf-8"))["body"] == ".leading dot"
    ts = headers["x-webhook-timestamp"]
    expected_sig = hmac.new(b"mail-secret-456", ts.encode("utf-8") + b"." + body, hashlib.sha256).hexdigest()
    assert headers["x-webhook-signature-v2"] == expected_sig


def test_paperless_digest_posts_and_dedupes(tmp_path: Path) -> None:
    secret_path = tmp_path / "secret"
    token_path = tmp_path / "token"
    secret_path.write_text("probe-secret-789\n", encoding="utf-8")
    token_path.write_text("tok-abc-123\n", encoding="utf-8")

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
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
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

    receiver = _RecordingReceiver()
    mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), PaperlessMock)
    threading.Thread(target=receiver.serve_forever, daemon=True).start()
    threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
    try:
        state_file = tmp_path / "paperless.json"
        target_url = f"http://127.0.0.1:{receiver.server_address[1]}/p/personal/webhooks/paperless"
        argv = [
            "paperless-digest",
            "--paperless-url",
            f"http://127.0.0.1:{mock_srv.server_address[1]}",
            "--host-header",
            "paperless.example",
            "--token-file",
            str(token_path),
            "--target-url",
            target_url,
            "--secret-file",
            str(secret_path),
            "--state-file",
            str(state_file),
        ]
        assert cli.main(argv) == 0
        assert len(receiver.received) == 1
        headers, raw = receiver.received[0]
        assert headers["x-webhook-event"] == "paperless_digest"
        sent = json.loads(raw.decode("utf-8"))
        assert sent["count"] == 1
        assert sent["documents"][0]["correspondent"] == "Power Co"
        assert sent["documents"][0]["tags"] == ["Utilities"]

        assert cli.main(argv) == 0
        assert len(receiver.received) == 1
    finally:
        mock_srv.shutdown()
        mock_srv.server_close()
        receiver.shutdown()
        receiver.server_close()


def test_glitchtip_watch_bootstrap_new_and_spike(tmp_path: Path) -> None:
    secret_path = tmp_path / "secret"
    token_path = tmp_path / "token"
    secret_path.write_text("probe-secret-789\n", encoding="utf-8")
    token_path.write_text("tok-abc-123\n", encoding="utf-8")

    current_issues: list[dict[str, Any]] = [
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
                                "frames": [{"filename": "src/main.rs", "lineNo": 42, "function": "handle"}]
                            },
                        }
                    ]
                },
            }
        ],
    }

    class GlitchtipMock(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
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

    receiver = _RecordingReceiver()
    mock_srv = ThreadingHTTPServer(("127.0.0.1", 0), GlitchtipMock)
    threading.Thread(target=receiver.serve_forever, daemon=True).start()
    threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
    try:
        state_file = tmp_path / "glitchtip.json"
        target_url = f"http://127.0.0.1:{receiver.server_address[1]}/p/feedme/webhooks/glitchtip"
        argv = [
            "glitchtip-watch",
            "--glitchtip-url",
            f"http://127.0.0.1:{mock_srv.server_address[1]}",
            "--org-slug",
            "feedme",
            "--token-file",
            str(token_path),
            "--target-url",
            target_url,
            "--secret-file",
            str(secret_path),
            "--state-file",
            str(state_file),
        ]
        assert cli.main(argv) == 0
        assert len(receiver.received) == 0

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
        assert cli.main(argv) == 0
        assert len(receiver.received) == 1
        headers, raw = receiver.received[0]
        assert headers["x-webhook-event"] == "glitchtip_alert"
        sent = json.loads(raw.decode("utf-8"))
        assert sent["count"] == 2
        triggers = {i["id"]: i["trigger"] for i in sent["issues"]}
        assert triggers["102"] == "new"
        assert "spike" in triggers["101"]
        assert sent["issues"][0]["latest_event"]["release"] == "v0.6.1"
    finally:
        mock_srv.shutdown()
        mock_srv.server_close()
        receiver.shutdown()
        receiver.server_close()


def test_backup_audit_fresh_and_stale(tmp_path: Path) -> None:
    dump = tmp_path / "all.sql.zst"
    dump.write_bytes(b"backup-data")
    now = 2_000_000_000.0
    os.utime(dump, (now - 3600.0, now - 3600.0))

    class FakeUsage:
        total = 100 * 1024**3
        used = 40 * 1024**3
        free = 60 * 1024**3

    healthy = backup_audit.collect_backup_audit(
        host_label="pp-nas1",
        units=["restic.service"],
        fresh_globs=[f"{tmp_path}:all.sql.*:26"],
        disk_paths=[str(tmp_path)],
        max_unit_age_hours=30.0,
        now_ts=now,
        unit_inspector=lambda u: {"unit": u, "result": "success", "exit_ts": now - 7200.0},
        disk_inspector=lambda _p: FakeUsage(),
    )
    assert healthy["ok"] is True
    assert healthy["problems"] == []

    stale = backup_audit.collect_backup_audit(
        host_label="pp-nas1",
        units=["restic.service"],
        fresh_globs=[f"{tmp_path}:all.sql.*:26"],
        disk_paths=[str(tmp_path)],
        max_unit_age_hours=30.0,
        now_ts=now,
        unit_inspector=lambda u: {"unit": u, "result": "exit-code", "exit_ts": now - 40 * 3600.0},
        disk_inspector=lambda _p: FakeUsage(),
    )
    assert stale["ok"] is False
    assert any("exit-code" in p for p in stale["problems"])
    assert timeutil.parse_systemd_timestamp("@1797050438") == 1797050438.0
    assert timeutil.parse_systemd_timestamp("") == 0.0
