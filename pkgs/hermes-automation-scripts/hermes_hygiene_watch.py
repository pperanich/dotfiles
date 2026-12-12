#!/usr/bin/env python3
"""Zero-token local hygiene watchdog for stuck Kanban cards, pending approvals, and Rex sessions."""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any


def _parse_iso_or_epoch(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def find_kanban_dbs(state_root: Path) -> list[tuple[str, Path]]:
    dbs: list[tuple[str, Path]] = []
    root_db = state_root / "kanban.db"
    if root_db.is_file():
        dbs.append(("default", root_db))
    boards_dir = state_root / "kanban" / "boards"
    if boards_dir.is_dir():
        for board in sorted(boards_dir.iterdir()):
            db = board / "kanban.db"
            if db.is_file():
                dbs.append((board.name, db))
    return dbs


def scan_stuck_kanban_cards(
    state_root: Path, stale_hours: float = 24.0, now_ts: float | None = None
) -> list[dict[str, Any]]:
    now = time.time() if now_ts is None else now_ts
    cutoff = now - stale_hours * 3600.0
    stuck: list[dict[str, Any]] = []
    for board, db_path in find_kanban_dbs(state_root):
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
                if "status" not in cols:
                    continue
                time_col = "updated_at" if "updated_at" in cols else "created_at"
                assignee_expr = "assignee" if "assignee" in cols else "''"
                rows = conn.execute(
                    f"SELECT id, title, status, {assignee_expr}, {time_col} "
                    "FROM tasks WHERE status IN ('blocked', 'review')"
                ).fetchall()
            finally:
                conn.close()
        except Exception:
            continue
        for tid, title, status, assignee, ts_raw in rows:
            ts = _parse_iso_or_epoch(ts_raw)
            if ts is not None and ts <= cutoff:
                stuck.append(
                    {
                        "board": board,
                        "id": str(tid),
                        "title": str(title or ""),
                        "status": str(status),
                        "assignee": str(assignee or "unassigned"),
                        "age_hours": round((now - ts) / 3600.0, 1),
                    }
                )
    return stuck


def scan_pending_approvals(state_root: Path, threshold: int = 5) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    candidates: list[tuple[str, Path]] = [("default", state_root / "pending")]
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            candidates.append((prof.name, prof / "pending"))
    for prof_name, pending_dir in candidates:
        if not pending_dir.is_dir():
            continue
        mem_cnt = len(list((pending_dir / "memory").glob("*.json"))) if (pending_dir / "memory").is_dir() else 0
        sk_cnt = len(list((pending_dir / "skills").glob("*.json"))) if (pending_dir / "skills").is_dir() else 0
        total = mem_cnt + sk_cnt
        if total > threshold:
            alerts.append(
                {"profile": prof_name, "memory": mem_cnt, "skills": sk_cnt, "total": total}
            )
    return alerts


def list_local_rex_sessions() -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["rex", "--autostart=false", "ls", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            return []
        data = json.loads(proc.stdout)
        return data.get("sessions", []) if isinstance(data, dict) else []
    except Exception:
        return []


def run_hygiene(
    state_root: Path,
    stale_hours: float = 24.0,
    pending_threshold: int = 5,
    max_rex_sessions: int = 4,
    now_ts: float | None = None,
    rex_lister=list_local_rex_sessions,
) -> str:
    stuck = scan_stuck_kanban_cards(state_root, stale_hours=stale_hours, now_ts=now_ts)
    pending = scan_pending_approvals(state_root, threshold=pending_threshold)
    rex_sessions = [
        s for s in rex_lister() if isinstance(s, dict) and s.get("label") not in ("hermes-cli",)
    ]
    too_many_rex = len(rex_sessions) > max_rex_sessions

    if not stuck and not pending and not too_many_rex:
        return ""

    lines = ["### Hermes Hygiene Alert", ""]
    if stuck:
        lines.append(f"**Stuck Kanban cards (>{int(stale_hours)}h in `blocked`/`review`):**")
        for c in stuck:
            lines.append(
                f"- `[{c['board']}]` #{c['id']} (`{c['status']}`, `{c['assignee']}`, {c['age_hours']}h): {c['title']}"
            )
        lines.append("")
    if pending:
        lines.append(f"**Pending approval queue buildup (>{pending_threshold} items):**")
        for p in pending:
            lines.append(
                f"- `{p['profile']}`: {p['total']} pending ({p['memory']} memory, {p['skills']} skills)"
            )
        lines.append("")
    if too_many_rex:
        labels = ", ".join(f"`{s.get('label') or s.get('session_id')}`" for s in rex_sessions)
        lines.append(f"**Lingering Rex worker sessions ({len(rex_sessions)} > {max_rex_sessions}):** {labels}")
        lines.append("")
    return "\n".join(lines).strip()


def main() -> int:
    hermes_home = Path(os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")))
    default_root = hermes_home.parent.parent if hermes_home.parent.name == "profiles" else hermes_home
    state_root = Path(os.environ.get("HERMES_STATE_ROOT", str(default_root)))
    out = run_hygiene(
        state_root=state_root,
        stale_hours=float(os.environ.get("HERMES_KANBAN_STALE_HOURS", "24")),
        pending_threshold=int(os.environ.get("HERMES_PENDING_WARN_COUNT", "5")),
        max_rex_sessions=int(os.environ.get("HERMES_MAX_REX_SESSIONS", "4")),
    )
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
