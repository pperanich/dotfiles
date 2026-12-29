"""Scoped triage-to-ready Kanban promotion tool for ferro, feedme, and golfcoach orchestrators."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

# Hard allowlist: only ferro, feedme, and golfcoach may promote triage cards, and only on their own boards.
ALLOWED_PROFILE_BOARDS: dict[str, tuple[str, str]] = {
    "ferro": ("ferro", "pperanich/ferro"),
    "feedme": ("feed-me", "pperanich/feed-me"),
    "golfcoach": ("golf-swing-coach", "pperanich/golf-swing-coach"),
}

ACTIVE_STATUSES: tuple[str, ...] = ("ready", "running", "in_progress", "review", "scheduled")
MAX_ACTIVE_CAP = 2
MIN_REASON_CHARS = 10
MAX_REASON_CHARS = 400

_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_HUMAN_TITLE_PREFIX_RE = re.compile(r"^\s*(?:owner|operator)\s*:", re.IGNORECASE)
_HOLD_MARKER_RE = re.compile(
    r"(?:<!--\s*hermes-hold\b|hold\s+before\b|owner\s+approval\s+required"
    r"|approval-required\s+list|do\s+not\s+auto-?promote|outside\s+the\s+owner-approved)",
    re.IGNORECASE,
)

KANBAN_PROMOTE_TRIAGE_TOOL_SCHEMA: dict[str, Any] = {
    "name": "kanban_promote_triage",
    "description": (
        "Promote one eligible triage Kanban card to ready on this project's own board "
        "(strictly scoped to ferro, feedme, and golfcoach orchestrators). Enforces the active-card cap (<= 2), "
        "green main CI, assignee match, zero open parent dependencies, and zero prior block recurrences, "
        "preserving the card's existing spec untouched and recording the prioritization rationale."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "description": "Kanban task ID currently in triage (e.g. t_1234abcd).",
            },
            "reason": {
                "type": "string",
                "description": (
                    "Concise 1-sentence rationale explaining why this card is the best next pick "
                    "based on project status and feature priority (10 to 400 chars)."
                ),
            },
            "board": {
                "type": "string",
                "description": "Optional board slug (must match this profile's own board if passed).",
            },
            "max_active": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_ACTIVE_CAP,
                "description": f"Active-card ceiling on the board (1 to {MAX_ACTIVE_CAP}, default {MAX_ACTIVE_CAP}).",
            },
        },
        "required": ["task_id", "reason"],
    },
}


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra})


def _is_delegated_child(env: Mapping[str, str]) -> bool:
    return str(env.get("HERMES_DELEGATED_CHILD_CONTEXT") or "").strip().lower() in _TRUTHY_ENV


def _resolve_hermes_home(
    hermes_home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    if hermes_home is not None:
        return hermes_home.expanduser()
    if env is not None:
        raw = str(env.get("HERMES_HOME") or "").strip()
        if raw:
            return Path(raw).expanduser()
        home_raw = str(env.get("HOME") or "").strip()
        return (Path(home_raw).expanduser() if home_raw else Path.home()) / ".hermes"
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home()).expanduser()
    except Exception:
        raw = os.environ.get("HERMES_HOME", "").strip()
        return Path(raw).expanduser() if raw else Path.home() / ".hermes"


def _resolve_state_root(hermes_home: Path, env: Mapping[str, str]) -> Path:
    raw_root = str(env.get("HERMES_STATE_ROOT") or "").strip()
    if raw_root:
        return Path(raw_root).expanduser()
    if hermes_home.parent.name == "profiles":
        return hermes_home.parent.parent
    return hermes_home


def _resolve_active_profile(
    hermes_home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    source_env = os.environ if env is None else env
    home = _resolve_hermes_home(hermes_home=hermes_home, env=env)
    # Profile home path is authoritative so env vars cannot spoof another profile.
    if home.parent.name == "profiles" and home.name:
        return home.name.strip().lower()
    for key in ("HERMES_PROFILE", "HERMES_PROFILE_NAME"):
        val = str(source_env.get(key) or "").strip().lower()
        if val:
            return val
    return "default"


def is_triage_promote_allowed_for_active_profile(
    *,
    hermes_home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Enabled only for non-worker ferro and feedme sessions."""
    source_env = os.environ if env is None else env
    if _is_delegated_child(source_env):
        return False
    if str(source_env.get("HERMES_KANBAN_TASK") or "").strip():
        return False
    profile = _resolve_active_profile(hermes_home=hermes_home, env=env)
    return profile in ALLOWED_PROFILE_BOARDS


