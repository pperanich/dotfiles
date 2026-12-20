"""Read-only queries against Hermes SQLite databases, approval queues, and wiki reviews."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from hermes_automation.disk import repo_origin_slug
from hermes_automation.timeutil import parse_timestamp


@dataclass(frozen=True, slots=True)
class KanbanCard:
    board: str
    card_id: str
    title: str
    status: str
    assignee: str
    updated_ts: float | None


@dataclass(frozen=True, slots=True)
class MarkedKanbanTask:
    board: str
    card_id: str
    title: str
    status: str
    assignee: str
    marker_text: str
    implementer: str | None


@dataclass(frozen=True, slots=True)
class PendingApprovalSummary:
    profile: str
    memory: int
    skills: int

    @property
    def total(self) -> int:
        return self.memory + self.skills


@dataclass(frozen=True, slots=True)
class SentCronNotice:
    timestamp: str
    job_name: str
    excerpt: str


@contextmanager
def open_sqlite_ro(db_path: Path, *, timeout: float = 2.0) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=timeout)
    try:
        yield conn
    finally:
        conn.close()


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


def query_all_kanban_task_statuses(state_root: Path) -> dict[tuple[str, str], str]:
    """Return ``{(board, task_id): status}`` across default and per-board Kanban databases."""
    statuses: dict[tuple[str, str], str] = {}
    for board, db_path in find_kanban_dbs(state_root):
        try:
            with open_sqlite_ro(db_path) as conn:
                cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
                if "status" not in cols or "id" not in cols:
                    continue
                for tid, status in conn.execute("SELECT id, status FROM tasks").fetchall():
                    statuses[(board, str(tid))] = str(status or "")
        except sqlite3.Error:
            continue
    return statuses


def query_waiting_kanban_cards(
    state_root: Path,
    *,
    statuses: Sequence[str] = ("blocked", "review"),
    limit_per_board: int | None = None,
) -> list[KanbanCard]:
    """Return Kanban cards matching *statuses* across default and per-board databases."""
    if not statuses:
        return []
    placeholders = ", ".join("?" for _ in statuses)
    limit_sql = f" LIMIT {int(limit_per_board)}" if limit_per_board is not None else ""
    cards: list[KanbanCard] = []

    for board, db_path in find_kanban_dbs(state_root):
        try:
            with open_sqlite_ro(db_path) as conn:
                cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
                if "status" not in cols:
                    continue
                time_expr = (
                    "updated_at"
                    if "updated_at" in cols
                    else ("created_at" if "created_at" in cols else "NULL")
                )
                assignee_expr = "assignee" if "assignee" in cols else "''"
                rows = conn.execute(
                    f"SELECT id, title, status, {assignee_expr}, {time_expr} "
                    f"FROM tasks WHERE status IN ({placeholders}) ORDER BY id DESC{limit_sql}",
                    tuple(statuses),
                ).fetchall()
        except sqlite3.Error:
            continue

        for tid, title, status, assignee, ts_raw in rows:
            cards.append(
                KanbanCard(
                    board=board,
                    card_id=str(tid),
                    title=str(title or ""),
                    status=str(status),
                    assignee=str(assignee or "unassigned"),
                    updated_ts=parse_timestamp(ts_raw),
                )
            )
    return cards


def load_board_repos(state_root: Path) -> dict[str, str]:
    """Map Gitea repo slugs (owner/name) to non-archived Kanban board slugs via board.json workdirs."""
    boards_dir = state_root / "kanban" / "boards"
    if not boards_dir.is_dir():
        return {}
    mapping: dict[str, str] = {}
    for board in sorted(boards_dir.iterdir()):
        cfg_path = board / "board.json"
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or data.get("archived"):
            continue
        raw_wd = str(data.get("default_workdir") or "").strip()
        if not raw_wd:
            continue
        slug = repo_origin_slug(Path(raw_wd))
        if slug:
            mapping[slug] = board.name
    return mapping


def query_board_tasks(
    state_root: Path,
    board: str,
    *,
    statuses: Sequence[str],
) -> list[KanbanCard]:
    """Return tasks in *statuses* on a single Kanban board."""
    if not statuses:
        return []
    db_path = (
        state_root / "kanban.db"
        if board == "default"
        else state_root / "kanban" / "boards" / board / "kanban.db"
    )
    if not db_path.is_file():
        return []
    placeholders = ", ".join("?" for _ in statuses)
    cards: list[KanbanCard] = []
    try:
        with open_sqlite_ro(db_path) as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            if "status" not in cols:
                return []
            time_expr = (
                "updated_at" if "updated_at" in cols else ("created_at" if "created_at" in cols else "NULL")
            )
            assignee_expr = "assignee" if "assignee" in cols else "''"
            rows = conn.execute(
                f"SELECT id, title, status, {assignee_expr}, {time_expr} "
                f"FROM tasks WHERE status IN ({placeholders}) ORDER BY id ASC",
                tuple(statuses),
            ).fetchall()
    except sqlite3.Error:
        return []
    for tid, title, status, assignee, ts_raw in rows:
        cards.append(
            KanbanCard(
                board=board,
                card_id=str(tid),
                title=str(title or ""),
                status=str(status),
                assignee=str(assignee or "unassigned"),
                updated_ts=parse_timestamp(ts_raw),
            )
        )
    return cards


def _resolve_implementer_from_events(
    conn: sqlite3.Connection, task_id: str, current_assignee: str
) -> str | None:
    if current_assignee and current_assignee not in {"critic", "unassigned"}:
        return current_assignee
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "task_events" not in tables:
        return None
    cols = {row[1] for row in conn.execute("PRAGMA table_info(task_events)")}
    kind_col = "event_type" if "event_type" in cols else ("kind" if "kind" in cols else None)
    payload_col = "payload" if "payload" in cols else ("data" if "data" in cols else None)
    if not kind_col or not payload_col:
        return None
    rows = conn.execute(
        f"SELECT {kind_col}, {payload_col} FROM task_events WHERE task_id = ? ORDER BY rowid DESC LIMIT 20",
        (task_id,),
    ).fetchall()
    for _kind, raw_payload in rows:
        if not raw_payload:
            continue
        try:
            payload = json.loads(raw_payload) if isinstance(raw_payload, str) else {}
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        for key in ("previous_assignee", "from_assignee", "implementer", "original_assignee", "assignee"):
            cand = str(payload.get(key) or "").strip()
            if cand and cand not in {"critic", "unassigned"}:
                return cand
    return None


def query_marked_kanban_tasks(
    state_root: Path,
    *,
    statuses: Sequence[str],
    marker_prefix: str,
) -> list[MarkedKanbanTask]:
    """Find tasks in *statuses* carrying *marker_prefix* in comments, events, body, or result."""
    if not statuses or not marker_prefix:
        return []
    placeholders = ", ".join("?" for _ in statuses)
    found: list[MarkedKanbanTask] = []
    for board, db_path in find_kanban_dbs(state_root):
        try:
            with open_sqlite_ro(db_path) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "tasks" not in tables:
                    continue
                tcols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
                if "status" not in tcols:
                    continue
                assignee_expr = "assignee" if "assignee" in tcols else "''"
                body_expr = "body" if "body" in tcols else "''"
                result_expr = "result" if "result" in tcols else "''"
                rows = conn.execute(
                    f"SELECT id, title, status, {assignee_expr}, {body_expr}, {result_expr} "
                    f"FROM tasks WHERE status IN ({placeholders}) ORDER BY id ASC",
                    tuple(statuses),
                ).fetchall()
                has_comments = "task_comments" in tables
                comment_col = ""
                if has_comments:
                    ccols = {row[1] for row in conn.execute("PRAGMA table_info(task_comments)")}
                    comment_col = "body" if "body" in ccols else ("content" if "content" in ccols else "")
                has_events = "task_events" in tables
                event_col = ""
                if has_events:
                    ecols = {row[1] for row in conn.execute("PRAGMA table_info(task_events)")}
                    event_col = "payload" if "payload" in ecols else ("data" if "data" in ecols else "")

                for tid, title, status, assignee, body, result in rows:
                    texts: list[str] = []
                    if has_comments and comment_col:
                        crows = conn.execute(
                            f"SELECT {comment_col} FROM task_comments WHERE task_id = ? ORDER BY rowid DESC LIMIT 20",
                            (tid,),
                        ).fetchall()
                        texts.extend(str(r[0] or "") for r in crows)
                    if has_events and event_col:
                        erows = conn.execute(
                            f"SELECT {event_col} FROM task_events WHERE task_id = ? ORDER BY rowid DESC LIMIT 20",
                            (tid,),
                        ).fetchall()
                        texts.extend(str(r[0] or "") for r in erows)
                    texts.append(str(result or ""))
                    texts.append(str(body or ""))

                    matched = next((t for t in texts if marker_prefix in t), None)
                    if matched is None:
                        continue
                    assignee_str = str(assignee or "unassigned")
                    implementer = _resolve_implementer_from_events(conn, str(tid), assignee_str)
                    found.append(
                        MarkedKanbanTask(
                            board=board,
                            card_id=str(tid),
                            title=str(title or ""),
                            status=str(status),
                            assignee=assignee_str,
                            marker_text=matched,
                            implementer=implementer,
                        )
                    )
        except sqlite3.Error:
            continue
    return found


def count_recent_sessions(state_root: Path, since_ts: float) -> list[dict[str, Any]]:
    """Count non-hidden active sessions updated after *since_ts* across all profiles."""
    dbs: list[tuple[str, Path]] = []
    root_db = state_root / "state.db"
    if root_db.is_file():
        dbs.append(("default", root_db))
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            db = prof / "state.db"
            if db.is_file():
                dbs.append((prof.name, db))

    results: list[dict[str, Any]] = []
    for name, db_path in dbs:
        try:
            with open_sqlite_ro(db_path) as conn:
                cur = conn.execute(
                    """
                    SELECT count(*)
                    FROM sessions
                    WHERE COALESCE(last_activity_at, started_at) > ?
                      AND COALESCE(hidden, 0) = 0
                      AND COALESCE(message_count, 0) > 0
                    """,
                    (since_ts,),
                )
                count = int(cur.fetchone()[0])
        except sqlite3.Error:
            continue
        if count > 0:
            results.append({"profile": name, "count": count})
    return results


def scan_pending_approvals(state_root: Path, *, threshold: int = 5) -> list[PendingApprovalSummary]:
    """Return profiles whose pending memory+skill approval files exceed *threshold*."""
    candidates: list[tuple[str, Path]] = [("default", state_root / "pending")]
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            candidates.append((prof.name, prof / "pending"))

    alerts: list[PendingApprovalSummary] = []
    for prof_name, pending_dir in candidates:
        if not pending_dir.is_dir():
            continue
        mem_dir = pending_dir / "memory"
        sk_dir = pending_dir / "skills"
        mem_cnt = len(list(mem_dir.glob("*.json"))) if mem_dir.is_dir() else 0
        sk_cnt = len(list(sk_dir.glob("*.json"))) if sk_dir.is_dir() else 0
        summary = PendingApprovalSummary(profile=prof_name, memory=mem_cnt, skills=sk_cnt)
        if summary.total > threshold:
            alerts.append(summary)
    return alerts


def list_pending_wiki_reviews(wiki_dir: Path) -> list[str]:
    """Return sorted Markdown filenames awaiting review in ``<wiki_dir>/review/``."""
    review_dir = wiki_dir / "review"
    if not review_dir.is_dir():
        return []
    return [p.name for p in sorted(review_dir.glob("*.md")) if p.name != "README.md"]


def _extract_cron_response_body(raw_text: str) -> str:
    if "**Status:** silent (empty output)" in raw_text:
        return ""
    for marker in ("\n## Response\n", "\n## Output\n", "\n---\n"):
        if marker in raw_text:
            body = raw_text.rsplit(marker, 1)[1].strip()
            return "" if body == "[SILENT]" else body
    stripped = raw_text.strip()
    return "" if stripped == "[SILENT]" else stripped


def _load_profile_job_names(state_root: Path, profile: str) -> dict[str, str]:
    jobs_path = state_root / "profiles" / profile / "cron" / "jobs.json"
    if not jobs_path.is_file():
        return {}
    try:
        data = json.loads(jobs_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    raw_jobs = data.get("jobs", []) if isinstance(data, dict) else data
    if not isinstance(raw_jobs, list):
        return {}
    return {
        str(j["id"]): str(j["name"])
        for j in raw_jobs
        if isinstance(j, dict) and j.get("id") and j.get("name")
    }


def recent_profile_cron_responses(
    state_root: Path,
    profile: str,
    *,
    now_ts: float,
    lookback_days: float = 7.0,
    limit: int = 12,
    max_chars: int = 240,
    tz_name: str = "America/New_York",
) -> list[SentCronNotice]:
    """Return recent non-silent cron responses for *profile* to prevent repeat notifications."""
    out_root = state_root / "profiles" / profile / "cron" / "output"
    if not out_root.is_dir():
        return []

    cutoff = now_ts - (lookback_days * 86400.0)
    job_names = _load_profile_job_names(state_root, profile)
    tz = ZoneInfo(tz_name)
    candidates: list[tuple[float, str, Path]] = []

    for job_dir in sorted(out_root.iterdir()):
        if not job_dir.is_dir():
            continue
        job_name = job_names.get(job_dir.name, job_dir.name)
        for path in job_dir.glob("*.md"):
            try:
                mtime = os.stat(path).st_mtime
            except OSError:
                continue
            if mtime >= cutoff:
                candidates.append((mtime, job_name, path))

    candidates.sort(key=lambda item: item[0], reverse=True)
    notices: list[SentCronNotice] = []
    for mtime, job_name, path in candidates:
        if len(notices) >= limit:
            break
        try:
            body = _extract_cron_response_body(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if not body:
            continue
        one_line = " ".join(body.split())
        if len(one_line) > max_chars:
            one_line = one_line[: max_chars - 3].rstrip() + "..."
        ts_str = datetime.fromtimestamp(mtime, tz=tz).strftime("%Y-%m-%d %H:%M %Z")
        notices.append(SentCronNotice(timestamp=ts_str, job_name=job_name, excerpt=one_line))
    return notices
