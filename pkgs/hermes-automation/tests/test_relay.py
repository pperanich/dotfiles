"""Unit tests for hermes_automation.relay bridges, probes, and CLI."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import threading
import time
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


def test_gitea_bridge_filters_preserves_comment_coalesces_and_spaces_bursts(tmp_path: Path) -> None:
    import hashlib
    import hmac

    from hermes_automation.relay import gitea as gitea_relay

    secret = "test-gitea-secret-value"
    secret_path = tmp_path / "gitea-secret"
    secret_path.write_text(secret, encoding="utf-8")

    dispatched: list[tuple[float, str, dict[str, Any], int]] = []
    dispatched_event = threading.Event()

    def fake_sender(event_name: str, body: bytes) -> tuple[int, bytes]:
        decoded = json.loads(body.decode("utf-8"))
        dispatched.append((time.monotonic(), event_name, decoded, len(body.decode("utf-8"))))
        if len(dispatched) >= 2:
            dispatched_event.set()
        return 202, b'{"status":"accepted"}'

    coalescer = gitea_relay.GiteaWebhookCoalescer(
        sender=fake_sender,
        debounce_seconds=0.08,
        max_wait_seconds=0.2,
        min_interval_seconds=0.2,
        retry_delays=(0.01,),
    )
    handler = gitea_relay.make_gitea_handler(str(secret_path), coalescer)
    bridge = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=bridge.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{bridge.server_address[1]}"

    def _post(event: str, payload: dict[str, Any], *, sig_override: str | None = None) -> int:
        raw = json.dumps(payload).encode("utf-8")
        sig = (
            sig_override
            if sig_override is not None
            else "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        )
        req = urllib.request.Request(
            f"{base}/gitea",
            data=raw,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Gitea-Event": event,
                "X-Hub-Signature-256": sig,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as err:
            return err.code

    try:
        # Bad signature rejected.
        assert _post("issues", {"action": "opened"}, sig_override="sha256=deadbeef") == 401
        # Ignored synchronize action returns 200 without queueing.
        assert (
            _post(
                "pull_request",
                {"action": "synchronize", "repository": {"full_name": "pperanich/ferro"}, "number": 1},
            )
            == 200
        )
        # Self-echo comments from hermes-bot are ignored without queueing.
        assert (
            _post(
                "issue_comment",
                {
                    "action": "created",
                    "repository": {"full_name": "pperanich/feed-me"},
                    "sender": {"login": "hermes-bot"},
                    "issue": {"number": 106, "title": "Big PR"},
                    "comment": {"id": 430, "body": "Bot self-echo"},
                },
            )
            == 200
        )

        # Burst of 4 events including huge 10KB PR body + short comment + duplicate comment.
        huge_body = "Long PR description. " * 500
        assert (
            _post(
                "pull_request",
                {
                    "action": "opened",
                    "repository": {"full_name": "pperanich/feed-me"},
                    "sender": {"login": "pperanich"},
                    "pull_request": {
                        "number": 106,
                        "title": "Big PR",
                        "state": "open",
                        "merged": False,
                        "body": huge_body,
                        "head": {"sha": "abc123def456789"},
                        "html_url": "https://gitea.prestonperanich.com/pperanich/feed-me/pulls/106",
                    },
                },
            )
            == 202
        )
        assert (
            _post(
                "pull_request_review",
                {
                    "action": "submitted",
                    "repository": {"full_name": "pperanich/feed-me"},
                    "sender": {"login": "critic"},
                    "pull_request": {
                        "number": 106,
                        "title": "Big PR",
                        "html_url": "https://gitea.prestonperanich.com/pperanich/feed-me/pulls/106",
                    },
                    "review": {"type": "APPROVED", "content": "Looks solid."},
                },
            )
            == 202
        )
        comment_payload = {
            "action": "created",
            "repository": {"full_name": "pperanich/feed-me"},
            "sender": {"login": "pperanich"},
            "issue": {
                "number": 106,
                "title": "Big PR",
                "body": huge_body,
                "html_url": "https://gitea.prestonperanich.com/pperanich/feed-me/pulls/106",
            },
            "comment": {
                "id": 431,
                "body": "CRITICAL_SHORT_COMMENT_431",
                "html_url": "https://gitea.prestonperanich.com/pperanich/feed-me/pulls/106#issuecomment-431",
            },
        }
        assert _post("issue_comment", comment_payload) == 202
        assert _post("issue_comment", comment_payload) == 202  # deduped in batch

        # Wait for first batch dispatch, then immediately send another event inside min_interval cooldown.
        deadline = time.monotonic() + 2.0
        while len(dispatched) < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(dispatched) == 1
        assert (
            _post(
                "issues",
                {
                    "action": "opened",
                    "repository": {"full_name": "pperanich/ferro"},
                    "sender": {"login": "pperanich"},
                    "issue": {"number": 55, "title": "Follow-up issue", "state": "open", "body": "New"},
                },
            )
            == 202
        )
        assert dispatched_event.wait(timeout=2.0)
    finally:
        bridge.shutdown()
        bridge.server_close()
        coalescer.close()

    t1, ev1, batch1, size1 = dispatched[0]
    t2, ev2, batch2, _size2 = dispatched[1]
    assert ev1 == "gitea-batch"
    assert batch1["count"] == 3  # opened + review + deduped comment
    assert size1 <= gitea_relay.DEFAULT_MAX_BATCH_CHARS
    comment_ev = next(e for e in batch1["events"] if e["event"] == "issue_comment")
    assert comment_ev["comment_body"] == "CRITICAL_SHORT_COMMENT_431"
    pr_ev = next(e for e in batch1["events"] if e["event"] == "pull_request")
    assert "comment_body" not in pr_ev
    assert "comment_id" not in pr_ev
    assert ev2 == "issues"
    assert batch2["count"] == 1
    assert (t2 - t1) >= 0.16


def test_backup_audit_launchd_and_status_file(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    status_ok = tmp_path / "restic-gdrive.status"
    status_ok.write_text("exit_code=0\ntimestamp=2033-05-18T02:33:20Z\n", encoding="utf-8")
    os.utime(status_ok, (now - 3600.0, now - 3600.0))

    status_fail = tmp_path / "restic-fail.status"
    status_fail.write_text("exit_code=3\ntimestamp=2033-05-18T02:33:20Z\n", encoding="utf-8")

    dump = tmp_path / "hermes.sqlite3"
    dump.write_bytes(b"sqlite")
    os.utime(dump, (now - 1800.0, now - 1800.0))

    class FakeUsage:
        total = 100 * 1024**3
        used = 30 * 1024**3
        free = 70 * 1024**3

    healthy = backup_audit.collect_backup_audit(
        host_label="pp-ms1",
        units=["system/org.nixos.restic-gdrive"],
        fresh_globs=[f"{tmp_path}:hermes.sqlite3:30"],
        disk_paths=[str(tmp_path)],
        status_files=[f"{status_ok}:30"],
        platform="launchd",
        now_ts=now,
        unit_inspector=lambda u: {
            "unit": u,
            "result": "success",
            "active_state": "not running",
            "exit_ts": 0.0,
            "has_timestamp": False,
        },
        disk_inspector=lambda _p: FakeUsage(),
    )
    assert healthy["platform"] == "launchd"
    assert healthy["ok"] is True
    assert healthy["problems"] == []

    failing = backup_audit.collect_backup_audit(
        host_label="pp-ms1",
        units=["system/org.nixos.restic-gdrive"],
        fresh_globs=[f"{tmp_path}:hermes.sqlite3:30"],
        disk_paths=[str(tmp_path)],
        status_files=[f"{status_fail}:30", f"{tmp_path}/missing.status:30"],
        platform="launchd",
        now_ts=now,
        unit_inspector=lambda u: {
            "unit": u,
            "result": "exit-1",
            "active_state": "not running",
            "exit_ts": 0.0,
            "has_timestamp": False,
        },
        disk_inspector=lambda _p: FakeUsage(),
    )
    assert failing["ok"] is False
    assert any("exit-1" in p for p in failing["problems"])
    assert any("exit_code='3'" in p for p in failing["problems"])
    assert any("missing" in p for p in failing["problems"])


def test_boot_verify_retries_receipt_and_failure(tmp_path: Path) -> None:
    from hermes_automation.relay import boot_verify

    attempt_state = {"n": 0}

    def flaky_http(url: str) -> dict[str, Any]:
        attempt_state["n"] += 1
        if attempt_state["n"] == 1:
            return {"url": url, "status": 502, "ok": False}
        return {"url": url, "status": 200, "ok": True}

    ok_report = boot_verify.collect_boot_verify(
        "pp-ms1",
        launchd_domains=["gui/502"],
        launchd_services=["system/org.nixos.honcho"],
        http_urls=["http://127.0.0.1:8000/health"],
        retries=3,
        retry_interval=0.0,
        domain_checker=lambda _d: (True, "loaded"),
        service_checker=lambda s: {"service": s, "ok": True, "state": "running", "detail": "state=running"},
        http_checker=flaky_http,
        uptime_fn=lambda: 120.5,
        sleep_fn=lambda _s: None,
        now_ts=2_000_000_000.0,
    )
    assert ok_report["ok"] is True
    assert ok_report["attempts"] == 2
    assert ok_report["event"] == "boot_verify"

    fail_report = boot_verify.collect_boot_verify(
        "pp-ms1",
        launchd_domains=["gui/502"],
        launchd_services=["system/com.feedme.tart-ios-gui"],
        http_urls=["http://127.0.0.1:8181/health"],
        retries=2,
        retry_interval=0.0,
        domain_checker=lambda _d: (False, "not found"),
        service_checker=lambda s: {"service": s, "ok": False, "state": "missing", "detail": "not loaded"},
        http_checker=lambda u: {"url": u, "status": 500, "ok": False},
        uptime_fn=lambda: 130.0,
        sleep_fn=lambda _s: None,
        now_ts=2_000_000_000.0,
    )
    assert fail_report["ok"] is False
    assert fail_report["attempts"] == 2
    assert len(fail_report["problems"]) == 3

    receipt = tmp_path / "hermes-boot-verify.json"
    boot_verify._write_receipt(str(receipt), ok_report)
    assert json.loads(receipt.read_text(encoding="utf-8"))["ok"] is True


def test_glitchtip_and_paperless_heartbeats_and_state_persistence(tmp_path: Path) -> None:
    import datetime

    from hermes_automation.relay import glitchtip, paperless

    class EmptyHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def do_GET(self) -> None:
            if self.path.startswith("/api/0/organizations/"):
                body = b"[]"
            else:
                body = json.dumps({"results": [], "next": None}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), EmptyHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        t0 = datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.UTC)
        t_soon = t0 + datetime.timedelta(days=10)
        t_due = t0 + datetime.timedelta(days=31)

        # Paperless saves last_checked_at even when 0 documents match, then sends heartbeat at 31d.
        p_state = tmp_path / "paperless.json"
        pl1, st1 = paperless.collect_paperless_digest(base, "", "tok", p_state, heartbeat_days=30, now=t0)
        assert pl1 is None
        assert st1["last_checked_at"] == t0.isoformat()
        p_state.write_text(json.dumps(st1), encoding="utf-8")

        pl2, st2 = paperless.collect_paperless_digest(base, "", "tok", p_state, heartbeat_days=30, now=t_soon)
        assert pl2 is None
        p_state.write_text(json.dumps(st2), encoding="utf-8")

        pl3, st3 = paperless.collect_paperless_digest(base, "", "tok", p_state, heartbeat_days=30, now=t_due)
        assert pl3 is not None and pl3["heartbeat"] is True and pl3["count"] == 0
        assert st3["last_heartbeat_at"] == t_due.isoformat()

        # GlitchTip sends heartbeat on force_heartbeat=True.
        g_state = tmp_path / "glitchtip.json"
        g1, gst1 = glitchtip.collect_glitchtip_alerts(
            base, "", "feedme", "tok", g_state, heartbeat_days=30, now=t0
        )
        assert g1 is None
        g_state.write_text(json.dumps(gst1), encoding="utf-8")

        g2, _gst2 = glitchtip.collect_glitchtip_alerts(
            base, "", "feedme", "tok", g_state, heartbeat_days=30, force_heartbeat=True, now=t_soon
        )
        assert g2 is not None and g2["heartbeat"] is True and g2["organization"] == "feedme"
    finally:
        srv.shutdown()
        srv.server_close()
