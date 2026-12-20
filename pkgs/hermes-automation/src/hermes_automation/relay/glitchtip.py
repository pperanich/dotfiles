"""GlitchTip new-issue and spike watcher pushing signed Hermes webhooks."""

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

MAX_GLITCHTIP_EVENT_CHARS = 6000


def _summarize_glitchtip_event(
    event: dict[str, Any], *, max_chars: int = MAX_GLITCHTIP_EVENT_CHARS
) -> dict[str, Any]:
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
            stack = (val.get("stacktrace") or {}).get("frames") or []
            for frame in stack[-10:]:
                if not isinstance(frame, dict):
                    continue
                fn = frame.get("filename") or frame.get("absPath") or "?"
                line = frame.get("lineNo") or "?"
                func = frame.get("function") or "?"
                frames.append(f"{fn}:{line} in {func}")
    tags = {
        str(tag["key"]): str(tag.get("value") or "")
        for tag in event.get("tags") or []
        if isinstance(tag, dict) and tag.get("key")
    }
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
    *,
    heartbeat_days: int = 30,
    force_heartbeat: bool = False,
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
        orgs = http_get_json(f"{base}/api/0/organizations/", headers)
        if not isinstance(orgs, list) or not orgs:
            raise RuntimeError("No GlitchTip organizations accessible with provided token")
        slug = str(orgs[0].get("slug") or "")

    query = urllib.parse.urlencode({"query": "is:unresolved", "limit": "25"})
    issues = http_get_json(f"{base}/api/0/organizations/{slug}/issues/?{query}", headers)
    if not isinstance(issues, list):
        issues = []

    loaded, _ = load_json_state(state_path)
    state = loaded or {}
    prev_counts: dict[str, int] = {str(k): int(v) for k, v in (state.get("issue_counts") or {}).items()}
    bootstrapped = bool(state.get("bootstrapped", False))

    triggered: list[dict[str, Any]] = []
    next_counts = dict(prev_counts)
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
                ev = http_get_json(f"{base}/api/0/issues/{iid}/events/latest/", headers)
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

    if len(next_counts) > 500:
        for old_k in list(next_counts.keys())[:-500]:
            del next_counts[old_k]

    ref_now = now or datetime.datetime.now(datetime.UTC)
    now_iso = ref_now.isoformat()
    last_sent = str(state.get("last_sent_at") or "")
    last_hb = str(state.get("last_heartbeat_at") or "")
    next_state: dict[str, Any] = {
        "bootstrapped": True,
        "issue_counts": next_counts,
        "last_checked_at": now_iso,
        "last_sent_at": last_sent,
        "last_heartbeat_at": last_hb,
    }
    if not triggered:
        anchor_ts = max(parse_timestamp(last_sent) or 0.0, parse_timestamp(last_hb) or 0.0)
        if anchor_ts == 0.0:
            next_state["last_heartbeat_at"] = now_iso
            if not force_heartbeat:
                return None, next_state
        due = force_heartbeat or (
            heartbeat_days > 0 and (ref_now.timestamp() - anchor_ts) >= heartbeat_days * 86400.0
        )
        if due:
            next_state["last_heartbeat_at"] = now_iso
            hb_payload = {
                "organization": slug,
                "count": 0,
                "heartbeat": True,
                "checked_at": now_iso,
                "unresolved_seen": len(issues),
                "issues": [],
            }
            return hb_payload, next_state
        return None, next_state

    next_state["last_sent_at"] = now_iso
    payload = {
        "organization": slug,
        "count": len(triggered),
        "generated_at": now_iso,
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
        heartbeat_days=args.heartbeat_days,
        force_heartbeat=args.send_heartbeat,
    )
    if payload is None:
        save_json_state(state_path, next_state)
        return 0
    encoded = json.dumps(payload).encode("utf-8")
    status, resp = post_signed_webhook(args.target_url, args.secret_file, "glitchtip_alert", encoded)
    if not (200 <= status < 300):
        sys.stderr.write(f"[glitchtip-watch] webhook POST failed: HTTP {status} {resp!r}\n")
        return 1
    save_json_state(state_path, next_state)
    return 0
