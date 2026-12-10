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


if __name__ == "__main__":
    unittest.main()
