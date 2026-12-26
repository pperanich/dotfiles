"""Loopback HTTP bridge filtering, compacting, coalescing, and HMAC-V2 signing Gitea webhooks."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
import threading
import time
import urllib.error
from collections.abc import Callable, Collection, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from hermes_automation.relay.signing import parse_host_port, post_signed_webhook, read_secret

MAX_GITEA_BYTES = 1024 * 1024
DEFAULT_DEBOUNCE_SECONDS = 8.0
DEFAULT_MAX_WAIT_SECONDS = 20.0
DEFAULT_MIN_INTERVAL_SECONDS = 45.0
DEFAULT_MAX_COMMENT_CHARS = 1500
DEFAULT_MAX_REVIEW_CHARS = 1000
DEFAULT_MAX_BODY_EXCERPT_CHARS = 400
DEFAULT_MAX_BATCH_CHARS = 3500

_IGNORED_EVENTS = frozenset({"push", "status", "create", "delete", "workflow_run", "workflow_job"})
_IGNORED_COMMENT_SENDERS = frozenset({"hermes-bot"})
_PR_KEPT_ACTIONS = frozenset({"opened", "reopened", "closed", "ready_for_review"})
_ISSUE_KEPT_ACTIONS = frozenset({"opened", "reopened", "closed"})
_COMMENT_EVENTS = frozenset({"issue_comment", "pull_request_comment"})
_REVIEW_EVENTS = frozenset({"pull_request_review", "pull_request_approved", "pull_request_rejected"})


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    cleaned = text.strip()
    if limit <= 0:
        return "", bool(cleaned)
    if len(cleaned) <= limit:
        return cleaned, False
    if limit <= 3:
        return cleaned[:limit], True
    return cleaned[: limit - 3].rstrip() + "...", True


def verify_gitea_signature(secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
    """Verify ``X-Hub-Signature-256`` or ``X-Gitea-Signature`` using constant-time HMAC-SHA256."""
    if not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    lower = {k.lower(): v.strip() for k, v in headers.items()}
    hub = lower.get("x-hub-signature-256", "")
    if hub:
        if not hub.startswith("sha256="):
            return False
        return hmac.compare_digest(hub[7:].lower(), expected)
    gitea_sig = lower.get("x-gitea-signature", "")
    if gitea_sig:
        return hmac.compare_digest(gitea_sig.lower(), expected)
    return False


def filter_and_extract_gitea_event(
    event_type: str,
    payload: Mapping[str, Any],
    *,
    max_comment_chars: int = DEFAULT_MAX_COMMENT_CHARS,
    ignored_comment_senders: Collection[str] = _IGNORED_COMMENT_SENDERS,
) -> dict[str, Any] | None:
    """Drop low-signal Gitea events and extract compact structured fields with comment body first."""
    ev = event_type.strip().lower()
    action = str(payload.get("action") or "").strip().lower()
    if not ev or ev in _IGNORED_EVENTS or ev == "ping":
        return None

    repo_obj = payload.get("repository") if isinstance(payload.get("repository"), Mapping) else {}
    repo = str(repo_obj.get("full_name") or "").strip()
    sender_obj = payload.get("sender") if isinstance(payload.get("sender"), Mapping) else {}
    sender = str(sender_obj.get("login") or "").strip()
    issue_obj = payload.get("issue") if isinstance(payload.get("issue"), Mapping) else {}
    pr_obj = payload.get("pull_request") if isinstance(payload.get("pull_request"), Mapping) else {}
    target_obj = pr_obj if pr_obj else issue_obj

    number = target_obj.get("number") if target_obj else payload.get("number")
    title, _ = _truncate(str(target_obj.get("title") or payload.get("title") or ""), 160)
    url = str(target_obj.get("html_url") or repo_obj.get("html_url") or "").strip()

    if ev in _COMMENT_EVENTS:
        if action not in {"created", ""}:
            return None
        if sender and sender.lower() in {s.lower() for s in ignored_comment_senders}:
            return None
        comment_obj = payload.get("comment") if isinstance(payload.get("comment"), Mapping) else {}
        raw_comment = str(comment_obj.get("body") or "")
        comment_body, truncated = _truncate(raw_comment, max_comment_chars)
        record: dict[str, Any] = {
            "event": ev,
            "action": action or "created",
            "repo": repo,
            "number": number,
            "comment_id": comment_obj.get("id"),
            "comment_url": str(comment_obj.get("html_url") or "").strip(),
            "comment_body": comment_body,
            "title": title,
            "sender": sender,
            "url": url,
        }
        if truncated:
            record["comment_truncated"] = True
        if not comment_body:
            record["comment_empty"] = True
        return record

    if ev in _REVIEW_EVENTS:
        if action in {"edited", "dismissed"}:
            return None
        review_obj = payload.get("review") if isinstance(payload.get("review"), Mapping) else {}
        raw_review = str(review_obj.get("content") or review_obj.get("body") or "")
        review_body, truncated = _truncate(raw_review, DEFAULT_MAX_REVIEW_CHARS)
        review_state = str(review_obj.get("type") or review_obj.get("state") or ev).strip().lower()
        record = {
            "event": ev,
            "action": action,
            "repo": repo,
            "number": number,
            "review_state": review_state,
            "review_body": review_body,
            "title": title,
            "sender": sender,
            "url": url,
        }
        if truncated:
            record["review_truncated"] = True
        return record

    if ev == "pull_request":
        if action not in _PR_KEPT_ACTIONS:
            return None
        head_obj = pr_obj.get("head") if isinstance(pr_obj.get("head"), Mapping) else {}
        record = {
            "event": ev,
            "action": action,
            "repo": repo,
            "number": number,
            "title": title,
            "sender": sender,
            "url": url,
            "state": str(pr_obj.get("state") or "").strip().lower(),
            "merged": bool(pr_obj.get("merged")),
            "head_sha": str(head_obj.get("sha") or "")[:12],
        }
        if action in {"opened", "reopened"}:
            excerpt, _ = _truncate(str(pr_obj.get("body") or ""), DEFAULT_MAX_BODY_EXCERPT_CHARS)
            if excerpt:
                record["body_excerpt"] = excerpt
        return record

    if ev == "issues":
        if action not in _ISSUE_KEPT_ACTIONS:
            return None
        record = {
            "event": ev,
            "action": action,
            "repo": repo,
            "number": number,
            "title": title,
            "sender": sender,
            "url": url,
            "state": str(issue_obj.get("state") or "").strip().lower(),
        }
        if action in {"opened", "reopened"}:
            excerpt, _ = _truncate(str(issue_obj.get("body") or ""), DEFAULT_MAX_BODY_EXCERPT_CHARS)
            if excerpt:
                record["body_excerpt"] = excerpt
        return record

    return None


def _build_batch_bytes(events: list[dict[str, Any]], max_batch_chars: int) -> bytes:
    """Serialize *events* into compact JSON capped at *max_batch_chars*, preserving comment metadata."""
    items = [dict(ev) for ev in events]

    def _encode(ev_list: list[dict[str, Any]]) -> str:
        repos = ", ".join(sorted({str(e.get("repo") or "") for e in ev_list if e.get("repo")}))
        payload = {"count": len(ev_list), "repos": repos, "events": ev_list}
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)

    rendered = _encode(items)
    if len(rendered) <= max_batch_chars:
        return rendered.encode("utf-8")

    # Drop optional PR/issue body excerpts first so comment and review bodies survive intact.
    for ev in items:
        ev.pop("body_excerpt", None)
    rendered = _encode(items)
    if len(rendered) <= max_batch_chars:
        return rendered.encode("utf-8")

    # Progressively tighten comment/review bodies while preserving identifiers and URLs.
    for cap in (800, 400, 200, 80, 0):
        for ev in items:
            if "comment_body" in ev:
                ev["comment_body"], trunc = _truncate(str(ev["comment_body"]), cap)
                if trunc:
                    ev["comment_truncated"] = True
            if "review_body" in ev:
                ev["review_body"], trunc = _truncate(str(ev["review_body"]), cap)
                if trunc:
                    ev["review_truncated"] = True
        rendered = _encode(items)
        if len(rendered) <= max_batch_chars:
            return rendered.encode("utf-8")

    return rendered.encode("utf-8")


class GiteaWebhookCoalescer:
    """Debounce, deduplicate, and space out Gitea webhook deliveries to Hermes."""

    def __init__(
        self,
        sender: Callable[[str, bytes], tuple[int, bytes]],
        *,
        debounce_seconds: float = DEFAULT_DEBOUNCE_SECONDS,
        max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
        min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
        max_batch_chars: int = DEFAULT_MAX_BATCH_CHARS,
        retry_delays: tuple[float, ...] = (2.0, 5.0, 10.0),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sender = sender
        self._debounce = max(0.0, debounce_seconds)
        self._max_wait = max(self._debounce, max_wait_seconds)
        self._min_interval = max(0.0, min_interval_seconds)
        self._max_batch_chars = max_batch_chars
        self._retry_delays = retry_delays
        self._clock = clock

        self._cond = threading.Condition()
        self._pending: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._first_ts: float | None = None
        self._last_ts: float | None = None
        self._last_dispatch_ts: float | None = None
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="gitea-webhook-coalescer", daemon=True)
        self._thread.start()

    @staticmethod
    def _dedup_key(record: Mapping[str, Any]) -> tuple[Any, ...]:
        return (
            record.get("repo"),
            record.get("event"),
            record.get("action"),
            record.get("number"),
            record.get("comment_id"),
        )

    def enqueue(self, record: dict[str, Any]) -> None:
        now = self._clock()
        with self._cond:
            if self._closed:
                return
            if not self._pending:
                self._first_ts = now
            self._last_ts = now
            self._pending[self._dedup_key(record)] = record
            self._cond.notify_all()

    def close(self, *, flush: bool = False, timeout: float = 5.0) -> None:
        with self._cond:
            self._closed = True
            if not flush:
                self._pending.clear()
            self._cond.notify_all()
        self._thread.join(timeout=timeout)

    def _deliver_with_retry(self, event_name: str, body: bytes) -> None:
        attempts = len(self._retry_delays) + 1
        for attempt in range(attempts):
            try:
                status, _resp = self._sender(event_name, body)
                if status < 500 and status != 429:
                    return
                err_note = f"HTTP {status}"
            except (OSError, urllib.error.URLError) as exc:
                err_note = str(exc)
            if attempt + 1 < attempts:
                delay = self._retry_delays[attempt]
                if delay > 0:
                    time.sleep(delay)
            else:
                sys.stderr.write(f"[gitea-bridge] failed dispatching {event_name}: {err_note}\n")

    def _run(self) -> None:
        while True:
            batch: list[dict[str, Any]] = []
            with self._cond:
                while not self._pending and not self._closed:
                    self._cond.wait()
                if not self._pending and self._closed:
                    return
                now = self._clock()
                first_ts = self._first_ts if self._first_ts is not None else now
                last_ts = self._last_ts if self._last_ts is not None else now
                earliest_due = first_ts + self._max_wait
                debounce_due = last_ts + self._debounce
                cooldown_due = (
                    (self._last_dispatch_ts + self._min_interval)
                    if self._last_dispatch_ts is not None
                    else 0.0
                )
                flush_at = max(min(debounce_due, earliest_due), cooldown_due)
                wait_for = flush_at - now
                if wait_for > 0 and not self._closed:
                    self._cond.wait(timeout=wait_for)
                    continue
                batch = list(self._pending.values())
                self._pending.clear()
                self._first_ts = None
                self._last_ts = None
                self._last_dispatch_ts = self._clock()

            if batch:
                body = _build_batch_bytes(batch, self._max_batch_chars)
                ev_name = str(batch[0]["event"]) if len(batch) == 1 else "gitea-batch"
                self._deliver_with_retry(ev_name, body)


def make_gitea_handler(
    secret_file: str,
    coalescer: GiteaWebhookCoalescer,
    *,
    max_bytes: int = MAX_GITEA_BYTES,
    max_comment_chars: int = DEFAULT_MAX_COMMENT_CHARS,
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[gitea-bridge] {format % args}\n")

        def _send_json(self, status: int, data: Mapping[str, Any]) -> None:
            payload = (json.dumps(data) + "\n").encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, {"status": "ok"})
                return
            self.send_error(404)

        def do_POST(self) -> None:
            if self.path != "/gitea":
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
            secret = read_secret(secret_file)
            if not verify_gitea_signature(secret, body, dict(self.headers.items())):
                self._send_json(401, {"error": "Invalid signature"})
                return
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": "Invalid JSON"})
                return
            if not isinstance(payload, dict):
                self._send_json(400, {"error": "Expected JSON object"})
                return
            event_type = (
                self.headers.get("X-Gitea-Event")
                or self.headers.get("X-GitHub-Event")
                or str(payload.get("event") or "")
            ).strip()
            if event_type.lower() == "ping":
                self._send_json(200, {"status": "pong"})
                return
            record = filter_and_extract_gitea_event(
                event_type,
                payload,
                max_comment_chars=max_comment_chars,
            )
            if record is None:
                self._send_json(
                    200,
                    {
                        "status": "ignored",
                        "event": event_type.lower(),
                        "action": str(payload.get("action") or "").lower(),
                    },
                )
                return
            coalescer.enqueue(record)
            self._send_json(
                202,
                {"status": "queued", "event": record["event"], "action": record["action"]},
            )

    return Handler


def run_gitea_bridge(args: argparse.Namespace) -> int:
    host, port = parse_host_port(args.listen)
    coalescer = GiteaWebhookCoalescer(
        sender=lambda event_name, body: post_signed_webhook(
            args.target_url,
            args.secret_file,
            event_name,
            body,
        ),
        debounce_seconds=args.debounce_seconds,
        max_wait_seconds=args.max_wait_seconds,
        min_interval_seconds=args.min_interval_seconds,
    )
    handler = make_gitea_handler(
        args.secret_file,
        coalescer,
        max_comment_chars=args.max_comment_chars,
    )
    server = ThreadingHTTPServer((host, port), handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        coalescer.close(flush=True)
    return 0
