"""Asyncio SMTP ingress bridge forwarding Stalwart mail to Hermes HMAC-V2 webhooks."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import email
import email.parser
import email.policy
import html.parser
import json
import urllib.error
from typing import Any

from hermes_automation.relay.signing import expand_listen_specs, post_signed_webhook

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
    cleaned = arg.strip()
    if "<" in cleaned and ">" in cleaned:
        return cleaned.split("<", 1)[1].split(">", 1)[0].strip()
    return cleaned


async def handle_smtp_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    target_url: str,
    secret_file: str,
    *,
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
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve_mail_bridge(args))
    return 0
