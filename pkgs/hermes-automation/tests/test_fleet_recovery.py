"""Unit tests for the zero-token fleet-recovery-watch self-healing monitor."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hermes_automation.jobs import fleet_recovery_watch as frw


def _make_board(state_root: Path, board: str) -> sqlite3.Connection:
    db_path = state_root / "kanban" / "boards" / board / "kanban.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT,
            status TEXT,
            assignee TEXT,
            last_failure_error TEXT
        );
        CREATE TABLE task_events (
            task_id TEXT,
            kind TEXT,
            payload TEXT,
            created_at INTEGER
        );
        """
    )
    conn.commit()
    return conn


def test_auto_recovers_transient_crashes_with_cap_and_spares_human_blocks(tmp_path: Path) -> None:
    state_root = tmp_path / "hermes"
    state_path = tmp_path / "state" / "fleet-recovery-watch.json"
    conn = _make_board(state_root, "ferro")
    try:
        # 1. Transient gateway IPC crash (old enough) -> MUST auto-recover.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, 'blocked', 'ferro', ?)",
            ("t_ipc", "Fix web calendar", "pid 1 exited [managed worker lost: managed_worker_failed]"),
        )
        conn.execute(
            "INSERT INTO task_events VALUES (?, 'gave_up', ?, ?)",
            ("t_ipc", json.dumps({"retry_status": "ready", "error": "Kanban owner silent for 245s"}), 1000),
        )

        # 2. Too-fresh crash (< 180s) -> skip until cooldown elapses.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, 'blocked', 'ferro', ?)",
            ("t_fresh", "Recent crash", "owner admission settled interrupted"),
        )
        conn.execute(
            "INSERT INTO task_events VALUES (?, 'gave_up', ?, ?)",
            ("t_fresh", json.dumps({"retry_status": "ready"}), 1950),
        )

        # 3. Genuine human needs_input block -> NEVER auto-recover.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, 'blocked', 'ferro', NULL)",
            ("t_human", "Need Apple Team ID"),
        )
        conn.execute(
            "INSERT INTO task_events VALUES (?, 'blocked', ?, ?)",
            ("t_human", json.dumps({"kind": "needs_input", "reason": "Need Apple Team ID"}), 1000),
        )

        # 4. Review skill mismatch (retry_status=review on non-critic) -> escalate, do NOT unblock.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, 'blocked', 'golfcoach', ?)",
            ("t_mismatch", "PR #5", "managed worker lost: managed_worker_failed"),
        )
        conn.execute(
            "INSERT INTO task_events VALUES (?, 'gave_up', ?, ?)",
            ("t_mismatch", json.dumps({"retry_status": "review"}), 1000),
        )

        # 5. Terminal provider auth error (exit 78) with transient string in trailing output -> escalate, NEVER unblock.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, 'blocked', 'critic', ?)",
            (
                "t_auth",
                "PR #78",
                "pid 1 exited on a terminal provider error (exit 78): Kanban owner silent; rejected your sign-in",
            ),
        )
        conn.execute(
            "INSERT INTO task_events VALUES (?, 'gave_up', ?, ?)",
            ("t_auth", json.dumps({"retry_status": "review", "terminal_provider": True}), 1990),
        )
        conn.commit()
    finally:
        conn.close()

    calls: list[tuple[str, list[str]]] = []

    def fake_runner(board: str, args: list[str] | tuple[str, ...]) -> tuple[bool, str]:
        calls.append((board, list(args)))
        return True, "ok"

    out1 = frw.run_recovery_watch(
        state_root,
        state_path,
        kanban_runner=fake_runner,
        sim_lister=lambda: [],
        now_ts=2000.0,
    )
    assert "Auto-recovered `[ferro]` #t_ipc (`ferro`)" in out1
    assert "Escalate `[ferro]` #t_mismatch" in out1
    assert "Escalate `[ferro]` #t_auth (`critic`): terminal provider/auth error (exit 78)" in out1
    assert "t_human" not in out1
    assert "t_fresh" not in out1
    assert calls == [
        (
            "ferro",
            [
                "unblock",
                "t_ipc",
                "--reason",
                "Auto-recovered by fleet-recovery-watch after transient gateway/IPC worker loss.",
            ],
        )
    ]

    # Second recovery succeeds (2/2) and does not re-spam the terminal provider escalation.
    calls.clear()
    out2 = frw.run_recovery_watch(
        state_root,
        state_path,
        kanban_runner=fake_runner,
        sim_lister=lambda: [],
        now_ts=2300.0,
    )
    assert "(2/2 in 6h)" in out2
    assert "t_auth" not in out2
    assert any(a[1] == "t_ipc" for _b, a in calls)
    assert any(a[1] == "t_fresh" for _b, a in calls)

    calls.clear()
    out3 = frw.run_recovery_watch(
        state_root,
        state_path,
        kanban_runner=fake_runner,
        sim_lister=lambda: [],
        now_ts=2600.0,
    )
    assert "hit auto-recovery cap (2 in 6h)" in out3
    assert not any(a[1] == "t_ipc" for _b, a in calls)


