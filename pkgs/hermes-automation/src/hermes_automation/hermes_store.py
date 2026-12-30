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
    state_entered_ts: float | None = None


@dataclass(frozen=True, slots=True)
class UpcomingKanbanCard:
    board: str
    card_id: str
    title: str
    status: str
    priority: int
    assignee: str
    summary: str


@dataclass(frozen=True, slots=True)
class MarkedKanbanTask:
    board: str
    card_id: str
    title: str
    status: str
    assignee: str
    marker_text: str
    implementer: str | None
    completion_contract: str = ""
    scheduled_until: str = ""


@dataclass(frozen=True, slots=True)
class ActiveKanbanTask:
    board: str
    card_id: str
    title: str
    status: str
    assignee: str
    body: str
    result: str
    comments: tuple[str, ...]
    completion_contract: str = ""
    idempotency_key: str = ""


@dataclass(frozen=True, slots=True)
class CompletedKanbanTask:
    board: str
    card_id: str
    title: str
    assignee: str
    completed_ts: float
    result_excerpt: str


@dataclass(frozen=True, slots=True)
class PendingApprovalSummary:
    profile: str
    memory: int
    skills: int

    @property
    def total(self) -> int:
        return self.memory + self.skills


@dataclass(frozen=True, slots=True)
class PendingApprovalGroup:
    profile: str
    subsystem: str
    target: str
    action: str
    file_count: int
    op_count: int
    latest_summary: str
    oldest_ts: float | None
    newest_ts: float | None
    sample_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PendingApprovalsReport:
    raw_memory: int
    raw_skills: int
    groups: tuple[PendingApprovalGroup, ...]
    profile_counts: tuple[PendingApprovalSummary, ...]

    @property
    def raw_total(self) -> int:
        return self.raw_memory + self.raw_skills


@dataclass(frozen=True, slots=True)
class WikiReviewItem:
    filename: str
    title: str
    mtime: float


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


_EVENT_STATUS_MAP: dict[str, str] = {
    "blocked": "blocked",
    "block_loop_detected": "blocked",
    "review_requested": "review",
    "scheduled": "scheduled",
    "claimed": "in_progress",
    "owner_admitted": "in_progress",
    "spawned": "in_progress",
    "completed": "done",
    "archived": "archived",
}
_EVENT_STATUS_DEFAULT_READY = frozenset({"unblocked", "promoted", "changes_requested"})


def _parse_event_payload_dict(raw_payload: Any) -> dict[str, Any]:
    if not raw_payload or not isinstance(raw_payload, str):
        return {}
    try:
        parsed = json.loads(raw_payload)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _extract_event_status(kind: str, raw_payload: Any) -> str | None:
    norm_kind = kind.strip().lower()
    if norm_kind in _EVENT_STATUS_MAP:
        return _EVENT_STATUS_MAP[norm_kind]
    if norm_kind in _EVENT_STATUS_DEFAULT_READY:
        payload = _parse_event_payload_dict(raw_payload)
        for key in ("status", "new_status", "to_status", "to"):
            val = str(payload.get(key) or "").strip().lower()
            if val:
                return val
        return "ready"
    if norm_kind == "status":
        payload = _parse_event_payload_dict(raw_payload)
        for key in ("status", "new_status", "to_status", "to"):
            val = str(payload.get(key) or "").strip().lower()
            if val:
                return val
        return None
    if norm_kind == "created":
        payload = _parse_event_payload_dict(raw_payload)
        val = str(payload.get("status") or "").strip().lower()
        return val or None
    return None


