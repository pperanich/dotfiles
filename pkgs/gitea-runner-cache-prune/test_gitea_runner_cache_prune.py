"""Unit tests for fail-closed Darwin gitea-runner cache and simulator pruning."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import gitea_runner_cache_prune as pruner


def _ps_lines(rows: list[tuple[int, int, str, str]]) -> str:
    return "\n".join(f"{pid} {ppid} {user} {args}" for pid, ppid, user, args in rows) + "\n"


def _make_sim_dir(state_dir: Path, udid: str, mtime: float, size_bytes: int = 128) -> Path:
    dev_dir = state_dir / "Library" / "Developer" / "CoreSimulator" / "Devices" / udid
    data_dir = dev_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    plist = dev_dir / "device.plist"
    plist.write_text("plist", encoding="utf-8")
    blob = data_dir / "blob.bin"
    blob.write_bytes(b"x" * size_bytes)
    for target in (blob, data_dir, plist, dev_dir):
        os.utime(target, (mtime, mtime))
    return dev_dir


class RunnerIdleProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state_dir = Path("/private/var/lib/gitea-runner")

    def test_probe_error_fails_closed(self) -> None:
        def failing_ps(_cmd, _timeout):
            return pruner.CmdResult(2, "", "illegal option")

        idle, reason = pruner.probe_runner_idle(
            "_gitea-runner", self.state_dir, own_pid=999, run_cmd=failing_ps
        )
        self.assertFalse(idle)
        self.assertIn("failed", reason)

    def test_empty_ps_output_fails_closed(self) -> None:
        idle, _ = pruner.probe_runner_idle(
            "_gitea-runner",
            self.state_dir,
            own_pid=999,
            run_cmd=lambda _c, _t: pruner.CmdResult(0, ""),
        )
        self.assertFalse(idle)

    def test_idle_runner_with_only_background_daemons(self) -> None:
        out = _ps_lines(
            [
                (1, 0, "root", "/sbin/launchd"),
                (73234, 1, "_gitea-runner", "/nix/store/x/bin/gitea-runner daemon --config /etc/cfg.yaml"),
                (53214, 1, "_gitea-runner", "/nix/store/y/bin/dufs --bind 127.0.0.1 --port 4227"),
                (15890, 1, "_gitea-runner", "/Library/Developer/SimLaunchHost.arm64"),
                (999, 1, "_gitea-runner", "python3 /nix/store/z/bin/gitea-runner-cache-prune"),
            ]
        )
        idle, _ = pruner.probe_runner_idle(
            "_gitea-runner",
            self.state_dir,
            own_pid=999,
            run_cmd=lambda _c, _t: pruner.CmdResult(0, out),
        )
        self.assertTrue(idle)

    def test_busy_non_xcode_child_of_daemon_blocks_prune(self) -> None:
        out = _ps_lines(
            [
                (73234, 1, "_gitea-runner", "/nix/store/x/bin/gitea-runner daemon --config /etc/cfg.yaml"),
                (80001, 73234, "_gitea-runner", "/bin/bash -e /tmp/step.sh"),
                (80002, 80001, "_gitea-runner", "cargo test --workspace"),
                (999, 1, "_gitea-runner", "python3 /nix/store/z/bin/gitea-runner-cache-prune"),
            ]
        )
        idle, reason = pruner.probe_runner_idle(
            "_gitea-runner",
            self.state_dir,
            own_pid=999,
            run_cmd=lambda _c, _t: pruner.CmdResult(0, out),
        )
        self.assertFalse(idle)
        self.assertIn("daemon child", reason)

    def test_active_xcode_without_daemon_parent_blocks_prune(self) -> None:
        out = _ps_lines(
            [
                (41156, 1, "_gitea-runner", "/usr/bin/xcodebuild test -scheme FerroGym"),
                (999, 1, "_gitea-runner", "python3 /nix/store/z/bin/gitea-runner-cache-prune"),
            ]
        )
        idle, reason = pruner.probe_runner_idle(
            "_gitea-runner",
            self.state_dir,
            own_pid=999,
            run_cmd=lambda _c, _t: pruner.CmdResult(0, out),
        )
        self.assertFalse(idle)
        self.assertIn("xcodebuild", reason)

    def test_other_user_xcode_does_not_block_runner_prune(self) -> None:
        out = _ps_lines(
            [
                (73234, 1, "_gitea-runner", "/nix/store/x/bin/gitea-runner daemon --config /etc/cfg.yaml"),
                (41156, 1, "hermes", "/usr/bin/xcodebuild test -scheme SwingCoach"),
                (999, 1, "_gitea-runner", "python3 /nix/store/z/bin/gitea-runner-cache-prune"),
            ]
        )
        idle, _ = pruner.probe_runner_idle(
            "_gitea-runner",
            self.state_dir,
            own_pid=999,
            run_cmd=lambda _c, _t: pruner.CmdResult(0, out),
        )
        self.assertTrue(idle)


class SimulatorAndCachePruneTests(unittest.TestCase):
    def test_busy_runner_executes_zero_simctl_commands(self) -> None:
        calls: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            res = pruner.prune_simulators(
                Path(tmp),
                max_device_gib=10,
                orphan_min_age_seconds=10800,
                idle=False,
                xcrun_bin="fake-xcrun",
                run_cmd=lambda cmd, _t: (calls.append(list(cmd)) or pruner.CmdResult(0, "")),
            )
        self.assertEqual(calls, [])
        self.assertEqual(res["deleted"], [])

    def test_simctl_list_failure_fails_closed(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd, _timeout):
            calls.append(list(cmd))
            return pruner.CmdResult(1, "", "simctl error")

        with tempfile.TemporaryDirectory() as tmp:
            pruner.prune_simulators(
                Path(tmp),
                max_device_gib=10,
                orphan_min_age_seconds=10800,
                idle=True,
                xcrun_bin="fake-xcrun",
                run_cmd=fake_run,
            )
        self.assertEqual(calls, [["fake-xcrun", "simctl", "list", "devices", "-j"]])

    def test_protects_recent_reserved_shutdown_ci_sim_and_deletes_only_old_orphan(self) -> None:
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # Recent reserved-but-shutdown simulator (25m old): must be preserved.
            _make_sim_dir(state, "RECENT-CI-UDID", now - 1500)
            # Aged orphaned simulator (4h old, still Booted from hard kill): shutdown + delete only this UDID.
            _make_sim_dir(state, "OLD-ORPHAN-UDID", now - 14400)
            # Aged shutdown baseline simulator under size limit: keep.
            _make_sim_dir(state, "BASELINE-SMALL", now - 14400, size_bytes=64)
            # Aged shutdown baseline simulator over size limit: erase only.
            _make_sim_dir(state, "BASELINE-HUGE", now - 14400, size_bytes=4096)

            payload = {
                "devices": {
                    "com.apple.CoreSimulator.SimRuntime.iOS-27-2": [
                        {"udid": "RECENT-CI-UDID", "name": "ferro-ci-ios-6064-1", "state": "Shutdown"},
                        {"udid": "OLD-ORPHAN-UDID", "name": "ferro-ci-watchos-5000-1", "state": "Booted"},
                        {"udid": "MISSING-DIR-CI", "name": "ferro-ci-ios-9999-1", "state": "Shutdown"},
                        {"udid": "BASELINE-SMALL", "name": "iPhone 17 Pro", "state": "Shutdown"},
                        {"udid": "BASELINE-HUGE", "name": "iPhone 18 Pro", "state": "Shutdown"},
                    ]
                }
            }
            calls: list[list[str]] = []

            def fake_run(cmd, _timeout):
                calls.append(list(cmd))
                if cmd[1:4] == ["simctl", "list", "devices"]:
                    return pruner.CmdResult(0, json.dumps(payload))
                return pruner.CmdResult(0, "")

            orig_size = pruner.dir_size_bytes
            pruner.dir_size_bytes = lambda p: 12 * 1024**3 if p.name == "BASELINE-HUGE" else 64
            try:
                res = pruner.prune_simulators(
                    state,
                    max_device_gib=10,
                    orphan_min_age_seconds=10800,
                    idle=True,
                    xcrun_bin="fake-xcrun",
                    now=now,
                    run_cmd=fake_run,
                )
            finally:
                pruner.dir_size_bytes = orig_size

        self.assertEqual(res["deleted"], ["OLD-ORPHAN-UDID"])
        self.assertEqual(res["erased"], ["BASELINE-HUGE"])
        self.assertIn("RECENT-CI-UDID:recent-ci", res["skipped"])
        self.assertIn("MISSING-DIR-CI:missing-dir", res["skipped"])
        # Must never invoke global `simctl shutdown all`.
        self.assertNotIn(["fake-xcrun", "simctl", "shutdown", "all"], calls)
        self.assertIn(["fake-xcrun", "simctl", "shutdown", "OLD-ORPHAN-UDID"], calls)
        self.assertIn(["fake-xcrun", "simctl", "delete", "OLD-ORPHAN-UDID"], calls)
        self.assertIn(["fake-xcrun", "simctl", "erase", "BASELINE-HUGE"], calls)

    def test_derived_data_skips_when_busy_and_preserves_protected_dirs_when_idle(self) -> None:
        now = 1_800_000_000.0
        old = now - 10 * 86400
        fresh = now - 3600
        with tempfile.TemporaryDirectory() as tmp:
            dd = Path(tmp)
            for name, mtime in (
                ("OldApp-abc", old),
                ("FreshApp-def", fresh),
                ("Index.noindex", old),
                ("SDKExplicitPrecompiledModules", old),
            ):
                d = dd / name
                d.mkdir()
                os.utime(d, (mtime, mtime))

            self.assertEqual(pruner.prune_derived_data(dd, 7, idle=False, now=now), [])
            self.assertTrue((dd / "OldApp-abc").exists())

            removed = pruner.prune_derived_data(dd, 7, idle=True, now=now)
            self.assertEqual(removed, ["OldApp-abc"])
            self.assertTrue((dd / "FreshApp-def").exists())
            self.assertTrue((dd / "Index.noindex").exists())
            self.assertTrue((dd / "SDKExplicitPrecompiledModules").exists())


if __name__ == "__main__":
    unittest.main()
