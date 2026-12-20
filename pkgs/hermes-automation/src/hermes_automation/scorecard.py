"""Zero-token Weekly Hermes Self-Scorecard summarizing throughput, crashes, tokens, disk, and drops."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths
from hermes_automation.disk import dir_size_bytes, format_bytes_human
from hermes_automation.hermes_store import (
    collect_pending_approvals_digest,
    find_kanban_dbs,
    open_sqlite_ro,
)
from hermes_automation.timeutil import parse_timestamp, utc_now_ts

_ISO_PREFIX_RE = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)")


def _model_family(model_name: str) -> str:
    low = model_name.strip().lower()
    if "claude" in low:
        return "claude"
    if any(tok in low for tok in ("codex", "gpt", "o1", "o3", "o4")):
        return "codex"
    if "gemini" in low or "agy" in low:
        return "gemini"
    return "other"


def _collect_kanban_metrics(state_root: Path, cutoff: float) -> dict[str, Any]:
    done_in_window = 0
    status_counts = {"blocked": 0, "review": 0, "scheduled": 0, "todo": 0, "ready": 0}
    spawned = 0
    completed_events = 0
    crashed = 0
    gave_up = 0
    worker_lost = 0

    for _board, db_path in find_kanban_dbs(state_root):
        try:
            with open_sqlite_ro(db_path) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "tasks" in tables:
                    tcols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
                    if "status" in tcols:
                        for (st,) in conn.execute("SELECT status FROM tasks").fetchall():
                            s = str(st or "").strip().lower()
                            if s in status_counts:
                                status_counts[s] += 1
                        if "completed_at" in tcols:
                            for (raw_ts,) in conn.execute(
                                "SELECT completed_at FROM tasks WHERE status = 'done'"
                            ).fetchall():
                                ts = parse_timestamp(raw_ts)
                                if ts is not None and ts >= cutoff:
                                    done_in_window += 1
                if "task_events" in tables:
                    ecols = {row[1] for row in conn.execute("PRAGMA table_info(task_events)")}
                    kind_col = (
                        "kind" if "kind" in ecols else ("event_type" if "event_type" in ecols else None)
                    )
                    if kind_col and "created_at" in ecols:
                        for kind, raw_ts in conn.execute(
                            f"SELECT {kind_col}, created_at FROM task_events WHERE created_at >= ?",
                            (cutoff,),
                        ).fetchall():
                            ts = parse_timestamp(raw_ts)
                            if ts is None or ts < cutoff:
                                continue
                            k = str(kind or "").strip().lower()
                            if k == "spawned":
                                spawned += 1
                            elif k == "completed":
                                completed_events += 1
                            elif k == "crashed":
                                crashed += 1
                            elif k == "gave_up":
                                gave_up += 1
                            elif k == "worker_lost":
                                worker_lost += 1
        except sqlite3.Error:
            continue

    failures = crashed + gave_up + worker_lost
    denom = max(spawned, completed_events + failures, 1)
    crash_rate = round((failures / denom) * 100.0, 1) if (spawned or completed_events or failures) else 0.0
    return {
        "done_in_window": max(done_in_window, completed_events),
        "blocked": status_counts["blocked"],
        "review": status_counts["review"],
        "scheduled": status_counts["scheduled"],
        "todo_ready": status_counts["todo"] + status_counts["ready"],
        "spawned": spawned,
        "crashed": crashed,
        "gave_up": gave_up,
        "worker_lost": worker_lost,
        "crash_rate_pct": crash_rate,
    }


def _collect_token_metrics(state_root: Path, cutoff: float) -> dict[str, Any]:
    dbs: list[tuple[str, Path]] = [("default", state_root / "state.db")]
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            if prof.is_dir():
                dbs.append((prof.name, prof / "state.db"))

    by_profile: dict[str, dict[str, int]] = {}
    by_family: dict[str, dict[str, int]] = {}

    for prof_name, db_path in dbs:
        if not db_path.is_file():
            continue
        try:
            with open_sqlite_ro(db_path) as conn:
                cols = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
                if "input_tokens" not in cols or "started_at" not in cols:
                    continue
                model_expr = "COALESCE(model, '')" if "model" in cols else "''"
                out_expr = "COALESCE(output_tokens, 0)" if "output_tokens" in cols else "0"
                cache_expr = "COALESCE(cache_read_tokens, 0)" if "cache_read_tokens" in cols else "0"
                ts_expr = (
                    "COALESCE(last_activity_at, started_at)" if "last_activity_at" in cols else "started_at"
                )
                rows = conn.execute(
                    f"SELECT {model_expr}, COALESCE(input_tokens, 0), {out_expr}, {cache_expr}, {ts_expr} "
                    "FROM sessions"
                ).fetchall()
        except sqlite3.Error:
            continue
        for model, in_tok, out_tok, cache_tok, raw_ts in rows:
            ts = parse_timestamp(raw_ts)
            if ts is None or ts < cutoff:
                continue
            fam = _model_family(str(model or ""))
            in_i = int(in_tok or 0)
            out_i = int(out_tok or 0)
            cache_i = int(cache_tok or 0)
            p_acc = by_profile.setdefault(prof_name, {"input": 0, "output": 0, "cache_read": 0})
            p_acc["input"] += in_i
            p_acc["output"] += out_i
            p_acc["cache_read"] += cache_i
            f_acc = by_family.setdefault(fam, {"input": 0, "output": 0, "cache_read": 0})
            f_acc["input"] += in_i
            f_acc["output"] += out_i
            f_acc["cache_read"] += cache_i

    return {"by_profile": by_profile, "by_family": by_family}


def _collect_log_and_drop_metrics(logs_dir: Path, cutoff: float) -> dict[str, Any]:
    if not logs_dir.is_dir():
        return {"logs_bytes": 0, "largest_log": None, "webhook_drops_window": 0, "webhook_drops_total": 0}
    total_bytes = 0
    largest_name = ""
    largest_bytes = 0
    for path in sorted(logs_dir.iterdir()):
        if not path.is_file():
            continue
        try:
            sz = path.stat().st_size
        except OSError:
            continue
        total_bytes += sz
        if sz > largest_bytes:
            largest_bytes = sz
            largest_name = path.name

    drops_total = 0
    drops_window = 0
    gw_log = logs_dir / "gateway.stderr.log"
    if gw_log.is_file():
        try:
            with gw_log.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if "Job is already being fired" not in line:
                        continue
                    drops_total += 1
                    m = _ISO_PREFIX_RE.search(line)
                    if m:
                        ts = parse_timestamp(m.group(1))
                        if ts is not None and ts >= cutoff:
                            drops_window += 1
        except OSError:
            pass

    return {
        "logs_bytes": total_bytes,
        "largest_log": {"name": largest_name, "bytes": largest_bytes} if largest_name else None,
        "webhook_drops_window": drops_window,
        "webhook_drops_total": drops_total,
    }


def collect_hermes_scorecard(
    state_root: Path,
    user_home: Path,
    *,
    days: int = 7,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Collect read-only weekly health, throughput, token, storage, and webhook-drop metrics."""
    now = utc_now_ts() if now_ts is None else now_ts
    cutoff = now - max(1, int(days)) * 86400.0
    kanban = _collect_kanban_metrics(state_root, cutoff)
    tokens = _collect_token_metrics(state_root, cutoff)
    approvals = collect_pending_approvals_digest(state_root)
    log_info = _collect_log_and_drop_metrics(user_home / "logs", cutoff)
    hermes_bytes = dir_size_bytes(state_root, timeout=30) if state_root.is_dir() else 0
    boards_dir = state_root / "kanban" / "boards"
    boards_bytes = dir_size_bytes(boards_dir, timeout=30) if boards_dir.is_dir() else 0

    return {
        "days": int(days),
        "kanban": kanban,
        "tokens": tokens,
        "storage": {
            "hermes_home_bytes": hermes_bytes,
            "kanban_boards_bytes": boards_bytes,
            "logs_bytes": log_info["logs_bytes"],
            "largest_log": log_info["largest_log"],
        },
        "approvals": {
            "raw_memory": approvals.raw_memory,
            "raw_skills": approvals.raw_skills,
            "raw_total": approvals.raw_total,
            "group_count": len(approvals.groups),
        },
        "webhook_drops": {
            "window": log_info["webhook_drops_window"],
            "total": log_info["webhook_drops_total"],
        },
    }