def _resolve_state_entry_ts(
    conn: sqlite3.Connection,
    task_id: str,
    current_status: str,
) -> float | None:
    """Return the timestamp when *task_id* entered its current contiguous *current_status* interval."""
    target = current_status.strip().lower()
    if not target:
        return None
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "task_events" not in tables:
        return None
    ecols = {row[1] for row in conn.execute("PRAGMA table_info(task_events)")}
    kind_col = "kind" if "kind" in ecols else ("event_type" if "event_type" in ecols else None)
    payload_col = "payload" if "payload" in ecols else ("data" if "data" in ecols else None)
    if not kind_col or "created_at" not in ecols:
        return None
    select_payload = payload_col if payload_col else "NULL"
    rows = conn.execute(
        f"SELECT {kind_col}, {select_payload}, created_at FROM task_events "
        "WHERE task_id = ? ORDER BY created_at ASC, rowid ASC",
        (task_id,),
    ).fetchall()
    in_target = False
    interval_start: float | None = None
    for raw_kind, raw_payload, raw_ts in rows:
        mapped = _extract_event_status(str(raw_kind or ""), raw_payload)
        if mapped is None:
            continue
        if mapped == target:
            if not in_target:
                in_target = True
                interval_start = parse_timestamp(raw_ts)
        else:
            in_target = False
            interval_start = None
    return interval_start if in_target else None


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
                has_updated_at = "updated_at" in cols
                updated_expr = "updated_at" if has_updated_at else "NULL"
                created_expr = "created_at" if "created_at" in cols else "NULL"
                assignee_expr = "assignee" if "assignee" in cols else "''"
                rows = conn.execute(
                    f"SELECT id, title, status, {assignee_expr}, {updated_expr}, {created_expr} "
                    f"FROM tasks WHERE status IN ({placeholders}) ORDER BY id DESC{limit_sql}",
                    tuple(statuses),
                ).fetchall()
                for tid, title, status, assignee, updated_raw, created_raw in rows:
                    status_str = str(status)
                    event_ts = _resolve_state_entry_ts(conn, str(tid), status_str)
                    updated_col_ts = parse_timestamp(updated_raw) if has_updated_at else None
                    state_entered_ts = event_ts if event_ts is not None else updated_col_ts
                    updated_ts = (
                        state_entered_ts if state_entered_ts is not None else parse_timestamp(created_raw)
                    )
                    cards.append(
                        KanbanCard(
                            board=board,
                            card_id=str(tid),
                            title=str(title or ""),
                            status=status_str,
                            assignee=str(assignee or "unassigned"),
                            updated_ts=updated_ts,
                            state_entered_ts=state_entered_ts,
                        )
                    )
        except sqlite3.Error:
            continue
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
            has_updated_at = "updated_at" in cols
            updated_expr = "updated_at" if has_updated_at else "NULL"
            created_expr = "created_at" if "created_at" in cols else "NULL"
            assignee_expr = "assignee" if "assignee" in cols else "''"
            rows = conn.execute(
                f"SELECT id, title, status, {assignee_expr}, {updated_expr}, {created_expr} "
                f"FROM tasks WHERE status IN ({placeholders}) ORDER BY id ASC",
                tuple(statuses),
            ).fetchall()
            for tid, title, status, assignee, updated_raw, created_raw in rows:
                status_str = str(status)
                event_ts = _resolve_state_entry_ts(conn, str(tid), status_str)
                updated_col_ts = parse_timestamp(updated_raw) if has_updated_at else None
                state_entered_ts = event_ts if event_ts is not None else updated_col_ts
                updated_ts = (
                    state_entered_ts if state_entered_ts is not None else parse_timestamp(created_raw)
                )
                cards.append(
                    KanbanCard(
                        board=board,
                        card_id=str(tid),
                        title=str(title or ""),
                        status=status_str,
                        assignee=str(assignee or "unassigned"),
                        updated_ts=updated_ts,
                        state_entered_ts=state_entered_ts,
                    )
                )
    except sqlite3.Error:
        return []
    return cards


