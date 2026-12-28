"""Unit tests for hermes_drain_reload."""

from __future__ import annotations

import fcntl
import json
import os
import pathlib
import sqlite3
import subprocess
import tempfile
import unittest

import hermes_drain_reload as hdr


def _init_kanban_db(path: pathlib.Path, rows: list[tuple[str, str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, status TEXT, title TEXT)")
    conn.execute("DELETE FROM tasks")
    conn.executemany("INSERT INTO tasks (id, status, title) VALUES (?, ?, ?)", rows)
    conn.commit()
    conn.close()


class DrainReloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.home = self.root / ".hermes"
        self.home.mkdir()
        self.rex_state = self.root / "rex-state"
        self.rex_state.mkdir()
        self.rex_plist = self.root / "org.nixos.hermes-rex.plist"
        self.rex_plist.write_text("<plist/>", encoding="utf-8")
        (self.home / "config.yaml").write_text(
            "kanban:\n  max_spawn: 4\n  max_in_progress: 8\n",
            encoding="utf-8",
        )
        os.chmod(self.home / "config.yaml", 0o600)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_running_kanban_count_across_boards(self) -> None:
        _init_kanban_db(self.home / "kanban.db", [("t_1", "running", "root task"), ("t_2", "done", "done")])
        _init_kanban_db(
            self.home / "kanban" / "boards" / "ferro" / "kanban.db",
            [("t_a", "running", "ferro 1"), ("t_b", "blocked", "ferro 2")],
        )
        tasks = hdr.list_running_kanban_tasks(self.home)
        self.assertEqual([(b, tid) for b, tid, _ in tasks], [("default", "t_1"), ("ferro", "t_a")])

    def test_drain_and_resume_idempotent_preserves_mode(self) -> None:
        ok, _ = hdr.drain_kanban(self.home)
        self.assertTrue(ok)
        self.assertEqual(hdr.read_max_spawn(self.home), "0")
        self.assertEqual((self.home / ".pre-drain-max-spawn").read_text().strip(), "4")

        # Second drain must not overwrite the saved value with 0.
        ok2, _ = hdr.drain_kanban(self.home)
        self.assertTrue(ok2)
        self.assertEqual((self.home / ".pre-drain-max-spawn").read_text().strip(), "4")

        resumed, _ = hdr.resume_kanban(self.home)
        self.assertTrue(resumed)
        self.assertEqual(hdr.read_max_spawn(self.home), "4")
        self.assertFalse((self.home / ".pre-drain-max-spawn").exists())
        self.assertEqual((self.home / "config.yaml").stat().st_mode & 0o777, 0o600)

    def test_drain_waits_for_kanban_then_reloads_gateway_and_restores_max_spawn(self) -> None:
        db = self.home / "kanban" / "boards" / "ferro" / "kanban.db"
        _init_kanban_db(db, [("t_1", "running", "active build")])
        (self.home / ".gateway-active-hash").write_text("old-hash\n")
        (self.home / ".gateway-desired-hash").write_text("new-hash\n")
        (self.home / ".gateway-reload-pending").write_text("")

        calls: list[list[str]] = []
        now = [100.0]
        polls = [0]

        def fake_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        def fake_sleep(dt: float) -> None:
            now[0] += dt
            polls[0] += 1
            if polls[0] == 2:
                _init_kanban_db(db, [("t_1", "review", "done")])

        ops = hdr.Ops(run=fake_run, sleep=fake_sleep, monotonic=lambda: now[0], boot_time=lambda: 10.0)
        rc = hdr.drain_and_reload(
            hermes_home=self.home,
            gateway_label="ai.hermes.gateway",
            rex_state_dir=self.rex_state,
            rex_plist=self.rex_plist,
            rex_bin="/bin/rex",
            rex_label="org.nixos.hermes-rex",
            user="hermes",
            uid=502,
            gid=502,
            poll_seconds=5.0,
            timeout_seconds=60.0,
            ops=ops,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(polls[0], 2)
        self.assertIn(["/bin/launchctl", "kickstart", "-k", "system/ai.hermes.gateway"], calls)
        self.assertEqual(hdr.read_text(self.home / ".gateway-active-hash"), "new-hash")
        self.assertFalse((self.home / ".gateway-reload-pending").exists())
        self.assertEqual(hdr.read_max_spawn(self.home), "4")

    def test_drain_reloads_gateway_and_pending_rex_in_order(self) -> None:
        (self.home / ".gateway-active-hash").write_text("old-gw\n")
        (self.home / ".gateway-desired-hash").write_text("new-gw\n")
        (self.home / ".gateway-reload-pending").write_text("")
        (self.rex_state / ".active-rex-bin").write_text("/nix/store/old/bin/rex\n")
        (self.rex_state / ".desired-rex-bin").write_text("/nix/store/new/bin/rex\n")
        (self.rex_state / ".reload-pending").write_text("")

        calls: list[list[str]] = []
        rex_ls_calls = [0]
        rex_loaded = [True]
        now = [100.0]

        def fake_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            if "ls" in argv and "--json" in argv:
                rex_ls_calls[0] += 1
                sessions = (
                    [{"label": "hermes-cli"}, {"label": "worker-1"}]
                    if rex_ls_calls[0] == 1
                    else [{"label": "hermes-cli"}]
                )
                return subprocess.CompletedProcess(argv, 0, json.dumps({"sessions": sessions}), "")
            if argv[:2] == ["/bin/launchctl", "bootout"]:
                rex_loaded[0] = False
                return subprocess.CompletedProcess(argv, 0, "", "")
            if argv == ["/bin/launchctl", "print", "gui/502/org.nixos.hermes-rex"]:
                return subprocess.CompletedProcess(argv, 0 if rex_loaded[0] else 113, "", "")
            return subprocess.CompletedProcess(argv, 0, "", "")

        ops = hdr.Ops(
            run=fake_run,
            sleep=lambda dt: now.__setitem__(0, now[0] + dt),
            monotonic=lambda: now[0],
            boot_time=lambda: 10.0,
        )
        rc = hdr.drain_and_reload(
            hermes_home=self.home,
            gateway_label="ai.hermes.gateway",
            rex_state_dir=self.rex_state,
            rex_plist=self.rex_plist,
            rex_bin="/bin/rex",
            rex_label="org.nixos.hermes-rex",
            user="hermes",
            uid=502,
            gid=502,
            poll_seconds=5.0,
            timeout_seconds=60.0,
            ops=ops,
        )
        self.assertEqual(rc, 0)
        self.assertIn(["/bin/launchctl", "kickstart", "-k", "system/ai.hermes.gateway"], calls)
        self.assertIn(["/bin/launchctl", "bootstrap", "gui/502", str(self.rex_plist)], calls)
        self.assertFalse((self.home / ".gateway-reload-pending").exists())
        self.assertFalse((self.rex_state / ".reload-pending").exists())
        self.assertEqual(hdr.read_text(self.rex_state / ".active-rex-bin"), "/nix/store/new/bin/rex")
        self.assertEqual(hdr.read_max_spawn(self.home), "4")

    def test_timeout_always_restores_max_spawn_and_keeps_pending_marker(self) -> None:
        db = self.home / "kanban.db"
        _init_kanban_db(db, [("t_1", "running", "long build")])
        (self.home / ".gateway-active-hash").write_text("old\n")
        (self.home / ".gateway-desired-hash").write_text("new\n")
        (self.home / ".gateway-reload-pending").write_text("")

        calls: list[list[str]] = []
        now = [0.0]

        ops = hdr.Ops(
            run=lambda argv: (calls.append(argv), subprocess.CompletedProcess(argv, 0, "", ""))[1],
            sleep=lambda dt: now.__setitem__(0, now[0] + dt),
            monotonic=lambda: now[0],
            boot_time=lambda: 10.0,
        )
        rc = hdr.drain_and_reload(
            hermes_home=self.home,
            gateway_label="ai.hermes.gateway",
            rex_state_dir=None,
            rex_plist=None,
            rex_bin=None,
            rex_label="org.nixos.hermes-rex",
            user=None,
            uid=None,
            gid=None,
            poll_seconds=5.0,
            timeout_seconds=10.0,
            ops=ops,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertTrue((self.home / ".gateway-reload-pending").exists())
        self.assertEqual(hdr.read_max_spawn(self.home), "4")

        # Subsequent periodic tick once the running task finishes must complete the reload.
        _init_kanban_db(db, [("t_1", "done", "long build")])
        rc2 = hdr.drain_and_reload(
            hermes_home=self.home,
            gateway_label="ai.hermes.gateway",
            rex_state_dir=None,
            rex_plist=None,
            rex_bin=None,
            rex_label="org.nixos.hermes-rex",
            user=None,
            uid=None,
            gid=None,
            poll_seconds=5.0,
            timeout_seconds=10.0,
            ops=ops,
        )
        self.assertEqual(rc2, 0)
        self.assertIn(["/bin/launchctl", "kickstart", "-k", "system/ai.hermes.gateway"], calls)
        self.assertFalse((self.home / ".gateway-reload-pending").exists())
        self.assertEqual(hdr.read_max_spawn(self.home), "4")

    def test_idle_tick_runs_no_subprocesses(self) -> None:
        calls: list[list[str]] = []
        boot_calls = [0]

        def fail_boot() -> float | None:
            boot_calls[0] += 1
            return 10.0

        ops = hdr.Ops(
            run=lambda argv: (calls.append(argv), subprocess.CompletedProcess(argv, 0, "", ""))[1],
            boot_time=fail_boot,
        )
        rc = hdr.drain_and_reload(
            hermes_home=self.home,
            gateway_label="ai.hermes.gateway",
            rex_state_dir=self.rex_state,
            rex_plist=self.rex_plist,
            rex_bin="/bin/rex",
            rex_label="org.nixos.hermes-rex",
            user="hermes",
            uid=502,
            gid=502,
            poll_seconds=1.0,
            timeout_seconds=10.0,
            ops=ops,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertEqual(boot_calls[0], 0)

    def test_boot_recovery_clears_preboot_markers_and_restores_max_spawn(self) -> None:
        hdr.drain_kanban(self.home)
        self.assertEqual(hdr.read_max_spawn(self.home), "0")
        gw_pend = self.home / ".gateway-reload-pending"
        gw_pend.write_text("")
        os.utime(gw_pend, (1000.0, 1000.0))

        calls: list[list[str]] = []
        ops = hdr.Ops(
            run=lambda argv: (calls.append(argv), subprocess.CompletedProcess(argv, 0, "", ""))[1],
            boot_time=lambda: 2000.0,
        )
        rc = hdr.drain_and_reload(
            hermes_home=self.home,
            gateway_label="ai.hermes.gateway",
            rex_state_dir=None,
            rex_plist=None,
            rex_bin=None,
            rex_label="org.nixos.hermes-rex",
            user=None,
            uid=None,
            gid=None,
            poll_seconds=1.0,
            timeout_seconds=10.0,
            ops=ops,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertFalse(gw_pend.exists())
        self.assertEqual(hdr.read_max_spawn(self.home), "4")

    def test_rollback_cancels_pending_reload(self) -> None:
        (self.home / ".gateway-active-hash").write_text("same-hash\n")
        (self.home / ".gateway-desired-hash").write_text("same-hash\n")
        (self.home / ".gateway-reload-pending").write_text("")

        calls: list[list[str]] = []
        ops = hdr.Ops(
            run=lambda argv: (calls.append(argv), subprocess.CompletedProcess(argv, 0, "", ""))[1],
            boot_time=lambda: 10.0,
        )
        rc = hdr.drain_and_reload(
            hermes_home=self.home,
            gateway_label="ai.hermes.gateway",
            rex_state_dir=None,
            rex_plist=None,
            rex_bin=None,
            rex_label="org.nixos.hermes-rex",
            user=None,
            uid=None,
            gid=None,
            poll_seconds=1.0,
            timeout_seconds=10.0,
            ops=ops,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertFalse((self.home / ".gateway-reload-pending").exists())

    def test_lock_contention_exits_cleanly(self) -> None:
        lock_path = self.home / ".drain-reload.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            (self.home / ".gateway-reload-pending").write_text("")
            calls: list[list[str]] = []
            ops = hdr.Ops(
                run=lambda argv: (calls.append(argv), subprocess.CompletedProcess(argv, 0, "", ""))[1],
                boot_time=lambda: 10.0,
            )
            rc = hdr.drain_and_reload(
                hermes_home=self.home,
                gateway_label="ai.hermes.gateway",
                rex_state_dir=None,
                rex_plist=None,
                rex_bin=None,
                rex_label="org.nixos.hermes-rex",
                user=None,
                uid=None,
                gid=None,
                poll_seconds=1.0,
                timeout_seconds=10.0,
                ops=ops,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(calls, [])
            self.assertTrue((self.home / ".gateway-reload-pending").exists())
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


if __name__ == "__main__":
    unittest.main()
