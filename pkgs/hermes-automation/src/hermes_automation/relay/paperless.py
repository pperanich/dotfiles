"""Paperless-ngx newly scanned document digest poller pushing signed Hermes webhooks."""

from __future__ import annotations

import argparse
import datetime
import json
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from hermes_automation.relay.signing import http_get_json, post_signed_webhook, read_secret
from hermes_automation.state import load_json_state, save_json_state
from hermes_automation.timeutil import parse_timestamp

MAX_PAPERLESS_CONTENT_CHARS = 4000


def _fetch_paperless_map(base_url: str, endpoint: str, headers: dict[str, str]) -> dict[int, str]:
    mapping: dict[int, str] = {}
    url: str | None = f"{base_url.rstrip('/')}{endpoint}?page_size=200"
    while url:
        data = http_get_json(url, headers)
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
    *,
    lookback_hours: int = 26,
    max_content_chars: int = MAX_PAPERLESS_CONTENT_CHARS,
    heartbeat_days: int = 30,
    force_heartbeat: bool = False,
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

    ref_now = now or datetime.datetime.now(datetime.UTC)
    since = (ref_now - datetime.timedelta(hours=lookback_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    query = urllib.parse.urlencode({"added__gt": since, "ordering": "-added", "page_size": "25"})
    data = http_get_json(f"{base}/api/documents/?{query}", headers)
    results = data.get("results", []) if isinstance(data, dict) else []

    loaded, _ = load_json_state(state_path)
    state = loaded or {}
    seen_ids = {str(x) for x in state.get("seen_doc_ids", [])}
    last_sent = str(state.get("last_sent_at") or "")
    last_hb = str(state.get("last_heartbeat_at") or "")
    now_iso = ref_now.isoformat()
    fresh = [doc for doc in results if isinstance(doc, dict) and str(doc.get("id", "")) not in seen_ids]
    if not fresh:
        next_state = {
            "seen_doc_ids": list(state.get("seen_doc_ids", []))[-500:],
            "last_checked_at": now_iso,
            "last_sent_at": last_sent,
            "last_heartbeat_at": last_hb,
        }
        anchor_ts = max(parse_timestamp(last_sent) or 0.0, parse_timestamp(last_hb) or 0.0)
        if anchor_ts == 0.0 and not force_heartbeat:
            next_state["last_heartbeat_at"] = now_iso
            return None, next_state
        due = force_heartbeat or (
            heartbeat_days > 0 and (ref_now.timestamp() - anchor_ts) >= heartbeat_days * 86400.0
        )
        if due:
            next_state["last_heartbeat_at"] = now_iso
            hb_payload = {
                "count": 0,
                "heartbeat": True,
                "checked_at": now_iso,
                "documents": [],
            }
            return hb_payload, next_state
        return None, next_state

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
    next_state = {
        "seen_doc_ids": merged_ids,
        "last_checked_at": now_iso,
        "last_sent_at": now_iso,
        "last_heartbeat_at": last_hb,
    }
    payload = {
        "count": len(docs_out),
        "generated_at": now_iso,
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
        heartbeat_days=args.heartbeat_days,
        force_heartbeat=args.send_heartbeat,
    )
    if payload is None:
        save_json_state(state_path, next_state)
        return 0
    encoded = json.dumps(payload).encode("utf-8")
    status, resp = post_signed_webhook(args.target_url, args.secret_file, "paperless_digest", encoded)
    if not (200 <= status < 300):
        sys.stderr.write(f"[paperless-digest] webhook POST failed: HTTP {status} {resp!r}\n")
        return 1
    save_json_state(state_path, next_state)
    return 0