def query_upcoming_board_tasks(
    state_root: Path,
    board: str,
    *,
    statuses: Sequence[str] = ("ready", "triage"),
    limit: int = 10,
    max_summary_chars: int = 160,
) -> list[UpcomingKanbanCard]:
    """Return top upcoming tasks in *statuses* on *board*, ordered by priority then status."""
    if not statuses or limit <= 0:
        return []
    db_path = (
        state_root / "kanban.db"
        if board == "default"
        else state_root / "kanban" / "boards" / board / "kanban.db"
    )
    if not db_path.is_file():
        return []
    placeholders = ", ".join("?" for _ in statuses)
    status_rank = {status: idx for idx, status in enumerate(statuses)}
    raw_items: list[tuple[int, int, float, str, UpcomingKanbanCard]] = []
    try:
        with open_sqlite_ro(db_path) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "tasks" not in tables:
                return []
            cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
            if "id" not in cols or "status" not in cols:
                return []
            title_expr = "title" if "title" in cols else "''"
            priority_expr = "priority" if "priority" in cols else "0"
            assignee_expr = "assignee" if "assignee" in cols else "''"
            body_expr = "body" if "body" in cols else "''"
            created_expr = "created_at" if "created_at" in cols else "NULL"
            rows = conn.execute(
                f"SELECT id, {title_expr}, status, {priority_expr}, {assignee_expr}, "
                f"{body_expr}, {created_expr} "
                f"FROM tasks WHERE status IN ({placeholders})",
                tuple(statuses),
            ).fetchall()
            for tid, title, status, priority_raw, assignee, body, created_raw in rows:
                status_str = str(status or "")
                try:
                    priority = int(priority_raw) if priority_raw is not None else 0
                except (TypeError, ValueError):
                    priority = 0
                created_ts = parse_timestamp(created_raw)
                summary = " ".join(str(body or "").split())
                if len(summary) > max_summary_chars:
                    summary = summary[: max(0, max_summary_chars - 3)].rstrip() + "..."
                card = UpcomingKanbanCard(
                    board=board,
                    card_id=str(tid),
                    title=" ".join(str(title or "").split()),
                    status=status_str,
                    priority=priority,
                    assignee=str(assignee or "unassigned"),
                    summary=summary,
                )
                raw_items.append(
                    (
                        -priority,
                        status_rank.get(status_str, len(status_rank)),
                        created_ts if created_ts is not None else float("inf"),
                        card.card_id,
                        card,
                    )
                )
    except sqlite3.Error:
        return []
    raw_items.sort(key=lambda item: item[:4])
    return [item[4] for item in raw_items[:limit]]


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


