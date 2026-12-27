"""Zero-token local hygiene watchdog with state diffing and lightweight doctor checks."""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_float, env_int
from hermes_automation.hermes_store import (
    open_sqlite_ro,
    query_waiting_kanban_cards,
    scan_pending_approvals,
)
from hermes_automation.rex import list_sessions
from hermes_automation.state import load_json_state, save_json_state
from hermes_automation.timeutil import parse_timestamp

IGNORED_REX_LABELS = frozenset({"hermes-cli"})
POLICY_MAX_SECTION_CHARS = 4000
AGENTS_MAX_CHARS = 8000
DEFAULT_KANBAN_MAX_GB = 10.0
DEFAULT_LOG_MAX_MB = 100.0
DEFAULT_PENDING_DELTA_STEP = 10
DEFAULT_MAX_TOKENS_PER_TURN = 250_000
DEFAULT_MAX_INPUT_TOKENS = 5_000_000
DEFAULT_MAX_BOT_CHAT_MESSAGES = 500
DEFAULT_MAX_BOT_CHAT_MIB = 4.0
DEFAULT_DELIVERY_STALE_MINUTES = 15.0
_YAML_POLICY_FILE_RE = re.compile(r"^\s*(?:common_file|file)\s*:\s*['\"]?([^'\"#\n]+?)['\"]?\s*(?:#.*)?$")
_STUCK_BUCKET_ORDER = {"24h": 1, "72h": 2, "168h": 3, "unknown": 1}


def _parse_terminal_cwd_from_yaml(text: str) -> str | None:
    """Extract scalar ``terminal.cwd`` from config.yaml without third-party YAML deps."""
    in_terminal = False
    terminal_indent = 0
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if in_terminal and indent <= terminal_indent:
            in_terminal = False
        if not in_terminal:
            if re.match(r"^terminal\s*:\s*(?:#.*)?$", stripped):
                in_terminal = True
                terminal_indent = indent
            continue
        m = re.match(r"^cwd\s*:\s*(.+?)\s*(?:#.*)?$", stripped)
        if m:
            val = m.group(1).strip().strip("'\"")
            return val or None
    return None


