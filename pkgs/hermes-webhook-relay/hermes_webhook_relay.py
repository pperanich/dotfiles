#!/usr/bin/env python3
"""Loopback HTTP and SMTP bridges signing inbound events with Hermes HMAC V2."""

from __future__ import annotations

import argparse
import asyncio
import email
import email.policy
import hashlib
import hmac
import html.parser
import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MAX_ALERTMANAGER_BYTES = 512 * 1024
MAX_SMTP_BYTES = 256 * 1024
MAX_MAIL_BODY_CHARS = 16 * 1024


class _TextExtractor(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = False
        elif tag in ("p", "br", "div", "li", "tr"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts).strip()


def sign_v2(secret: str, body: bytes, timestamp: int | None = None) -> tuple[str, str]:
    """Compute Hermes X-Webhook-Timestamp and hex X-Webhook-Signature-V2."""
    ts = str(int(time.time()) if timestamp is None else int(timestamp))
    signed = ts.encode("utf-8") + b"." + body
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return ts, sig


def read_secret(secret_file: str) -> str:
    with open(secret_file, "r", encoding="utf-8") as fh:
        return fh.read().strip()


def post_signed_webhook(
    target_url: str,
    secret_file: str,
    event_type: str,
    body: bytes,
    timeout: float = 15.0,
) -> tuple[int, bytes]:
    """POST body to target_url with Hermes V2 HMAC headers."""
    secret = read_secret(secret_file)
    ts, sig = sign_v2(secret, body)
    req = urllib.request.Request(
        target_url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Timestamp": ts,
            "X-Webhook-Signature-V2": sig,
            "X-Webhook-Event": event_type,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def parse_host_port(spec: str) -> tuple[str, int]:
    host, _, port_str = spec.rpartition(":")
    if not host or not port_str:
        raise ValueError(f"Expected host:port, got {spec!r}")
    return host.strip("[]"), int(port_str)


def make_alertmanager_handler(target_url: str, secret_file: str, max_bytes: int = MAX_ALERTMANAGER_BYTES):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[alertmanager-bridge] {format % args}\n")

        def do_GET(self) -> None:
            if self.path == "/health":
                payload = b'{"status":"ok"}\n'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_error(404)

        def do_POST(self) -> None:
            if self.path != "/alertmanager":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400, "Invalid Content-Length")
                return
            if length <= 0:
                self.send_error(400, "Empty body")
                return
            if length > max_bytes:
                self.send_error(413, "Payload too large")
                return
            body = self.rfile.read(length)
            if len(body) > max_bytes:
                self.send_error(413, "Payload too large")
                return
            try:
                status, resp_body = post_signed_webhook(target_url, secret_file, "alertmanager", body)
            except (OSError, urllib.error.URLError) as exc:
                msg = json.dumps({"error": str(exc)}).encode("utf-8")
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)

    return Handler


def parse_rfc5322_email(raw: bytes, envelope_from: str, envelope_to: list[str]) -> dict[str, Any]:
    """Extract normalized JSON payload from raw RFC 5322 message bytes."""
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw)
    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            filename = part.get_filename()
            disp = part.get_content_disposition()
            if filename or disp == "attachment":
                attachments.append(filename or "unnamed")
                continue
            ctype = part.get_content_type()
            try:
                content = part.get_content()
            except Exception:
                continue
            if not isinstance(content, str):
                continue
            if ctype == "text/plain":
                plain_parts.append(content)
            elif ctype == "text/html":
                html_parts.append(content)
    else:
        try:
            content = msg.get_content()
        except Exception:
            content = ""
        if isinstance(content, str):
            if msg.get_content_type() == "text/html":
                html_parts.append(content)
            else:
                plain_parts.append(content)

    if plain_parts:
        body = "\n".join(p.strip() for p in plain_parts if p.strip())
    elif html_parts:
        parser = _TextExtractor()
        parser.feed("\n".join(html_parts))
        body = parser.text()
    else:
        body = ""

    if len(body) > MAX_MAIL_BODY_CHARS:
        body = body[:MAX_MAIL_BODY_CHARS] + "\n...[truncated]"

    return {
        "from": str(msg.get("From", "")),
        "to": str(msg.get("To", "")),
        "cc": str(msg.get("Cc", "")),
        "subject": str(msg.get("Subject", "")),
        "date": str(msg.get("Date", "")),
        "message_id": str(msg.get("Message-ID", "")),
        "envelope_from": envelope_from,
        "envelope_to": envelope_to,
        "body": body,
        "attachments": attachments,
    }


def _extract_addr(arg: str) -> str:
    arg = arg.strip()
    if "<" in arg and ">" in arg:
        return arg.split("<", 1)[1].split(">", 1)[0].strip()
    return arg