def read_main_ci_state(state_root: Path, repo: str) -> str:
    """Return normalized main CI state from gitea-main-health.json ('green'/'red'/'pending'/'unknown')."""
    health_path = state_root / "state" / "gitea-main-health.json"
    if not health_path.is_file():
        return "unknown"
    try:
        data = json.loads(health_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "unknown"
    if not isinstance(data, dict):
        return "unknown"
    repos = data.get("repos")
    if not isinstance(repos, dict):
        return "unknown"
    entry = repos.get(repo)
    if not isinstance(entry, dict):
        return "unknown"
    return str(entry.get("state") or "unknown").strip().lower() or "unknown"


def _count_live_queued_todo(
    conn: sqlite3.Connection,
    *,
    expected_assignee: str,
    cols: set[str],
    tables: set[str],
) -> int:
    """Count todo cards for expected_assignee whose open parents are all active or live-queued."""
    assignee_expr = "assignee" if "assignee" in cols else "''"
    rows = conn.execute(f"SELECT id, status, {assignee_expr} FROM tasks").fetchall()
    status_by_id = {str(r[0]): str(r[1] or "").strip().lower() for r in rows}
    assignee_by_id = {str(r[0]): str(r[2] or "").strip().lower() for r in rows}

    parents_by_child: dict[str, list[str]] = {}
    if "task_links" in tables:
        for parent_id, child_id in conn.execute("SELECT parent_id, child_id FROM task_links").fetchall():
            parents_by_child.setdefault(str(child_id), []).append(str(parent_id))

    live_ids = {tid for tid, st in status_by_id.items() if st in ACTIVE_STATUSES}
    todo_ids = [tid for tid, st in status_by_id.items() if st == "todo"]
    changed = True
    while changed:
        changed = False
        for tid in todo_ids:
            if tid in live_ids:
                continue
            open_parents = [
                pid
                for pid in parents_by_child.get(tid, ())
                if status_by_id.get(pid, "") not in {"done", "archived"}
            ]
            if all(pid in live_ids for pid in open_parents):
                live_ids.add(tid)
                changed = True
    want = expected_assignee.strip().lower()
    return sum(1 for tid in todo_ids if tid in live_ids and assignee_by_id.get(tid, "") == want)


def check_promotion_eligibility(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    expected_assignee: str,
    max_active: int,
) -> tuple[dict[str, Any] | None, str | None]:
    """Verify board concurrency cap, task state, assignee, block history, and parent links."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
    if "id" not in cols or "status" not in cols:
        return None, "kanban database missing required tasks columns"
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    placeholders = ", ".join("?" for _ in ACTIVE_STATUSES)
    active_count = int(
        conn.execute(
            f"SELECT count(*) FROM tasks WHERE status IN ({placeholders})",
            ACTIVE_STATUSES,
        ).fetchone()[0]
    )
    queued_count = _count_live_queued_todo(
        conn, expected_assignee=expected_assignee, cols=cols, tables=tables
    )
    if active_count + queued_count >= max_active:
        if queued_count > 0:
            return None, (
                f"board already has {active_count} active + {queued_count} live queued todo card(s) "
                f"(cap {max_active}); let the queued backlog drain first"
            )
        return None, (
            f"board already has {active_count} active card(s) (cap {max_active}); "
            "wait for an active slot to free up"
        )

    title_expr = "title" if "title" in cols else "''"
    body_expr = "COALESCE(body, '')" if "body" in cols else "''"
    assignee_expr = "assignee" if "assignee" in cols else "''"
    block_rec_expr = "COALESCE(block_recurrences, 0)" if "block_recurrences" in cols else "0"
    block_kind_expr = "COALESCE(block_kind, '')" if "block_kind" in cols else "''"

    row = conn.execute(
        f"SELECT id, {title_expr}, {body_expr}, status, {assignee_expr}, {block_rec_expr}, {block_kind_expr} "
        "FROM tasks WHERE id = ?",
        (task_id,),
    ).fetchone()
    if row is None:
        return None, f"task {task_id} not found on board"

    tid, title, body, status, assignee, block_rec, block_kind = row
    title_str = str(title or "")
    body_str = str(body or "")
    status_str = str(status or "").strip().lower()
    if status_str != "triage":
        return None, f"task {tid} is {status_str!r}; only 'triage' tasks can be promoted"

    assignee_str = str(assignee or "").strip().lower()
    if assignee_str != expected_assignee.lower():
        return None, (
            f"task {tid} is assigned to {assignee_str or 'unassigned'!r}; "
            f"only @{expected_assignee} cards may be promoted by this profile"
        )

    if _HUMAN_TITLE_PREFIX_RE.search(title_str):
        return None, f"task {tid} is an Owner/Operator checklist and requires manual promotion"

    comment_texts: list[str] = []
    if "task_comments" in tables:
        ccols = {r[1] for r in conn.execute("PRAGMA table_info(task_comments)")}
        cbody = "body" if "body" in ccols else ("content" if "content" in ccols else "")
        if cbody:
            comment_texts = [
                str(r[0] or "")
                for r in conn.execute(
                    f"SELECT {cbody} FROM task_comments WHERE task_id = ? ORDER BY rowid DESC LIMIT 10",
                    (task_id,),
                ).fetchall()
            ]
    if any(_HOLD_MARKER_RE.search(text) for text in (title_str, body_str, *comment_texts)):
        return None, f"task {tid} carries an explicit owner hold or approval-required marker"

    if int(block_rec or 0) > 0 or str(block_kind or "").strip():
        return None, (
            f"task {tid} has prior block history (block_recurrences={int(block_rec or 0)}, "
            f"block_kind={str(block_kind or '')!r}); requires manual review before promotion"
        )

    if "task_links" in tables:
        open_parents = conn.execute(
            "SELECT p.id, p.status FROM task_links l "
            "JOIN tasks p ON p.id = l.parent_id "
            "WHERE l.child_id = ? AND p.status NOT IN ('done', 'archived')",
            (task_id,),
        ).fetchall()
        if open_parents:
            names = ", ".join(f"{p[0]} ({p[1]})" for p in open_parents)
            return None, f"task {tid} has unsatisfied parent dependencies: {names}"

    return {"task_id": str(tid), "title": str(title or ""), "active_before": active_count}, None


def _default_promote_triage(
    board: str,
    task_id: str,
    *,
    profile: str,
    reason: str,
    max_active: int,
) -> dict[str, Any]:
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    conn = kbc.connect(board=board)
    try:
        info, err = check_promotion_eligibility(
            conn,
            task_id,
            expected_assignee=profile,
            max_active=max_active,
        )
        if err or info is None:
            return {"ok": False, "error": err or "task is not eligible for promotion"}

        specified = kb.specify_triage_task(conn, task_id, author=profile)
        if not specified:
            return {"ok": False, "error": f"task {task_id} could not be moved out of triage"}

        task = kb.get_task(conn, task_id)
        if task is None:
            return {"ok": False, "error": f"task {task_id} disappeared after specify"}

        if task.status == "todo":
            promoted, perr = kb.promote_task(conn, task_id, actor=profile, reason=reason)
            if not promoted:
                return {"ok": False, "error": perr or f"task {task_id} could not be promoted to ready"}
            task = kb.get_task(conn, task_id)

        final_status = getattr(task, "status", "") if task is not None else ""
        if final_status != "ready":
            return {
                "ok": False,
                "error": f"task {task_id} landed in unexpected status {final_status!r} instead of 'ready'",
            }

        kb.add_comment(conn, task_id, profile, f"Promoted triage -> ready: {reason}")

        placeholders = ", ".join("?" for _ in ACTIVE_STATUSES)
        active_after = int(
            conn.execute(
                f"SELECT count(*) FROM tasks WHERE status IN ({placeholders})",
                ACTIVE_STATUSES,
            ).fetchone()[0]
        )
        return {
            "ok": True,
            "board": board,
            "task_id": task_id,
            "title": info["title"],
            "status": "ready",
            "active_after": active_after,
            "cap": max_active,
            "reason": reason,
        }
    finally:
        conn.close()


def handle_kanban_promote_triage(
    params: Mapping[str, Any],
    *,
    hermes_home: Path | None = None,
    env: Mapping[str, str] | None = None,
    promote_fn: Callable[..., dict[str, Any]] | None = None,
) -> str:
    """Validate orchestrator scope, CI health, and args, then promote one triage card to ready."""
    source_env = os.environ if env is None else env
    if _is_delegated_child(source_env):
        return _err("kanban_promote_triage is unavailable to delegated child contexts")
    if str(source_env.get("HERMES_KANBAN_TASK") or "").strip():
        return _err("kanban_promote_triage is unavailable inside a dispatched Kanban worker")

    home = _resolve_hermes_home(hermes_home=hermes_home, env=env)
    profile = _resolve_active_profile(hermes_home=home, env=env)
    allowed = ALLOWED_PROFILE_BOARDS.get(profile)
    if allowed is None:
        return _err(
            f"kanban_promote_triage is disabled for profile {profile!r}; "
            f"allowed profiles: {', '.join(sorted(ALLOWED_PROFILE_BOARDS))}"
        )
    allowed_board, repo = allowed

    raw_board = params.get("board")
    if raw_board is not None:
        req_board = str(raw_board).strip()
        if req_board and req_board != allowed_board:
            return _err(
                f"profile {profile!r} may only promote on board {allowed_board!r}, not {req_board!r}"
            )

    task_id = str(params.get("task_id") or "").strip()
    if not _TASK_ID_RE.fullmatch(task_id):
        return _err("task_id must be a valid Kanban task identifier (e.g. t_1234abcd)")

    raw_reason = params.get("reason")
    reason = " ".join(str(raw_reason or "").split())
    if len(reason) < MIN_REASON_CHARS:
        return _err(f"reason must be at least {MIN_REASON_CHARS} characters explaining the priority choice")
    if len(reason) > MAX_REASON_CHARS:
        reason = reason[: MAX_REASON_CHARS - 3].rstrip() + "..."

    raw_cap = params.get("max_active")
    if raw_cap is None:
        max_active = MAX_ACTIVE_CAP
    elif isinstance(raw_cap, bool) or not isinstance(raw_cap, int) or raw_cap < 1 or raw_cap > MAX_ACTIVE_CAP:
        return _err(f"max_active must be an integer between 1 and {MAX_ACTIVE_CAP}")
    else:
        max_active = raw_cap

    state_root = _resolve_state_root(home, source_env)
    ci_state = read_main_ci_state(state_root, repo)
    if ci_state == "red":
        return _err(
            f"main CI is currently red for {repo}; refusing to promote triage cards until main recovers"
        )

    runner = promote_fn or _default_promote_triage
    try:
        result = runner(
            allowed_board,
            task_id,
            profile=profile,
            reason=reason,
            max_active=max_active,
        )
    except Exception as exc:
        return _err(f"failed to promote {task_id} on {allowed_board}: {exc}")

    return json.dumps(result)