def _dir_size_bytes(path: Path) -> int:
    try:
        proc = subprocess.run(
            ["du", "-sk", str(path)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return int(proc.stdout.split()[0]) * 1024
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    total = 0
    for root, _dirs, files in os.walk(path):
        for fname in files:
            try:
                total += os.lstat(Path(root) / fname).st_size
            except OSError:
                continue
    return total


def check_policy_budgets(
    wiki_dir: Path | None,
    *,
    max_chars: int = POLICY_MAX_SECTION_CHARS,
) -> list[dict[str, Any]]:
    """Return policy markdown files in <wiki_dir>/policies exceeding max_chars or missing."""
    if wiki_dir is None:
        return []
    pdir = wiki_dir / "policies"
    if not pdir.is_dir():
        return []
    names: list[str] = []
    roles_path = pdir / "roles.yaml"
    if roles_path.is_file():
        try:
            for line in roles_path.read_text(encoding="utf-8").splitlines():
                m = _YAML_POLICY_FILE_RE.match(line)
                if m:
                    fname = m.group(1).strip()
                    if fname and fname not in names:
                        names.append(fname)
        except OSError:
            pass
    if not names:
        names = [p.name for p in sorted(pdir.glob("*.md")) if p.name != "README.md"]

    violations: list[dict[str, Any]] = []
    for fname in names:
        target = pdir / fname
        if not target.is_file():
            violations.append({"file": fname, "chars": 0, "max_chars": max_chars, "issue": "missing"})
            continue
        try:
            length = len(target.read_text(encoding="utf-8").strip())
        except OSError:
            violations.append({"file": fname, "chars": 0, "max_chars": max_chars, "issue": "unreadable"})
            continue
        if length > max_chars:
            violations.append(
                {"file": fname, "chars": length, "max_chars": max_chars, "issue": "exceeds_budget"}
            )
    return violations


def check_agents_budgets(
    state_root: Path,
    user_home: Path | None,
    *,
    max_chars: int = AGENTS_MAX_CHARS,
) -> list[dict[str, Any]]:
    """Return AGENTS.md files exceeding *max_chars*."""
    candidates: list[Path] = []
    if user_home is not None:
        candidates.append(user_home / "workspace" / "AGENTS.md")
    candidates.append(state_root / "AGENTS.md")
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            if prof.is_dir():
                candidates.append(prof / "AGENTS.md")
    violations: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for path in candidates:
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        try:
            length = len(path.read_text(encoding="utf-8").strip())
        except OSError:
            continue
        if length > max_chars:
            label = (
                str(path.relative_to(user_home))
                if user_home and path.is_relative_to(user_home)
                else str(path)
            )
            violations.append(
                {"file": label, "chars": length, "max_chars": max_chars, "issue": "exceeds_budget"}
            )
    return violations


def check_profile_cwds(state_root: Path) -> list[dict[str, str]]:
    """Return profiles whose configured ``terminal.cwd`` directory does not exist."""
    configs: list[tuple[str, Path]] = [("default", state_root / "config.yaml")]
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            if prof.is_dir():
                configs.append((prof.name, prof / "config.yaml"))
    missing: list[dict[str, str]] = []
    for prof_name, cfg_path in configs:
        if not cfg_path.is_file():
            continue
        try:
            cwd = _parse_terminal_cwd_from_yaml(cfg_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if not cwd:
            continue
        expanded = Path(os.path.expanduser(cwd))
        if not expanded.is_dir():
            missing.append({"profile": prof_name, "cwd": cwd})
    return missing


def check_kanban_boards_disk(
    state_root: Path,
    *,
    max_gb: float = DEFAULT_KANBAN_MAX_GB,
) -> dict[str, Any] | None:
    """Return disk alert when ``<state_root>/kanban/boards`` exceeds *max_gb* GiB."""
    boards_dir = state_root / "kanban" / "boards"
    if not boards_dir.is_dir():
        return None
    size_bytes = _dir_size_bytes(boards_dir)
    gib = size_bytes / (1024.0**3)
    if gib <= max_gb:
        return None
    return {"path": str(boards_dir), "gib": round(gib, 2), "max_gb": max_gb}


def check_log_sizes(
    logs_dir: Path | None,
    *,
    max_mb: float = DEFAULT_LOG_MAX_MB,
) -> list[dict[str, Any]]:
    """Return ``*.log`` files under *logs_dir* exceeding *max_mb* MiB."""
    if logs_dir is None or not logs_dir.is_dir():
        return []
    findings: list[dict[str, Any]] = []
    for path in sorted(logs_dir.glob("*.log")):
        try:
            mib = path.stat().st_size / (1024.0**2)
        except OSError:
            continue
        if mib > max_mb:
            findings.append({"file": path.name, "mib": round(mib, 1), "max_mb": max_mb})
    return findings


def check_bloated_sessions(
    state_root: Path,
    *,
    max_tokens_per_turn: int = DEFAULT_MAX_TOKENS_PER_TURN,
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS,
    max_bot_chat_messages: int = DEFAULT_MAX_BOT_CHAT_MESSAGES,
    max_bot_chat_mib: float = DEFAULT_MAX_BOT_CHAT_MIB,
) -> list[dict[str, Any]]:
    """Return active non-archived sessions exceeding prompt-size or Bot Chat size thresholds."""
    dbs: list[tuple[str, Path]] = [("default", state_root / "state.db")]
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            if prof.is_dir():
                dbs.append((prof.name, prof / "state.db"))
    findings: list[dict[str, Any]] = []
    max_bot_chat_bytes = int(max_bot_chat_mib * 1024 * 1024)
    for prof_name, db_path in dbs:
        if not db_path.is_file():
            continue
        msg_stats: dict[str, tuple[int, int]] = {}
        try:
            with open_sqlite_ro(db_path) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                cols = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
                if "id" not in cols or "input_tokens" not in cols:
                    continue
                ended_expr = "ended_at" if "ended_at" in cols else "NULL"
                end_reason_expr = "COALESCE(end_reason, '')" if "end_reason" in cols else "''"
                archived_expr = "COALESCE(archived, 0)" if "archived" in cols else "0"
                title_expr = "COALESCE(title, '')" if "title" in cols else "''"
                calls_expr = "COALESCE(api_call_count, 0)" if "api_call_count" in cols else "0"
                msgs_expr = "COALESCE(message_count, 0)" if "message_count" in cols else "0"
                cache_expr = "COALESCE(cache_read_tokens, 0)" if "cache_read_tokens" in cols else "0"
                if "ended_at" in cols or "archived" in cols:
                    bot_reaped = (
                        f"({title_expr} = 'Bot Chat' AND {end_reason_expr} = 'ws_orphan_reap')"
                        if "end_reason" in cols
                        else "0"
                    )
                    where_clause = f"WHERE {archived_expr} = 0 AND ({ended_expr} IS NULL OR {bot_reaped})"
                else:
                    where_clause = ""
                rows = conn.execute(
                    f"SELECT id, {title_expr}, {calls_expr}, {msgs_expr}, "
                    f"COALESCE(input_tokens, 0), {cache_expr} FROM sessions {where_clause}"
                ).fetchall()
                if "messages" in tables:
                    bot_ids = [str(sid) for sid, title, *_ in rows if str(title or "").strip() == "Bot Chat"]
                    for sid in bot_ids:
                        cnt, total_bytes = conn.execute(
                            "SELECT COUNT(*), COALESCE(SUM(length(content)), 0) "
                            "FROM messages WHERE session_id = ?",
                            (sid,),
                        ).fetchone()
                        msg_stats[sid] = (int(cnt or 0), int(total_bytes or 0))
        except sqlite3.Error:
            continue
        for sid, title, api_calls, msg_count, in_tok, cache_tok in rows:
            sid_str = str(sid)
            calls = max(int(api_calls or 0), int(msg_count or 0), 1)
            in_int = int(in_tok or 0)
            cache_int = int(cache_tok or 0)
            avg_per_turn = (in_int + cache_int) // calls
            is_bot_chat = str(title or "").strip() == "Bot Chat"
            stored_rows, stored_bytes = msg_stats.get(sid_str, (int(msg_count or 0), 0))
            bot_rows = max(int(msg_count or 0), stored_rows)
            bot_bloated = is_bot_chat and (
                bot_rows > max_bot_chat_messages or stored_bytes > max_bot_chat_bytes
            )
            if (
                avg_per_turn > max_tokens_per_turn
                or (not is_bot_chat and in_int > max_input_tokens)
                or bot_bloated
            ):
                findings.append(
                    {
                        "profile": prof_name,
                        "session_id": sid_str,
                        "title": str(title or ""),
                        "avg_tokens_per_turn": avg_per_turn,
                        "input_tokens": in_int,
                        "cache_read_tokens": cache_int,
                        "message_rows": bot_rows if is_bot_chat else int(msg_count or 0),
                        "content_mib": round(stored_bytes / (1024 * 1024), 2),
                    }
                )
    return findings


def check_unknown_admissions(state_root: Path) -> list[dict[str, Any]]:
    """Return profiles holding unsettled 'unknown' session admissions blocking replay."""
    dbs: list[tuple[str, Path]] = [("default", state_root / "state.db")]
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            if prof.is_dir():
                dbs.append((prof.name, prof / "state.db"))
    findings: list[dict[str, Any]] = []
    for prof_name, db_path in dbs:
        if not db_path.is_file():
            continue
        try:
            with open_sqlite_ro(db_path) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "session_admissions" not in tables:
                    continue
                cols = {row[1] for row in conn.execute("PRAGMA table_info(session_admissions)")}
                if "status" not in cols or "target_session_id" not in cols:
                    continue
                rows = conn.execute(
                    "SELECT DISTINCT target_session_id FROM session_admissions "
                    "WHERE status = 'unknown' ORDER BY target_session_id"
                ).fetchall()
        except sqlite3.Error:
            continue
        sessions = [str(r[0]) for r in rows if r and r[0]]
        if sessions:
            findings.append({"profile": prof_name, "count": len(sessions), "sessions": sessions})
    return findings


def check_stuck_cron_deliveries(
    state_root: Path,
    *,
    stale_minutes: float = DEFAULT_DELIVERY_STALE_MINUTES,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Return profiles with non-delivered cron delivery rows older than *stale_minutes*."""
    now = time.time() if now_ts is None else now_ts
    cutoff = now - stale_minutes * 60.0
    dbs: list[tuple[str, Path]] = [("default", state_root / "cron" / "deliveries.db")]
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            if prof.is_dir():
                dbs.append((prof.name, prof / "cron" / "deliveries.db"))
    findings: list[dict[str, Any]] = []
    for prof_name, db_path in dbs:
        if not db_path.is_file():
            continue
        try:
            with open_sqlite_ro(db_path) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "deliveries" not in tables:
                    continue
                cols = {row[1] for row in conn.execute("PRAGMA table_info(deliveries)")}
                if "status" not in cols or "created_at" not in cols:
                    continue
                rows = conn.execute(
                    "SELECT status, created_at FROM deliveries WHERE status != 'delivered'"
                ).fetchall()
        except sqlite3.Error:
            continue
        stuck_count = 0
        oldest_ts: float | None = None
        for _status, created_raw in rows:
            ts = parse_timestamp(created_raw)
            if ts is not None and ts <= cutoff:
                stuck_count += 1
                if oldest_ts is None or ts < oldest_ts:
                    oldest_ts = ts
        if stuck_count > 0:
            oldest_min = round((now - oldest_ts) / 60.0, 1) if oldest_ts is not None else None
            findings.append({"profile": prof_name, "count": stuck_count, "oldest_minutes": oldest_min})
    return findings


def scan_stuck_kanban_cards(
    state_root: Path,
    *,
    stale_hours: float = 24.0,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    now = time.time() if now_ts is None else now_ts
    cutoff = now - stale_hours * 3600.0
    stuck: list[dict[str, Any]] = []
    for card in query_waiting_kanban_cards(state_root):
        entered_ts = card.state_entered_ts
        if entered_ts is None:
            stuck.append(
                {
                    "board": card.board,
                    "id": card.card_id,
                    "title": card.title,
                    "status": card.status,
                    "assignee": card.assignee,
                    "age_hours": None,
                    "age_unknown": True,
                }
            )
            continue
        if entered_ts <= cutoff:
            stuck.append(
                {
                    "board": card.board,
                    "id": card.card_id,
                    "title": card.title,
                    "status": card.status,
                    "assignee": card.assignee,
                    "age_hours": round((now - entered_ts) / 3600.0, 1),
                    "age_unknown": False,
                }
            )
    return stuck


def _stuck_bucket(card: dict[str, Any], stale_hours: float) -> str:
    if card.get("age_unknown") or card.get("age_hours") is None:
        return "unknown"
    age = float(card["age_hours"])
    if age >= 168.0:
        return "168h"
    if age >= 72.0:
        return "72h"
    if age >= stale_hours:
        return "24h"
    return "24h"


def _diff_findings(
    prev_state: dict[str, Any],
    *,
    stuck: list[dict[str, Any]],
    pending: list[Any],
    policy_violations: list[dict[str, Any]],
    agents_violations: list[dict[str, Any]],
    rex_sessions: list[dict[str, Any]],
    too_many_rex: bool,
    missing_cwds: list[dict[str, str]],
    kanban_disk: dict[str, Any] | None,
    bloated_logs: list[dict[str, Any]],
    bloated_sessions: list[dict[str, Any]],
    stuck_deliveries: list[dict[str, Any]],
    unknown_admissions: list[dict[str, Any]],
    stale_hours: float,
    pending_delta_step: int,
    kanban_max_gb: float,
    log_max_mb: float,
    max_tokens_per_turn: int,
    max_input_tokens: int,
    max_bot_chat_messages: int,
    max_bot_chat_mib: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    prev_stuck = prev_state.get("stuck_cards") if isinstance(prev_state.get("stuck_cards"), dict) else {}
    next_stuck: dict[str, str] = {}
    emit_stuck: list[dict[str, Any]] = []
    for card in stuck:
        key = f"{card['board']}:{card['id']}"
        bucket = _stuck_bucket(card, stale_hours)
        next_stuck[key] = bucket
        prev_bucket = str(prev_stuck.get(key) or "")
        if not prev_bucket or (
            bucket != "unknown"
            and _STUCK_BUCKET_ORDER.get(bucket, 0) > _STUCK_BUCKET_ORDER.get(prev_bucket, 0)
        ):
            emit_stuck.append(card)

    prev_pending = prev_state.get("pending") if isinstance(prev_state.get("pending"), dict) else {}
    next_pending: dict[str, int] = {}
    emit_pending: list[Any] = []
    for item in pending:
        prev_cnt = prev_pending.get(item.profile)
        if prev_cnt is None or item.total >= int(prev_cnt) + pending_delta_step:
            emit_pending.append(item)
            next_pending[item.profile] = item.total
        else:
            next_pending[item.profile] = int(prev_cnt)

    prev_budgets = prev_state.get("budgets") if isinstance(prev_state.get("budgets"), dict) else {}
    next_budgets: dict[str, int] = {}
    emit_policy: list[dict[str, Any]] = []
    emit_agents: list[dict[str, Any]] = []
    for item in policy_violations:
        key = f"policy:{item['file']}"
        chars = int(item["chars"])
        next_budgets[key] = chars
        if key not in prev_budgets or chars > int(prev_budgets[key]):
            emit_policy.append(item)
    for item in agents_violations:
        key = f"agents:{item['file']}"
        chars = int(item["chars"])
        next_budgets[key] = chars
        if key not in prev_budgets or chars > int(prev_budgets[key]):
            emit_agents.append(item)

    prev_rex = prev_state.get("rex_ids") if isinstance(prev_state.get("rex_ids"), list) else []
    cur_rex_ids = (
        sorted(str(s.get("session_id") or s.get("label") or "") for s in rex_sessions) if too_many_rex else []
    )
    emit_rex = rex_sessions if (too_many_rex and cur_rex_ids != prev_rex) else []

    prev_doc = prev_state.get("doctor") if isinstance(prev_state.get("doctor"), dict) else {}
    prev_cwds = set(prev_doc.get("missing_cwds") or [])
    cur_cwds = sorted(f"{c['profile']}:{c['cwd']}" for c in missing_cwds)
    emit_cwds = [c for c in missing_cwds if f"{c['profile']}:{c['cwd']}" not in prev_cwds]

    next_disk_bucket: int | None = None
    emit_disk: dict[str, Any] | None = None
    if kanban_disk is not None:
        next_disk_bucket = int(max(0.0, float(kanban_disk["gib"]) - kanban_max_gb) // 5.0)
        prev_disk = prev_doc.get("kanban_boards_bucket")
        if prev_disk is None or next_disk_bucket > int(prev_disk):
            emit_disk = kanban_disk

    prev_logs = prev_doc.get("logs") if isinstance(prev_doc.get("logs"), dict) else {}
    next_logs: dict[str, int] = {}
    emit_logs: list[dict[str, Any]] = []
    for item in bloated_logs:
        bucket = int(max(0.0, float(item["mib"]) - log_max_mb) // 100.0)
        next_logs[item["file"]] = bucket
        if item["file"] not in prev_logs or bucket > int(prev_logs[item["file"]]):
            emit_logs.append(item)

    prev_sess = prev_doc.get("sessions") if isinstance(prev_doc.get("sessions"), dict) else {}
    next_sess: dict[str, list[int]] = {}
    emit_sess: list[dict[str, Any]] = []
    for item in bloated_sessions:
        key = f"{item['profile']}:{item['session_id']}"
        quad = [
            int(item["avg_tokens_per_turn"]) // max(max_tokens_per_turn, 1),
            int(item["input_tokens"]) // max(max_input_tokens, 1),
            int(item.get("message_rows", 0)) // max(max_bot_chat_messages, 1),
            int(float(item.get("content_mib", 0.0)) // max(max_bot_chat_mib, 0.1)),
        ]
        next_sess[key] = quad
        prev_quad = prev_sess.get(key)
        if (
            not isinstance(prev_quad, list)
            or len(prev_quad) != 4
            or any(quad[i] > int(prev_quad[i]) for i in range(4))
        ):
            emit_sess.append(item)

    prev_deliv = prev_doc.get("deliveries") if isinstance(prev_doc.get("deliveries"), dict) else {}
    next_deliv: dict[str, int] = {}
    emit_deliv: list[dict[str, Any]] = []
    for item in stuck_deliveries:
        next_deliv[item["profile"]] = int(item["count"])
        if item["profile"] not in prev_deliv or int(item["count"]) > int(prev_deliv[item["profile"]]):
            emit_deliv.append(item)

    prev_unknown = (
        prev_doc.get("unknown_admissions") if isinstance(prev_doc.get("unknown_admissions"), dict) else {}
    )
    next_unknown: dict[str, list[str]] = {}
    emit_unknown: list[dict[str, Any]] = []
    for item in unknown_admissions:
        cur_sids = sorted(str(s) for s in item["sessions"])
        next_unknown[item["profile"]] = cur_sids
        prev_sids = prev_unknown.get(item["profile"])
        if not isinstance(prev_sids, list) or any(s not in prev_sids for s in cur_sids):
            emit_unknown.append(item)

    next_state = {
        "stuck_cards": next_stuck,
        "pending": next_pending,
        "budgets": next_budgets,
        "rex_ids": cur_rex_ids,
        "doctor": {
            "missing_cwds": cur_cwds,
            "kanban_boards_bucket": next_disk_bucket,
            "logs": next_logs,
            "sessions": next_sess,
            "deliveries": next_deliv,
            "unknown_admissions": next_unknown,
        },
    }
    emitted = {
        "stuck": emit_stuck,
        "pending": emit_pending,
        "policy": emit_policy,
        "agents": emit_agents,
        "rex": emit_rex,
        "cwds": emit_cwds,
        "disk": emit_disk,
        "logs": emit_logs,
        "sessions": emit_sess,
        "deliveries": emit_deliv,
        "unknown_admissions": emit_unknown,
    }
    return emitted, next_state


def _format_hygiene(
    emitted: dict[str, Any],
    *,
    stale_hours: float,
    pending_threshold: int,
    max_rex_sessions: int,
    policy_max_chars: int,
    agents_max_chars: int,
    max_tokens_per_turn: int,
    max_input_tokens: int,
) -> str:
    if not any(emitted.values()):
        return ""
    lines = ["### Hermes Hygiene Alert", ""]
    if emitted["policy"]:
        lines.append(f"**Policy section budget violations (max {policy_max_chars} chars):**")
        for item in emitted["policy"]:
            if item["issue"] == "exceeds_budget":
                lines.append(
                    f"- `{item['file']}`: {item['chars']}/{item['max_chars']} chars (will truncate live prompts!)"
                )
            else:
                lines.append(f"- `{item['file']}`: {item['issue']}")
        lines.append("")
    if emitted["agents"]:
        lines.append(f"**AGENTS.md budget violations (max {agents_max_chars} chars):**")
        for item in emitted["agents"]:
            lines.append(f"- `{item['file']}`: {item['chars']}/{item['max_chars']} chars")
        lines.append("")
    if emitted["stuck"]:
        lines.append(f"**Stuck Kanban cards (>{int(stale_hours)}h in `blocked`/`review`):**")
        for card in emitted["stuck"]:
            age_label = "age unknown" if card.get("age_unknown") else f"{card['age_hours']}h"
            lines.append(
                f"- `[{card['board']}]` #{card['id']} (`{card['status']}`, "
                f"`{card['assignee']}`, {age_label}): {card['title']}"
            )
        lines.append("")
    if emitted["pending"]:
        lines.append(f"**Pending approval queue buildup (>{pending_threshold} items):**")
        for item in emitted["pending"]:
            lines.append(
                f"- `{item.profile}`: {item.total} pending ({item.memory} memory, {item.skills} skills)"
            )
        lines.append("")
    if emitted["rex"]:
        labels = ", ".join(f"`{s.get('label') or s.get('session_id')}`" for s in emitted["rex"])
        lines.append(
            f"**Lingering Rex worker sessions ({len(emitted['rex'])} > {max_rex_sessions}):** {labels}"
        )
        lines.append("")
    if emitted["cwds"]:
        lines.append("**Missing `terminal.cwd` directories:**")
        for item in emitted["cwds"]:
            lines.append(f"- `{item['profile']}`: `{item['cwd']}` does not exist")
        lines.append("")
    if emitted["disk"] is not None:
        disk_info = emitted["disk"]
        lines.append(
            f"**Kanban boards disk footprint:** `{disk_info['path']}` is "
            f"{disk_info['gib']} GiB (limit {disk_info['max_gb']} GiB)"
        )
        lines.append("")
    if emitted["logs"]:
        lines.append("**Oversized log files:**")
        for item in emitted["logs"]:
            lines.append(f"- `{item['file']}`: {item['mib']} MiB (limit {item['max_mb']} MiB)")
        lines.append("")
    if emitted["sessions"]:
        lines.append(
            f"**High-token or oversized active sessions (>{max_tokens_per_turn:,}/turn, >{max_input_tokens:,} input, or Bot Chat >{DEFAULT_MAX_BOT_CHAT_MESSAGES} msgs):**"
        )
        for item in emitted["sessions"]:
            title = f" ({item['title']})" if item["title"] else ""
            size_hint = ""
            if item.get("title") == "Bot Chat" and (item.get("message_rows") or item.get("content_mib")):
                size_hint = f", {item['message_rows']:,} msgs, {item['content_mib']} MiB stored (send /reset)"
            lines.append(
                f"- `{item['profile']}` `{item['session_id'][:14]}...`{title}: "
                f"{item['avg_tokens_per_turn']:,} avg tokens/turn, "
                f"{item['input_tokens']:,} input, {item['cache_read_tokens']:,} cache-read{size_hint}"
            )
        lines.append("")
    if emitted["deliveries"]:
        lines.append("**Stuck cron deliveries (>15m undelivered in `deliveries.db`):**")
        for item in emitted["deliveries"]:
            age_txt = f", oldest {item['oldest_minutes']}m" if item["oldest_minutes"] is not None else ""
            lines.append(f"- `{item['profile']}`: {item['count']} undelivered row(s){age_txt}")
        lines.append("")
    if emitted.get("unknown_admissions"):
        lines.append("**Unsettled `unknown` session admissions (run `hermes sessions discard --yes <id>`):**")
        for item in emitted["unknown_admissions"]:
            sample = ", ".join(f"`{s[:18]}...`" for s in item["sessions"][:3])
            lines.append(f"- `{item['profile']}`: {item['count']} session(s) ({sample})")
        lines.append("")
    return "\n".join(lines).strip()


def run_hygiene(
    state_root: Path,
    *,
    wiki_dir: Path | None = None,
    user_home: Path | None = None,
    state_path: Path | None = None,
    full: bool = False,
    stale_hours: float = 24.0,
    pending_threshold: int = 5,
    pending_delta_step: int = DEFAULT_PENDING_DELTA_STEP,
    max_rex_sessions: int = 4,
    policy_max_chars: int = POLICY_MAX_SECTION_CHARS,
    agents_max_chars: int = AGENTS_MAX_CHARS,
    kanban_max_gb: float = DEFAULT_KANBAN_MAX_GB,
    log_max_mb: float = DEFAULT_LOG_MAX_MB,
    max_tokens_per_turn: int = DEFAULT_MAX_TOKENS_PER_TURN,
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS,
    max_bot_chat_messages: int = DEFAULT_MAX_BOT_CHAT_MESSAGES,
    max_bot_chat_mib: float = DEFAULT_MAX_BOT_CHAT_MIB,
    now_ts: float | None = None,
    rex_lister: Callable[[], list[dict[str, Any]]] = list_sessions,
) -> str:
    stuck = scan_stuck_kanban_cards(state_root, stale_hours=stale_hours, now_ts=now_ts)
    pending = scan_pending_approvals(state_root, threshold=pending_threshold)
    policy_violations = check_policy_budgets(wiki_dir, max_chars=policy_max_chars)
    agents_violations = check_agents_budgets(state_root, user_home, max_chars=agents_max_chars)
    rex_sessions = [
        s for s in rex_lister() if isinstance(s, dict) and s.get("label") not in IGNORED_REX_LABELS
    ]
    too_many_rex = len(rex_sessions) > max_rex_sessions
    missing_cwds = check_profile_cwds(state_root)
    kanban_disk = check_kanban_boards_disk(state_root, max_gb=kanban_max_gb)
    logs_dir = (user_home / "logs") if user_home is not None else None
    bloated_logs = check_log_sizes(logs_dir, max_mb=log_max_mb)
    bloated_sessions = check_bloated_sessions(
        state_root,
        max_tokens_per_turn=max_tokens_per_turn,
        max_input_tokens=max_input_tokens,
        max_bot_chat_messages=max_bot_chat_messages,
        max_bot_chat_mib=max_bot_chat_mib,
    )
    stuck_deliveries = check_stuck_cron_deliveries(state_root, now_ts=now_ts)
    unknown_admissions = check_unknown_admissions(state_root)

    if state_path is not None and not full:
        loaded, ok = load_json_state(state_path)
        prev_state = loaded if (ok and isinstance(loaded, dict)) else {}
        emitted, next_state = _diff_findings(
            prev_state,
            stuck=stuck,
            pending=pending,
            policy_violations=policy_violations,
            agents_violations=agents_violations,
            rex_sessions=rex_sessions,
            too_many_rex=too_many_rex,
            missing_cwds=missing_cwds,
            kanban_disk=kanban_disk,
            bloated_logs=bloated_logs,
            bloated_sessions=bloated_sessions,
            stuck_deliveries=stuck_deliveries,
            unknown_admissions=unknown_admissions,
            stale_hours=stale_hours,
            pending_delta_step=pending_delta_step,
            kanban_max_gb=kanban_max_gb,
            log_max_mb=log_max_mb,
            max_tokens_per_turn=max_tokens_per_turn,
            max_input_tokens=max_input_tokens,
            max_bot_chat_messages=max_bot_chat_messages,
            max_bot_chat_mib=max_bot_chat_mib,
        )
        save_json_state(state_path, next_state)
    else:
        emitted = {
            "stuck": stuck,
            "pending": pending,
            "policy": policy_violations,
            "agents": agents_violations,
            "rex": rex_sessions if too_many_rex else [],
            "cwds": missing_cwds,
            "disk": kanban_disk,
            "logs": bloated_logs,
            "sessions": bloated_sessions,
            "deliveries": stuck_deliveries,
            "unknown_admissions": unknown_admissions,
        }

    return _format_hygiene(
        emitted,
        stale_hours=stale_hours,
        pending_threshold=pending_threshold,
        max_rex_sessions=max_rex_sessions,
        policy_max_chars=policy_max_chars,
        agents_max_chars=agents_max_chars,
        max_tokens_per_turn=max_tokens_per_turn,
        max_input_tokens=max_input_tokens,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hermes-hygiene-watch",
        description="Check for stuck Kanban cards, pending approval backlogs, policy budgets, Rex sessions, and doctor health.",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Print all active findings without state diffing or updating saved state.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    out = run_hygiene(
        state_root=paths.state_root,
        wiki_dir=paths.wiki_dir,
        user_home=paths.user_home,
        state_path=paths.state_file("hermes-hygiene-watch.json"),
        full=args.full,
        stale_hours=env_float("HERMES_KANBAN_STALE_HOURS", 24.0),
        pending_threshold=env_int("HERMES_PENDING_WARN_COUNT", 5),
        pending_delta_step=env_int("HERMES_PENDING_DELTA_STEP", DEFAULT_PENDING_DELTA_STEP),
        max_rex_sessions=env_int("HERMES_MAX_REX_SESSIONS", 4),
        agents_max_chars=env_int("HERMES_AGENTS_MAX_CHARS", AGENTS_MAX_CHARS),
        kanban_max_gb=env_float("HERMES_KANBAN_MAX_GB", DEFAULT_KANBAN_MAX_GB),
        log_max_mb=env_float("HERMES_LOG_MAX_MB", DEFAULT_LOG_MAX_MB),
        max_tokens_per_turn=env_int("HERMES_SESSION_MAX_TOKENS_PER_TURN", DEFAULT_MAX_TOKENS_PER_TURN),
        max_input_tokens=env_int("HERMES_SESSION_MAX_INPUT_TOKENS", DEFAULT_MAX_INPUT_TOKENS),
        max_bot_chat_messages=env_int("HERMES_BOT_CHAT_MAX_MESSAGES", DEFAULT_MAX_BOT_CHAT_MESSAGES),
        max_bot_chat_mib=env_float("HERMES_BOT_CHAT_MAX_MIB", DEFAULT_MAX_BOT_CHAT_MIB),
    )
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