def _current_scheduled_wait_text(
    conn: sqlite3.Connection,
    tid: Any,
    *,
    tables: set[str],
    comment_col: str,
    event_kind_col: str,
    event_payload_col: str,
    result_text: str,
    body_text: str,
) -> str | None:
    """Return only the active scheduling reason for *tid*, ignoring historical markers."""
    if event_kind_col and event_payload_col:
        row = conn.execute(
            f"SELECT {event_payload_col} FROM task_events "
            f"WHERE task_id = ? AND lower({event_kind_col}) = 'scheduled' "
            "ORDER BY rowid DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if row is not None:
            raw = str(row[0] or "")
            payload = _parse_event_payload_dict(raw)
            reason = payload.get("reason")
            return str(reason) if isinstance(reason, str) else raw

    if "task_runs" in tables:
        rcols = {row[1] for row in conn.execute("PRAGMA table_info(task_runs)")}
        if "outcome" in rcols and "summary" in rcols:
            row = conn.execute(
                "SELECT summary FROM task_runs "
                "WHERE task_id = ? AND lower(outcome) = 'scheduled' "
                "ORDER BY rowid DESC LIMIT 1",
                (tid,),
            ).fetchone()
            if row is not None:
                return str(row[0] or "")

    if comment_col:
        sched_row = conn.execute(
            f"SELECT {comment_col} FROM task_comments "
            f"WHERE task_id = ? AND upper(substr(ltrim({comment_col}), 1, 10)) = 'SCHEDULED:' "
            "ORDER BY rowid DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if sched_row is not None:
            return str(sched_row[0] or "")
        latest_row = conn.execute(
            f"SELECT {comment_col} FROM task_comments WHERE task_id = ? ORDER BY rowid DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if latest_row is not None:
            return str(latest_row[0] or "")

    return result_text or body_text or None


def query_marked_kanban_tasks(
    state_root: Path,
    *,
    statuses: Sequence[str],
    marker_prefix: str,
    current_wait_only: bool = False,
) -> list[MarkedKanbanTask]:
    """Find tasks in *statuses* carrying *marker_prefix* (or only in the active wait when *current_wait_only*)."""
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
                contract_expr = "completion_contract" if "completion_contract" in tcols else "''"
                sched_until_expr = "scheduled_until" if "scheduled_until" in tcols else "''"
                rows = conn.execute(
                    f"SELECT id, title, status, {assignee_expr}, {body_expr}, {result_expr}, "
                    f"{contract_expr}, {sched_until_expr} "
                    f"FROM tasks WHERE status IN ({placeholders}) ORDER BY id ASC",
                    tuple(statuses),
                ).fetchall()
                has_comments = "task_comments" in tables
                comment_col = ""
                if has_comments:
                    ccols = {row[1] for row in conn.execute("PRAGMA table_info(task_comments)")}
                    comment_col = "body" if "body" in ccols else ("content" if "content" in ccols else "")
                has_events = "task_events" in tables
                event_kind_col = ""
                event_col = ""
                if has_events:
                    ecols = {row[1] for row in conn.execute("PRAGMA table_info(task_events)")}
                    event_kind_col = (
                        "kind" if "kind" in ecols else ("event_type" if "event_type" in ecols else "")
                    )
                    event_col = "payload" if "payload" in ecols else ("data" if "data" in ecols else "")

                for tid, title, status, assignee, body, result, contract, sched_until in rows:
                    if current_wait_only:
                        active_text = _current_scheduled_wait_text(
                            conn,
                            tid,
                            tables=tables,
                            comment_col=comment_col,
                            event_kind_col=event_kind_col,
                            event_payload_col=event_col,
                            result_text=str(result or ""),
                            body_text=str(body or ""),
                        )
                        matched = active_text if active_text and marker_prefix in active_text else None
                    else:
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
                            completion_contract=str(contract or ""),
                            scheduled_until=str(sched_until or "").strip(),
                        )
                    )
        except sqlite3.Error:
            continue
    return found


def query_active_kanban_tasks(
    state_root: Path,
    *,
    board: str | None = None,
    statuses: Sequence[str] = ("blocked", "scheduled", "review", "todo", "ready"),
) -> list[ActiveKanbanTask]:
    """Return active tasks with body, result, comments, and contract across boards or one board."""
    if not statuses:
        return []
    if board is not None:
        db_path = (
            state_root / "kanban.db"
            if board == "default"
            else state_root / "kanban" / "boards" / board / "kanban.db"
        )
        targets = [(board, db_path)] if db_path.is_file() else []
    else:
        targets = find_kanban_dbs(state_root)
    placeholders = ", ".join("?" for _ in statuses)
    found: list[ActiveKanbanTask] = []
    for board_name, db_path in targets:
        try:
            with open_sqlite_ro(db_path) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "tasks" not in tables:
                    continue
                tcols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
                if "status" not in tcols or "id" not in tcols:
                    continue
                assignee_expr = "assignee" if "assignee" in tcols else "''"
                body_expr = "body" if "body" in tcols else "''"
                result_expr = "result" if "result" in tcols else "''"
                contract_expr = "completion_contract" if "completion_contract" in tcols else "''"
                idem_expr = "idempotency_key" if "idempotency_key" in tcols else "''"
                rows = conn.execute(
                    f"SELECT id, title, status, {assignee_expr}, {body_expr}, {result_expr}, "
                    f"{contract_expr}, {idem_expr} "
                    f"FROM tasks WHERE status IN ({placeholders}) ORDER BY id ASC",
                    tuple(statuses),
                ).fetchall()
                comment_col = ""
                if "task_comments" in tables:
                    ccols = {row[1] for row in conn.execute("PRAGMA table_info(task_comments)")}
                    comment_col = "body" if "body" in ccols else ("content" if "content" in ccols else "")
                for tid, title, status, assignee, body, result, contract, idem_key in rows:
                    comments: list[str] = []
                    if comment_col:
                        crows = conn.execute(
                            f"SELECT {comment_col} FROM task_comments WHERE task_id = ? ORDER BY rowid DESC LIMIT 20",
                            (tid,),
                        ).fetchall()
                        comments = [str(r[0] or "") for r in crows if r[0]]
                    found.append(
                        ActiveKanbanTask(
                            board=board_name,
                            card_id=str(tid),
                            title=str(title or ""),
                            status=str(status),
                            assignee=str(assignee or "unassigned"),
                            body=str(body or ""),
                            result=str(result or ""),
                            comments=tuple(comments),
                            completion_contract=str(contract or ""),
                            idempotency_key=str(idem_key or ""),
                        )
                    )
        except sqlite3.Error:
            continue
    return found


def query_recently_completed_kanban_tasks(
    state_root: Path,
    since_ts: float,
    *,
    limit: int = 15,
    max_result_chars: int = 200,
) -> list[CompletedKanbanTask]:
    """Return Kanban tasks completed after *since_ts* across all boards, newest first."""
    items: list[CompletedKanbanTask] = []
    for board, db_path in find_kanban_dbs(state_root):
        try:
            with open_sqlite_ro(db_path) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "tasks" not in tables:
                    continue
                tcols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
                if "status" not in tcols or "id" not in tcols:
                    continue
                assignee_expr = "assignee" if "assignee" in tcols else "''"
                result_expr = "result" if "result" in tcols else "''"
                done_expr = "completed_at" if "completed_at" in tcols else "NULL"
                has_events = "task_events" in tables
                rows = conn.execute(
                    f"SELECT id, title, {assignee_expr}, {result_expr}, {done_expr} "
                    "FROM tasks WHERE status = 'done'",
                ).fetchall()
                for tid, title, assignee, result, done_raw in rows:
                    done_ts = parse_timestamp(done_raw)
                    if done_ts is None and has_events:
                        done_ts = _resolve_state_entry_ts(conn, str(tid), "done")
                    if done_ts is None or done_ts <= since_ts:
                        continue
                    excerpt = " ".join(str(result or "").split())
                    if len(excerpt) > max_result_chars:
                        excerpt = excerpt[: max_result_chars - 3].rstrip() + "..."
                    items.append(
                        CompletedKanbanTask(
                            board=board,
                            card_id=str(tid),
                            title=str(title or ""),
                            assignee=str(assignee or "unassigned"),
                            completed_ts=done_ts,
                            result_excerpt=excerpt,
                        )
                    )
        except sqlite3.Error:
            continue
    items.sort(key=lambda item: item.completed_ts, reverse=True)
    return items[:limit]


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


def collect_pending_approvals_digest(
    state_root: Path,
    *,
    profile: str | None = None,
    since_ts: float | None = None,
    exclude_profiles: frozenset[str] = frozenset(),
) -> PendingApprovalsReport:
    """Read and deduplicate pending memory and skill approval files across profiles."""
    candidates: list[tuple[str, Path]] = [("default", state_root / "pending")]
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            if prof.is_dir():
                candidates.append((prof.name, prof / "pending"))

    buckets: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    profile_counts: list[PendingApprovalSummary] = []
    raw_memory = 0
    raw_skills = 0

    for prof_name, pending_dir in candidates:
        if profile is not None and prof_name != profile:
            continue
        if prof_name in exclude_profiles or not pending_dir.is_dir():
            continue
        prof_mem = 0
        prof_sk = 0
        for subsystem in ("memory", "skills"):
            sub_dir = pending_dir / subsystem
            if not sub_dir.is_dir():
                continue
            for path in sorted(sub_dir.glob("*.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(data, dict):
                    continue
                try:
                    mtime = os.stat(path).st_mtime
                except OSError:
                    mtime = 0.0
                ts = parse_timestamp(data.get("created_at"))
                if ts is None:
                    ts = mtime if mtime > 0 else None
                if since_ts is not None and (ts is None or ts <= since_ts):
                    continue
                if subsystem == "memory":
                    prof_mem += 1
                    raw_memory += 1
                else:
                    prof_sk += 1
                    raw_skills += 1
                item_id = str(data.get("id") or path.stem)
                summary = " ".join(str(data.get("summary") or "").split())
                default_action = str(data.get("action") or "update").strip().lower()
                payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
                raw_ops = payload.get("operations")
                ops = [op for op in raw_ops if isinstance(op, dict)] if isinstance(raw_ops, list) else []

                targets: list[tuple[str, str]] = []
                if subsystem == "skills":
                    if ops:
                        for op in ops:
                            name = str(op.get("name") or payload.get("name") or "unknown").strip()
                            act = str(op.get("action") or default_action).strip().lower()
                            targets.append((name or "unknown", act))
                    else:
                        name = str(payload.get("name") or "").strip() or (
                            summary[:80].lower() if summary else path.stem
                        )
                        targets.append((name, default_action))
                else:
                    mem_key = summary.lower()[:120] if summary else path.stem
                    mem_act = (
                        str(ops[0].get("action") or default_action).strip().lower() if ops else default_action
                    )
                    targets.append((mem_key, mem_act))

                seen_keys_in_file: set[tuple[str, str, str, str]] = set()
                for target_key, act in targets:
                    key = (prof_name, subsystem, target_key, act)
                    entry = buckets.get(key)
                    if entry is None:
                        entry = {
                            "file_count": 0,
                            "op_count": 0,
                            "latest_summary": summary,
                            "oldest_ts": ts,
                            "newest_ts": ts,
                            "sample_ids": [],
                        }
                        buckets[key] = entry
                    entry["op_count"] += 1
                    if key not in seen_keys_in_file:
                        seen_keys_in_file.add(key)
                        entry["file_count"] += 1
                        if len(entry["sample_ids"]) < 3:
                            entry["sample_ids"].append(item_id)
                    if ts is not None:
                        if entry["oldest_ts"] is None or ts < entry["oldest_ts"]:
                            entry["oldest_ts"] = ts
                        if entry["newest_ts"] is None or ts >= entry["newest_ts"]:
                            entry["newest_ts"] = ts
                            if summary:
                                entry["latest_summary"] = summary
                    elif not entry["latest_summary"] and summary:
                        entry["latest_summary"] = summary
        if prof_mem or prof_sk:
            profile_counts.append(PendingApprovalSummary(profile=prof_name, memory=prof_mem, skills=prof_sk))

    groups = [
        PendingApprovalGroup(
            profile=prof,
            subsystem=sub,
            target=tgt,
            action=act,
            file_count=entry["file_count"],
            op_count=entry["op_count"],
            latest_summary=entry["latest_summary"],
            oldest_ts=entry["oldest_ts"],
            newest_ts=entry["newest_ts"],
            sample_ids=tuple(entry["sample_ids"]),
        )
        for (prof, sub, tgt, act), entry in buckets.items()
    ]
    groups.sort(key=lambda g: (-g.file_count, -g.op_count, g.profile, g.subsystem, g.target))
    profile_counts.sort(key=lambda s: (-s.total, s.profile))
    return PendingApprovalsReport(
        raw_memory=raw_memory,
        raw_skills=raw_skills,
        groups=tuple(groups),
        profile_counts=tuple(profile_counts),
    )


def list_pending_wiki_reviews(wiki_dir: Path) -> list[str]:
    """Return sorted Markdown filenames awaiting review in ``<wiki_dir>/review/``."""
    review_dir = wiki_dir / "review"
    if not review_dir.is_dir():
        return []
    return [p.name for p in sorted(review_dir.glob("*.md")) if p.name != "README.md"]


def list_pending_wiki_review_details(wiki_dir: Path) -> list[WikiReviewItem]:
    """Return filename, first heading, and mtime for Markdown drafts in ``<wiki_dir>/review/``."""
    review_dir = wiki_dir / "review"
    if not review_dir.is_dir():
        return []
    items: list[WikiReviewItem] = []
    for path in sorted(review_dir.glob("*.md")):
        if path.name == "README.md":
            continue
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            mtime = 0.0
        title = path.stem
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[:20]:
                stripped = line.strip()
                if stripped.startswith("# "):
                    title = stripped[2:].strip() or path.stem
                    break
        except OSError:
            pass
        items.append(WikiReviewItem(filename=path.name, title=title, mtime=mtime))
    return items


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