async def handle_smtp_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    target_url: str,
    secret_file: str,
    max_bytes: int = MAX_SMTP_BYTES,
) -> None:
    async def send_line(line: str) -> None:
        writer.write((line + "\r\n").encode("utf-8"))
        await writer.drain()

    mail_from = ""
    rcpt_to: list[str] = []
    try:
        await send_line("220 hermes-mail-bridge ESMTP")
        while True:
            raw_line = await reader.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            upper = line.upper()
            if upper.startswith("EHLO"):
                await send_line("250-hermes-mail-bridge")
                await send_line(f"250 SIZE {max_bytes}")
            elif upper.startswith("HELO"):
                await send_line("250 hermes-mail-bridge")
            elif upper.startswith("MAIL FROM:"):
                mail_from = _extract_addr(line[10:])
                rcpt_to = []
                await send_line("250 OK")
            elif upper.startswith("RCPT TO:"):
                rcpt_to.append(_extract_addr(line[8:]))
                await send_line("250 OK")
            elif upper == "RSET":
                mail_from = ""
                rcpt_to = []
                await send_line("250 OK")
            elif upper == "NOOP":
                await send_line("250 OK")
            elif upper == "QUIT":
                await send_line("221 Bye")
                break
            elif upper == "DATA":
                if not rcpt_to:
                    await send_line("503 Bad sequence of commands")
                    continue
                await send_line("354 End data with <CR><LF>.<CR><LF>")
                chunks: list[bytes] = []
                total = 0
                oversized = False
                while True:
                    dline = await reader.readline()
                    if not dline:
                        return
                    stripped = dline.rstrip(b"\r\n")
                    if stripped == b".":
                        break
                    if stripped.startswith(b".."):
                        dline = dline[1:]
                    total += len(dline)
                    if total <= max_bytes:
                        chunks.append(dline)
                    else:
                        oversized = True
                if oversized:
                    await send_line("552 Message size exceeds fixed maximum message size")
                    mail_from = ""
                    rcpt_to = []
                    continue
                payload = parse_rfc5322_email(b"".join(chunks), mail_from, list(rcpt_to))
                encoded = json.dumps(payload).encode("utf-8")
                try:
                    status, _ = await asyncio.to_thread(
                        post_signed_webhook, target_url, secret_file, "email", encoded
                    )
                    if 200 <= status < 300:
                        await send_line("250 2.0.0 OK")
                    else:
                        await send_line(f"451 4.3.0 Upstream returned {status}")
                except (OSError, urllib.error.URLError):
                    await send_line("451 4.3.0 Temporary upstream delivery failure")
                mail_from = ""
                rcpt_to = []
            else:
                await send_line("502 Command not implemented")
    finally:
        writer.close()
        await writer.wait_closed()


def run_alertmanager_bridge(args: argparse.Namespace) -> int:
    host, port = parse_host_port(args.listen)
    handler = make_alertmanager_handler(args.target_url, args.secret_file)
    server = ThreadingHTTPServer((host, port), handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def expand_listen_specs(specs: list[str] | None, default: str) -> list[tuple[str, int]]:
    items = specs or [default]
    result: list[tuple[str, int]] = []
    for item in items:
        for part in item.split(","):
            part = part.strip()
            if part:
                result.append(parse_host_port(part))
    return result


async def _serve_mail_bridge(args: argparse.Namespace) -> None:
    targets = expand_listen_specs(args.listen, "127.0.0.1:2525")
    servers = [
        await asyncio.start_server(
            lambda r, w: handle_smtp_client(r, w, args.target_url, args.secret_file),
            host,
            port,
        )
        for host, port in targets
    ]
    try:
        await asyncio.gather(*(s.serve_forever() for s in servers))
    finally:
        for s in servers:
            s.close()
        await asyncio.gather(*(s.wait_closed() for s in servers), return_exceptions=True)


def run_mail_bridge(args: argparse.Namespace) -> int:
    try:
        asyncio.run(_serve_mail_bridge(args))
    except KeyboardInterrupt:
        pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hermes-webhook-relay")
    sub = parser.add_subparsers(dest="command", required=True)

    am = sub.add_parser("alertmanager-bridge")
    am.add_argument("--listen", default="127.0.0.1:9097")
    am.add_argument("--target-url", required=True)
    am.add_argument("--secret-file", required=True)

    mb = sub.add_parser("mail-bridge")
    mb.add_argument("--listen", action="append", default=[])
    mb.add_argument("--target-url", required=True)
    mb.add_argument("--secret-file", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "alertmanager-bridge":
        return run_alertmanager_bridge(args)
    return run_mail_bridge(args)


if __name__ == "__main__":
    raise SystemExit(main())