def format_hermes_scorecard(data: Mapping[str, Any]) -> str:
    """Render a concise, zero-em-dash Markdown self-scorecard."""
    days = int(data.get("days") or 7)
    kb = data.get("kanban") or {}
    tok = data.get("tokens") or {}
    st = data.get("storage") or {}
    ap = data.get("approvals") or {}
    wd = data.get("webhook_drops") or {}

    lines = [
        f"### Weekly Hermes Self-Scorecard (last {days}d)",
        "",
        f"- **Kanban:** {kb.get('done_in_window', 0)} done in {days}d; "
        f"currently {kb.get('blocked', 0)} blocked, {kb.get('review', 0)} review, "
        f"{kb.get('scheduled', 0)} scheduled, {kb.get('todo_ready', 0)} todo/ready.",
        f"- **Run stability:** {kb.get('crash_rate_pct', 0.0)}% failure rate "
        f"(spawned={kb.get('spawned', 0)}, crashed={kb.get('crashed', 0)}, "
        f"gave_up={kb.get('gave_up', 0)}, worker_lost={kb.get('worker_lost', 0)}).",
    ]

    by_family = tok.get("by_family") or {}
    if by_family:
        fam_parts = [
            f"`{fam}`={vals['input']:,}in/{vals['output']:,}out/{vals['cache_read']:,}cache"
            for fam, vals in sorted(by_family.items(), key=lambda kv: -kv[1]["input"])
        ]
        lines.append("- **Token burn (by family):** " + ", ".join(fam_parts))
    else:
        lines.append("- **Token burn (by family):** none recorded in window.")

    largest = st.get("largest_log")
    largest_txt = f" (largest: `{largest['name']}` {format_bytes_human(largest['bytes'])})" if largest else ""
    lines.append(
        f"- **Storage:** `~/.hermes`={format_bytes_human(int(st.get('hermes_home_bytes') or 0))}, "
        f"`kanban/boards`={format_bytes_human(int(st.get('kanban_boards_bytes') or 0))}, "
        f"`~/logs`={format_bytes_human(int(st.get('logs_bytes') or 0))}{largest_txt}."
    )
    lines.append(
        f"- **Pending approvals:** {ap.get('raw_total', 0)} raw "
        f"({ap.get('raw_memory', 0)} memory, {ap.get('raw_skills', 0)} skills) "
        f"in {ap.get('group_count', 0)} deduplicated group(s)."
    )
    lines.append(
        f"- **Webhook drops (`Job is already being fired`):** "
        f"{wd.get('window', 0)} in {days}d ({wd.get('total', 0)} total in current log)."
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hermes-scorecard",
        description="Print the Weekly Hermes Self-Scorecard.",
    )
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--state-root", type=Path, default=None)
    parser.add_argument("--user-home", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    data = collect_hermes_scorecard(
        args.state_root or paths.state_root,
        args.user_home or paths.user_home,
        days=args.days,
    )
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(format_hermes_scorecard(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
