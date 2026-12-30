"""Zero-token self-healing monitor for transient Kanban crashes, stranded drains, and idle simulators."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import platform
import re
import sqlite3
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths
from hermes_automation.hermes_store import find_kanban_dbs, open_sqlite_ro
from hermes_automation.jobs.gitea_ci_watch import default_kanban_runner
from hermes_automation.state import load_json_state, save_json_state
from hermes_automation.timeutil import parse_timestamp

TRANSIENT_CRASH_PATTERNS: tuple[str, ...] = (
    "kanban owner silent",
    "kanban owner refused",
    "owner admission settled interrupted",
    "managed worker lost: managed_worker_failed",
    "managed worker lost: eoferror",
    "gateway starting: deadline",
)

TERMINAL_PROVIDER_PATTERNS: tuple[str, ...] = (
    "terminal provider error",
    "exit 78",
    "refresh token has been invalidated",
    "session has expired",
    "rejected your sign-in",
)

MIN_CRASH_AGE_SECONDS = 180.0
RECOVERY_WINDOW_SECONDS = 6 * 3600.0
MAX_RECOVERIES_PER_WINDOW = 2
SIMULATOR_IDLE_SECONDS = 600.0
DEFAULT_RESTORE_MAX_SPAWN = 6

_MAX_SPAWN_RE = re.compile(r"(?m)^([ \t]*max_spawn:[ \t]*)(\d+)([ \t]*)$")


def is_terminal_provider_error(text: str, payload: dict[str, Any] | None = None) -> bool:
    """Return True when a worker exited due to expired/rejected provider auth or model config."""
    if isinstance(payload, dict) and payload.get("terminal_provider") is True:
        return True
    low = text.lower()
    return any(pat in low for pat in TERMINAL_PROVIDER_PATTERNS)


def is_transient_crash_error(text: str, payload: dict[str, Any] | None = None) -> bool:
    """Return True when *text* matches a known transient gateway or IPC worker loss."""
    if is_terminal_provider_error(text, payload):
        return False
    low = text.lower()
    return any(pat in low for pat in TRANSIENT_CRASH_PATTERNS)


def _is_drain_lock_held(lock_path: Path) -> bool:
    if not lock_path.exists():
        return False
    try:
        fd = os.open(lock_path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
    finally:
        os.close(fd)


def _atomic_write_text(path: Path, content: str) -> None:
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def reconcile_crashed_cards(
    state_root: Path,
    recovery_state: dict[str, Any],
    *,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    min_crash_age_seconds: float = MIN_CRASH_AGE_SECONDS,
    recovery_window_seconds: float = RECOVERY_WINDOW_SECONDS,
    max_recoveries_per_window: int = MAX_RECOVERIES_PER_WINDOW,
    now_ts: float | None = None,
) -> list[str]:
    """Auto-unblock Kanban cards auto-blocked solely by transient gateway/IPC crashes."""
    now = time.time() if now_ts is None else now_ts
    runner = kanban_runner or (lambda b, a: default_kanban_runner(b, a, state_root=state_root))
    recoveries = recovery_state.setdefault("recoveries", {})
    escalated = recovery_state.setdefault("escalated", {})
    if not isinstance(recoveries, dict):
        recoveries = {}
        recovery_state["recoveries"] = recoveries
    if not isinstance(escalated, dict):
        escalated = {}
        recovery_state["escalated"] = escalated

    actions: list[str] = []
    for board, db_path in find_kanban_dbs(state_root):
        try:
            with open_sqlite_ro(db_path) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "tasks" not in tables or "task_events" not in tables:
                    continue
                tcols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
                if "status" not in tcols or "id" not in tcols:
                    continue
                ecols = {row[1] for row in conn.execute("PRAGMA table_info(task_events)")}
                kind_col = "kind" if "kind" in ecols else ("event_type" if "event_type" in ecols else "")
                payload_col = "payload" if "payload" in ecols else ("data" if "data" in ecols else "")
                if not kind_col or not payload_col:
                    continue
                assignee_expr = "assignee" if "assignee" in tcols else "''"
                err_expr = "last_failure_error" if "last_failure_error" in tcols else "''"
                ts_expr = "created_at" if "created_at" in ecols else "NULL"

                rows = conn.execute(
                    f"SELECT id, title, {assignee_expr}, {err_expr} "
                    "FROM tasks WHERE status = 'blocked' ORDER BY id ASC"
                ).fetchall()

                candidates: list[tuple[str, str, str, str, str, float | None, bool]] = []
                for tid, title, assignee, last_err in rows:
                    ev = conn.execute(
                        f"SELECT {kind_col}, {payload_col}, {ts_expr} FROM task_events "
                        f"WHERE task_id = ? AND lower({kind_col}) IN ('blocked', 'gave_up', 'block_loop_detected') "
                        "ORDER BY rowid DESC LIMIT 1",
                        (tid,),
                    ).fetchone()
                    if not ev or str(ev[0] or "").strip().lower() != "gave_up":
                        continue
                    try:
                        payload = json.loads(ev[1] or "{}") if isinstance(ev[1], str) else {}
                    except json.JSONDecodeError:
                        payload = {}
                    if not isinstance(payload, dict):
                        payload = {}
                    combined_err = f"{last_err or ''} {payload.get('error') or ''}".strip()
                    is_provider = is_terminal_provider_error(combined_err, payload)
                    if not is_provider and not is_transient_crash_error(combined_err, payload):
                        continue
                    retry_status = str(payload.get("retry_status") or "").strip().lower()
                    ev_ts = parse_timestamp(ev[2])
                    candidates.append(
                        (
                            str(tid),
                            str(title or ""),
                            str(assignee or "unassigned"),
                            retry_status,
                            combined_err,
                            ev_ts,
                            is_provider,
                        )
                    )
        except sqlite3.Error:
            continue

        for tid, _title, assignee, retry_status, _err_text, ev_ts, is_provider in candidates:
            card_key = f"{board}:{tid}"
            if is_provider:
                esc_key = f"provider-auth:{card_key}:{int(ev_ts or 0)}"
                if esc_key not in escalated:
                    escalated[esc_key] = int(now)
                    actions.append(
                        f"- Escalate `[{board}]` #{tid} (`{assignee}`): terminal provider/auth error (exit 78); "
                        "re-authenticate provider before unblocking"
                    )
                continue
            if ev_ts is not None and (now - ev_ts) < min_crash_age_seconds:
                continue
            if retry_status == "review" and assignee != "critic":
                esc_key = f"review-mismatch:{card_key}:{int(ev_ts or 0)}"
                if esc_key not in escalated:
                    escalated[esc_key] = int(now)
                    actions.append(
                        f"- Escalate `[{board}]` #{tid}: crashed with `retry_status=review` assigned to "
                        f"`{assignee}` (not `critic`); reassign before unblocking"
                    )
                continue

            raw_hist = recoveries.get(card_key)
            recent = [
                float(ts)
                for ts in (raw_hist if isinstance(raw_hist, list) else [])
                if isinstance(ts, (int, float)) and (now - float(ts)) <= recovery_window_seconds
            ]
            if len(recent) >= max_recoveries_per_window:
                esc_key = f"cap:{card_key}:{int(ev_ts or 0)}"
                if esc_key not in escalated:
                    escalated[esc_key] = int(now)
                    actions.append(
                        f"- Escalate `[{board}]` #{tid} (`{assignee}`): hit auto-recovery cap "
                        f"({max_recoveries_per_window} in {int(recovery_window_seconds // 3600)}h) after transient crashes"
                    )
                recoveries[card_key] = recent
                continue

            ok, err = runner(
                board,
                [
                    "unblock",
                    tid,
                    "--reason",
                    "Auto-recovered by fleet-recovery-watch after transient gateway/IPC worker loss.",
                ],
            )
            if ok:
                recent.append(now)
                recoveries[card_key] = recent
                actions.append(
                    f"- Auto-recovered `[{board}]` #{tid} (`{assignee}`): transient gateway/IPC crash "
                    f"({len(recent)}/{max_recoveries_per_window} in 6h)"
                )
            else:
                actions.append(f"- Failed auto-recovering `[{board}]` #{tid}: {err}")

    return actions


def reconcile_stranded_max_spawn(
    state_root: Path,
    *,
    rex_state_dir: Path | None = None,
    drain_lock_checker: Callable[[Path], bool] = _is_drain_lock_held,
    default_max_spawn: int = DEFAULT_RESTORE_MAX_SPAWN,
) -> list[str]:
    """Restore kanban.max_spawn if stranded at 0 with no pending reload or active drain."""
    cfg = state_root / "config.yaml"
    if not cfg.is_file():
        return []
    try:
        txt = cfg.read_text(encoding="utf-8")
    except OSError:
        return []
    match = _MAX_SPAWN_RE.search(txt)
    if not match or int(match.group(2)) != 0:
        return []

    if (state_root / ".gateway-reload-pending").is_file():
        return []
    if rex_state_dir is not None and (rex_state_dir / ".reload-pending").is_file():
        return []
    if drain_lock_checker(state_root / ".drain-reload.lock"):
        return []

    stamp = state_root / ".pre-drain-max-spawn"
    restore_val = default_max_spawn
    if stamp.is_file():
        raw_prev = stamp.read_text(encoding="utf-8", errors="replace").strip()
        if raw_prev.isdigit() and int(raw_prev) > 0:
            restore_val = int(raw_prev)

    new_txt = txt[: match.start()] + f"{match.group(1)}{restore_val}{match.group(3)}" + txt[match.end() :]
    _atomic_write_text(cfg, new_txt)
    stamp.unlink(missing_ok=True)
    return [f"- Restored stranded `kanban.max_spawn` (`0 -> {restore_val}`) with no active drain pending"]


def list_booted_simulators() -> list[tuple[str, str]]:
    """Return ``[(udid, name), ...]`` for booted Apple Simulators on macOS."""
    if platform.system() != "Darwin":
        return []
    try:
        proc = subprocess.run(
            ["xcrun", "simctl", "list", "devices", "booted", "-j"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return []
    booted: list[tuple[str, str]] = []
    for devs in (data.get("devices") or {}).values():
        if not isinstance(devs, list):
            continue
        for dev in devs:
            if not isinstance(dev, dict):
                continue
            if str(dev.get("state") or "").lower() != "booted":
                continue
            udid = str(dev.get("udid") or "").strip()
            name = str(dev.get("name") or udid).strip()
            if udid:
                booted.append((udid, name))
    return booted


def list_active_sim_cmdlines() -> list[str]:
    """Return active xcodebuild/simctl command lines on the host."""
    try:
        proc = subprocess.run(
            ["ps", "-axo", "args"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    return [
        line.strip()
        for line in (proc.stdout or "").splitlines()
        if any(tok in line for tok in ("xcodebuild", "simctl", "xctest", "apple_test_ci"))
    ]


def shutdown_simulator(udid: str) -> tuple[bool, str]:
    """Shut down a single booted Apple Simulator by UDID."""
    try:
        proc = subprocess.run(
            ["xcrun", "simctl", "shutdown", udid],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    detail = (proc.stderr or proc.stdout).strip()[:200]
    return proc.returncode == 0, detail


def reconcile_orphaned_simulators(
    recovery_state: dict[str, Any],
    *,
    sim_lister: Callable[[], list[tuple[str, str]]] = list_booted_simulators,
    ps_lister: Callable[[], list[str]] = list_active_sim_cmdlines,
    sim_shutdown: Callable[[str], tuple[bool, str]] = shutdown_simulator,
    idle_seconds: float = SIMULATOR_IDLE_SECONDS,
    now_ts: float | None = None,
) -> list[str]:
    """Shut down booted simulators with no referencing xcodebuild/simctl process past *idle_seconds*."""
    now = time.time() if now_ts is None else now_ts
    idle_map = recovery_state.setdefault("idle_simulators", {})
    if not isinstance(idle_map, dict):
        idle_map = {}
        recovery_state["idle_simulators"] = idle_map

    booted = sim_lister()
    booted_udids = {udid for udid, _name in booted}
    for stale_udid in [u for u in idle_map if u not in booted_udids]:
        idle_map.pop(stale_udid, None)
    if not booted:
        return []

    active_cmds = ps_lister()
    any_booted_ref = any("booted" in cmd.lower() for cmd in active_cmds)
    actions: list[str] = []
    for udid, name in booted:
        in_use = any_booted_ref or any((udid in cmd) or (name and name in cmd) for cmd in active_cmds)
        if in_use:
            idle_map.pop(udid, None)
            continue
        first_idle = idle_map.get(udid)
        if not isinstance(first_idle, (int, float)):
            idle_map[udid] = int(now)
            continue
        elapsed = now - float(first_idle)
        if elapsed < idle_seconds:
            continue
        ok, err = sim_shutdown(udid)
        if ok:
            idle_map.pop(udid, None)
            mins = max(1, int(elapsed // 60))
            actions.append(f"- Shut down orphaned idle simulator `{name}` (`{udid[:8]}`, idle {mins}m)")
        else:
            actions.append(f"- Failed shutting down idle simulator `{name}` (`{udid[:8]}`): {err}")
    return actions


def run_recovery_watch(
    state_root: Path,
    state_path: Path,
    *,
    rex_state_dir: Path | None = None,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    drain_lock_checker: Callable[[Path], bool] = _is_drain_lock_held,
    sim_lister: Callable[[], list[tuple[str, str]]] = list_booted_simulators,
    ps_lister: Callable[[], list[str]] = list_active_sim_cmdlines,
    sim_shutdown: Callable[[str], tuple[bool, str]] = shutdown_simulator,
    min_crash_age_seconds: float = MIN_CRASH_AGE_SECONDS,
    recovery_window_seconds: float = RECOVERY_WINDOW_SECONDS,
    max_recoveries_per_window: int = MAX_RECOVERIES_PER_WINDOW,
    simulator_idle_seconds: float = SIMULATOR_IDLE_SECONDS,
    now_ts: float | None = None,
) -> str:
    """Run all self-healing fleet checks and return a Markdown report (empty when quiet)."""
    loaded, ok = load_json_state(state_path)
    state: dict[str, Any] = dict(loaded) if ok and isinstance(loaded, dict) else {}

    actions: list[str] = []
    actions.extend(
        reconcile_stranded_max_spawn(
            state_root,
            rex_state_dir=rex_state_dir,
            drain_lock_checker=drain_lock_checker,
        )
    )
    actions.extend(
        reconcile_crashed_cards(
            state_root,
            state,
            kanban_runner=kanban_runner,
            min_crash_age_seconds=min_crash_age_seconds,
            recovery_window_seconds=recovery_window_seconds,
            max_recoveries_per_window=max_recoveries_per_window,
            now_ts=now_ts,
        )
    )
    actions.extend(
        reconcile_orphaned_simulators(
            state,
            sim_lister=sim_lister,
            ps_lister=ps_lister,
            sim_shutdown=sim_shutdown,
            idle_seconds=simulator_idle_seconds,
            now_ts=now_ts,
        )
    )

    save_json_state(state_path, state)
    if not actions:
        return ""
    return "### Fleet Recovery Monitor Actions\n" + "\n".join(actions)


def _build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="fleet-recovery-watch",
        description="Auto-recover transient Kanban crashes, stranded max_spawn drains, and orphaned simulators.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    rex_state_dir = paths.state_root.parent / ".local" / "state" / "rex"
    out = run_recovery_watch(
        state_root=paths.state_root,
        state_path=paths.state_file("fleet-recovery-watch.json"),
        rex_state_dir=rex_state_dir,
    )
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
