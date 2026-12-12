#!/usr/bin/env python3
"""Loopback HTTP and SMTP bridges signing inbound events with Hermes HMAC V2."""

from __future__ import annotations

import argparse
import asyncio
import datetime
import email
import email.policy
import glob
import hashlib
import hmac
import html.parser
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MAX_ALERTMANAGER_BYTES = 512 * 1024
MAX_SMTP_BYTES = 256 * 1024
MAX_MAIL_BODY_CHARS = 16 * 1024
MAX_PAPERLESS_CONTENT_CHARS = 4000
MAX_GLITCHTIP_EVENT_CHARS = 6000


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


def _load_json_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_json_state(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _http_get_json(url: str, headers: dict[str, str], timeout: float = 15.0) -> Any:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fetch_paperless_map(base_url: str, endpoint: str, headers: dict[str, str]) -> dict[int, str]:
    mapping: dict[int, str] = {}
    url: str | None = f"{base_url.rstrip('/')}{endpoint}?page_size=200"
    while url:
        data = _http_get_json(url, headers)
        results = data.get("results", []) if isinstance(data, dict) else []
        for item in results:
            if isinstance(item, dict) and item.get("id") is not None:
                mapping[int(item["id"])] = str(item.get("name") or "")
        next_url = data.get("next") if isinstance(data, dict) else None
        if isinstance(next_url, str) and next_url:
            parsed = urllib.parse.urlsplit(next_url)
            url = f"{base_url.rstrip('/')}{parsed.path}" + (f"?{parsed.query}" if parsed.query else "")
        else:
            url = None
    return mapping


def collect_paperless_digest(
    paperless_url: str,
    host_header: str,
    token: str,
    state_path: Path,
    lookback_hours: int = 26,
    max_content_chars: int = MAX_PAPERLESS_CONTENT_CHARS,
    now: datetime.datetime | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Query Paperless for newly added documents not yet forwarded."""
    base = paperless_url.rstrip("/")
    headers = {
        "Authorization": f"Token {token}",
        "Accept": "application/json",
    }
    if host_header:
        headers["Host"] = host_header

    ref_now = now or datetime.datetime.now(datetime.timezone.utc)
    since = (ref_now - datetime.timedelta(hours=lookback_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = urllib.parse.urlencode({"added__gt": since, "ordering": "-added", "page_size": "25"})
    data = _http_get_json(f"{base}/api/documents/?{query}", headers)
    results = data.get("results", []) if isinstance(data, dict) else []

    state = _load_json_state(state_path)
    seen_ids = set(str(x) for x in state.get("seen_doc_ids", []))
    fresh = [
        doc for doc in results if isinstance(doc, dict) and str(doc.get("id", "")) not in seen_ids
    ]
    if not fresh:
        return None, state

    correspondents = _fetch_paperless_map(base, "/api/correspondents/", headers)
    doc_types = _fetch_paperless_map(base, "/api/document_types/", headers)
    tags_map = _fetch_paperless_map(base, "/api/tags/", headers)

    docs_out: list[dict[str, Any]] = []
    new_ids: list[str] = []
    for doc in fresh:
        doc_id = str(doc.get("id", ""))
        new_ids.append(doc_id)
        content = str(doc.get("content") or "").strip()
        if len(content) > max_content_chars:
            content = content[:max_content_chars] + "\n...[truncated]"
        corr_id = doc.get("correspondent")
        type_id = doc.get("document_type")
        tag_ids = doc.get("tags") or []
        docs_out.append(
            {
                "id": doc_id,
                "title": str(doc.get("title") or "(untitled)"),
                "added": str(doc.get("added") or ""),
                "created": str(doc.get("created") or ""),
                "correspondent": correspondents.get(int(corr_id), "") if corr_id is not None else "",
                "document_type": doc_types.get(int(type_id), "") if type_id is not None else "",
                "tags": [tags_map.get(int(t), str(t)) for t in tag_ids if t is not None],
                "content_excerpt": content,
            }
        )

    merged_ids = (list(state.get("seen_doc_ids", [])) + new_ids)[-500:]
    next_state = {"seen_doc_ids": merged_ids, "last_sent_at": ref_now.isoformat()}
    payload = {
        "count": len(docs_out),
        "generated_at": ref_now.isoformat(),
        "documents": docs_out,
    }
    return payload, next_state


def run_paperless_digest(args: argparse.Namespace) -> int:
    token = read_secret(args.token_file)
    state_path = Path(args.state_file)
    payload, next_state = collect_paperless_digest(
        paperless_url=args.paperless_url,
        host_header=args.host_header,
        token=token,
        state_path=state_path,
        lookback_hours=args.lookback_hours,
        max_content_chars=args.max_content_chars,
    )
    if payload is None:
        return 0
    encoded = json.dumps(payload).encode("utf-8")
    status, resp = post_signed_webhook(args.target_url, args.secret_file, "paperless_digest", encoded)
    if not (200 <= status < 300):
        sys.stderr.write(f"[paperless-digest] webhook POST failed: HTTP {status} {resp!r}\n")
        return 1
    _save_json_state(state_path, next_state)
    return 0


def _summarize_glitchtip_event(event: dict[str, Any], max_chars: int = MAX_GLITCHTIP_EVENT_CHARS) -> dict[str, Any]:
    entries = event.get("entries") if isinstance(event.get("entries"), list) else []
    frames: list[str] = []
    exc_summary = ""
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "exception":
            continue
        values = (entry.get("data") or {}).get("values") or []
        for val in values:
            if not isinstance(val, dict):
                continue
            etype = val.get("type") or ""
            evalue = val.get("value") or ""
            if etype or evalue:
                exc_summary = f"{etype}: {evalue}".strip(": ")
            st = (val.get("stacktrace") or {}).get("frames") or []
            for frame in st[-10:]:
                if not isinstance(frame, dict):
                    continue
                fn = frame.get("filename") or frame.get("absPath") or "?"
                line = frame.get("lineNo") or "?"
                func = frame.get("function") or "?"
                frames.append(f"{fn}:{line} in {func}")
    tags = {}
    for tag in event.get("tags") or []:
        if isinstance(tag, dict) and tag.get("key"):
            tags[str(tag["key"])] = str(tag.get("value") or "")
    trace_text = "\n".join(frames)
    if len(trace_text) > max_chars:
        trace_text = trace_text[-max_chars:]
    return {
        "event_id": str(event.get("eventID") or event.get("id") or ""),
        "date_created": str(event.get("dateCreated") or ""),
        "release": str(event.get("release") or tags.get("release") or ""),
        "environment": str(tags.get("environment") or ""),
        "exception": exc_summary[:500],
        "stack_tail": trace_text,
    }


def collect_glitchtip_alerts(
    glitchtip_url: str,
    host_header: str,
    org_slug: str,
    token: str,
    state_path: Path,
    now: datetime.datetime | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Poll GlitchTip for new unresolved issues or 2x/+5 count spikes."""
    base = glitchtip_url.rstrip("/")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if host_header:
        headers["Host"] = host_header

    slug = org_slug
    if not slug:
        orgs = _http_get_json(f"{base}/api/0/organizations/", headers)
        if not isinstance(orgs, list) or not orgs:
            raise RuntimeError("No GlitchTip organizations accessible with provided token")
        slug = str(orgs[0].get("slug") or "")

    query = urllib.parse.urlencode({"query": "is:unresolved", "limit": "25"})
    issues = _http_get_json(f"{base}/api/0/organizations/{slug}/issues/?{query}", headers)
    if not isinstance(issues, list):
        issues = []

    state = _load_json_state(state_path)
    prev_counts: dict[str, int] = {
        str(k): int(v) for k, v in (state.get("issue_counts") or {}).items()
    }
    bootstrapped = bool(state.get("bootstrapped", False))

    triggered: list[dict[str, Any]] = []
    next_counts: dict[str, int] = dict(prev_counts)
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        iid = str(issue.get("id") or "")
        if not iid:
            continue
        try:
            count = int(issue.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        prev = prev_counts.get(iid)
        reason = ""
        if prev is None:
            reason = "new"
        elif count >= max(prev * 2, prev + 5):
            reason = f"spike ({prev} -> {count})"
        next_counts[iid] = max(count, prev or 0)

        if bootstrapped and reason:
            latest_detail: dict[str, Any] = {}
            try:
                ev = _http_get_json(f"{base}/api/0/issues/{iid}/events/latest/", headers)
                if isinstance(ev, dict):
                    latest_detail = _summarize_glitchtip_event(ev)
            except Exception as exc:
                latest_detail = {"error": str(exc)}
            project = issue.get("project") if isinstance(issue.get("project"), dict) else {}
            triggered.append(
                {
                    "id": iid,
                    "short_id": str(issue.get("shortId") or ""),
                    "trigger": reason,
                    "title": str(issue.get("title") or ""),
                    "culprit": str(issue.get("culprit") or ""),
                    "level": str(issue.get("level") or ""),
                    "count": count,
                    "project": str(project.get("slug") or project.get("name") or ""),
                    "permalink": str(issue.get("permalink") or ""),
                    "first_seen": str(issue.get("firstSeen") or ""),
                    "last_seen": str(issue.get("lastSeen") or ""),
                    "latest_event": latest_detail,
                }
            )

    # Cap stored issue map to prevent unbounded growth.
    if len(next_counts) > 500:
        for old_k in list(next_counts.keys())[:-500]:
            del next_counts[old_k]

    ref_now = now or datetime.datetime.now(datetime.timezone.utc)
    next_state = {
        "bootstrapped": True,
        "issue_counts": next_counts,
        "last_checked_at": ref_now.isoformat(),
    }
    if not triggered:
        return None, next_state

    payload = {
        "organization": slug,
        "count": len(triggered),
        "generated_at": ref_now.isoformat(),
        "issues": triggered,
    }
    return payload, next_state


def run_glitchtip_watch(args: argparse.Namespace) -> int:
    token = read_secret(args.token_file)
    state_path = Path(args.state_file)
    payload, next_state = collect_glitchtip_alerts(
        glitchtip_url=args.glitchtip_url,
        host_header=args.host_header,
        org_slug=args.org_slug,
        token=token,
        state_path=state_path,
    )
    if payload is None:
        _save_json_state(state_path, next_state)
        return 0
    encoded = json.dumps(payload).encode("utf-8")
    status, resp = post_signed_webhook(args.target_url, args.secret_file, "glitchtip_alert", encoded)
    if not (200 <= status < 300):
        sys.stderr.write(f"[glitchtip-watch] webhook POST failed: HTTP {status} {resp!r}\n")
        return 1
    _save_json_state(state_path, next_state)
    return 0


def parse_systemd_timestamp(raw: str) -> float:
    """Parse systemctl --timestamp=unix values like '@1797050438' or numeric seconds."""
    text = raw.strip()
    if text.startswith("@"):
        text = text[1:]
    try:
        val = float(text)
        return val if val > 0 else 0.0
    except ValueError:
        return 0.0


def inspect_systemd_unit(unit: str) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "systemctl",
            "show",
            unit,
            "--timestamp=unix",
            "-p",
            "Result",
            "-p",
            "ActiveState",
            "-p",
            "ExecMainExitTimestamp",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    kv: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    return {
        "unit": unit,
        "result": kv.get("Result", "unknown"),
        "active_state": kv.get("ActiveState", "unknown"),
        "exit_ts": parse_systemd_timestamp(kv.get("ExecMainExitTimestamp", "")),
    }


def collect_backup_audit(
    host_label: str,
    units: list[str],
    fresh_globs: list[str],
    disk_paths: list[str],
    max_unit_age_hours: float = 30.0,
    now_ts: float | None = None,
    unit_inspector=inspect_systemd_unit,
    disk_inspector=shutil.disk_usage,
) -> dict[str, Any]:
    """Verify recent backup systemd units, fresh dump globs, and host disk space."""
    now = time.time() if now_ts is None else now_ts
    problems: list[str] = []
    unit_reports: list[dict[str, Any]] = []

    for unit in units:
        info = unit_inspector(unit)
        exit_ts = float(info.get("exit_ts") or 0.0)
        age_h = round((now - exit_ts) / 3600.0, 1) if exit_ts > 0 else None
        result = str(info.get("result") or "unknown")
        unit_ok = result == "success" and age_h is not None and age_h <= max_unit_age_hours
        if not unit_ok:
            if result != "success":
                problems.append(f"unit {unit}: result={result}")
            elif age_h is None:
                problems.append(f"unit {unit}: never completed since boot")
            else:
                problems.append(f"unit {unit}: last completed {age_h}h ago (>{max_unit_age_hours}h)")
        unit_reports.append(
            {"unit": unit, "result": result, "age_hours": age_h, "ok": unit_ok}
        )

    file_reports: list[dict[str, Any]] = []
    for spec in fresh_globs:
        parts = spec.split(":")
        if len(parts) != 3:
            problems.append(f"invalid fresh_glob spec: {spec}")
            continue
        base_dir, pattern, max_h_str = parts
        max_h = float(max_h_str)
        matches = glob.glob(os.path.join(base_dir, pattern))
        newest_path = ""
        newest_mtime = 0.0
        newest_size = 0
        for m in matches:
            try:
                st = os.stat(m)
            except OSError:
                continue
            if st.st_size > 0 and st.st_mtime > newest_mtime:
                newest_mtime = st.st_mtime
                newest_path = m
                newest_size = st.st_size
        age_h = round((now - newest_mtime) / 3600.0, 1) if newest_mtime > 0 else None
        file_ok = bool(newest_path) and age_h is not None and age_h <= max_h
        if not file_ok:
            if not newest_path:
                problems.append(f"file {base_dir}/{pattern}: no non-empty match")
            else:
                problems.append(
                    f"file {newest_path}: age {age_h}h exceeds {max_h}h"
                )
        file_reports.append(
            {
                "spec": spec,
                "newest": newest_path,
                "size_bytes": newest_size,
                "age_hours": age_h,
                "ok": file_ok,
            }
        )

    disk_reports: list[dict[str, Any]] = []
    for dpath in disk_paths:
        try:
            usage = disk_inspector(dpath)
            used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0
            avail_gib = round(usage.free / (1024**3), 1)
            if used_pct >= 85.0:
                problems.append(f"disk {dpath}: {used_pct}% used ({avail_gib} GiB free)")
            disk_reports.append(
                {"path": dpath, "used_pct": used_pct, "avail_gib": avail_gib}
            )
        except OSError as exc:
            problems.append(f"disk {dpath}: {exc}")

    return {
        "host": host_label,
        "ok": len(problems) == 0,
        "checked_at": datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).isoformat(),
        "units": unit_reports,
        "files": file_reports,
        "disks": disk_reports,
        "problems": problems,
    }


def run_backup_audit(args: argparse.Namespace) -> int:
    report = collect_backup_audit(
        host_label=args.host_label,
        units=args.unit or [],
        fresh_globs=args.fresh_glob or [],
        disk_paths=args.disk_path or ["/"],
        max_unit_age_hours=args.max_unit_age_hours,
    )
    if report["ok"] and not args.always_send:
        return 0
    encoded = json.dumps(report).encode("utf-8")
    status, resp = post_signed_webhook(args.target_url, args.secret_file, "backup_audit", encoded)
    if not (200 <= status < 300):
        sys.stderr.write(f"[backup-audit] webhook POST failed: HTTP {status} {resp!r}\n")
        return 1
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

    pd = sub.add_parser("paperless-digest")
    pd.add_argument("--paperless-url", default="http://127.0.0.1:28981")
    pd.add_argument("--host-header", default="")
    pd.add_argument("--token-file", required=True)
    pd.add_argument("--target-url", required=True)
    pd.add_argument("--secret-file", required=True)
    pd.add_argument("--state-file", required=True)
    pd.add_argument("--lookback-hours", type=int, default=26)
    pd.add_argument("--max-content-chars", type=int, default=MAX_PAPERLESS_CONTENT_CHARS)

    gw = sub.add_parser("glitchtip-watch")
    gw.add_argument("--glitchtip-url", default="http://127.0.0.1:8180")
    gw.add_argument("--host-header", default="")
    gw.add_argument("--org-slug", default="")
    gw.add_argument("--token-file", required=True)
    gw.add_argument("--target-url", required=True)
    gw.add_argument("--secret-file", required=True)
    gw.add_argument("--state-file", required=True)

    ba = sub.add_parser("backup-audit")
    ba.add_argument("--host-label", required=True)
    ba.add_argument("--unit", action="append", default=[])
    ba.add_argument("--fresh-glob", action="append", default=[])
    ba.add_argument("--disk-path", action="append", default=[])
    ba.add_argument("--max-unit-age-hours", type=float, default=30.0)
    ba.add_argument("--target-url", required=True)
    ba.add_argument("--secret-file", required=True)
    ba.add_argument("--always-send", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "alertmanager-bridge":
        return run_alertmanager_bridge(args)
    if args.command == "mail-bridge":
        return run_mail_bridge(args)
    if args.command == "paperless-digest":
        return run_paperless_digest(args)
    if args.command == "glitchtip-watch":
        return run_glitchtip_watch(args)
    return run_backup_audit(args)


if __name__ == "__main__":
    raise SystemExit(main())
