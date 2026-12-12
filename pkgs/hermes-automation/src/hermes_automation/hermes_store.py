"""Read-only queries against Hermes SQLite databases, approval queues, and wiki reviews."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
class PendingApprovalSummary:
    profile: str
    memory: int
    skills: int

    @property
    def total(self) -> int:
        return self.memory + self.skills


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