def test_reconcile_stranded_max_spawn_respects_active_drains(tmp_path: Path) -> None:
    state_root = tmp_path / "hermes"
    state_root.mkdir(parents=True)
    cfg = state_root / "config.yaml"
    cfg.write_text("kanban:\n  max_spawn: 0\n  max_in_progress: 12\n", encoding="utf-8")
    stamp = state_root / ".pre-drain-max-spawn"
    stamp.write_text("6\n", encoding="utf-8")
    pending = state_root / ".gateway-reload-pending"
    pending.write_text("", encoding="utf-8")

    # Active pending reload -> leave max_spawn at 0.
    assert frw.reconcile_stranded_max_spawn(state_root, drain_lock_checker=lambda _p: False) == []
    assert "max_spawn: 0" in cfg.read_text(encoding="utf-8")

    # Pending cleared, but drain lock held -> still leave at 0.
    pending.unlink()
    assert frw.reconcile_stranded_max_spawn(state_root, drain_lock_checker=lambda _p: True) == []
    assert "max_spawn: 0" in cfg.read_text(encoding="utf-8")

    # Neither pending nor locked -> restore max_spawn to 6 and clear stamp.
    actions = frw.reconcile_stranded_max_spawn(state_root, drain_lock_checker=lambda _p: False)
    assert actions == ["- Restored stranded `kanban.max_spawn` (`0 -> 6`) with no active drain pending"]
    assert "max_spawn: 6" in cfg.read_text(encoding="utf-8")
    assert not stamp.exists()


def test_reconcile_orphaned_simulators_respects_idle_grace_and_active_xcodebuild(tmp_path: Path) -> None:
    state_root = tmp_path / "hermes"
    state_root.mkdir(parents=True)
    state_path = tmp_path / "state" / "fleet-recovery-watch.json"
    booted = [("UUID-ACTIVE-1111", "ferro-active"), ("UUID-IDLE-2222", "gsc-orphan")]
    active_ps = ["xcodebuild test-without-building -destination id=UUID-ACTIVE-1111"]
    shut_down: list[str] = []

    # Poll 1: records UUID-IDLE-2222 as idle without shutting it down yet.
    out1 = frw.run_recovery_watch(
        state_root,
        state_path,
        sim_lister=lambda: booted,
        ps_lister=lambda: active_ps,
        sim_shutdown=lambda u: shut_down.append(u) or (True, ""),
        simulator_idle_seconds=600.0,
        now_ts=1000.0,
    )
    assert out1 == ""
    assert shut_down == []

    # Poll 2 after >= 600s: shuts down ONLY UUID-IDLE-2222, never UUID-ACTIVE-1111.
    out2 = frw.run_recovery_watch(
        state_root,
        state_path,
        sim_lister=lambda: booted,
        ps_lister=lambda: active_ps,
        sim_shutdown=lambda u: shut_down.append(u) or (True, ""),
        simulator_idle_seconds=600.0,
        now_ts=1650.0,
    )
    assert shut_down == ["UUID-IDLE-2222"]
    assert "Shut down orphaned idle simulator `gsc-orphan`" in out2
    assert "ferro-active" not in out2
