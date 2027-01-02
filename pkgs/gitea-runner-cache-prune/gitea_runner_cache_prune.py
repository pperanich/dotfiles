#!/usr/bin/env python3
"""Fail-closed actcache, DerivedData, and orphaned CI simulator pruner for Darwin gitea-runner."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_ORPHAN_MIN_AGE_MINUTES = 180
DEFAULT_ACTCACHE_MAX_GIB = 20
DEFAULT_DERIVED_DATA_MAX_AGE_DAYS = 7
DEFAULT_SIMULATOR_MAX_DEVICE_GIB = 10

_DAEMON_RE = re.compile(r"(?:^|[\s/])(?:gitea-runner|act_runner)\b.*\bdaemon\b", re.IGNORECASE)
_ACTIVE_JOB_RE = re.compile(
    r"(?:^|[\s/])(?:xcodebuild|simctl|xctest|swift|swiftc|xcodegen|cargo|rustc|boltffi|apple_test_ci\.py)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ProcRow:
    pid: int
    ppid: int
    user: str
    args: str


@dataclass(frozen=True)
class CmdResult:
    returncode: int
    stdout: str
    stderr: str = ""


Runner = Callable[[Sequence[str], float], CmdResult]


def default_run_cmd(cmd: Sequence[str], timeout: float = 30.0) -> CmdResult:
    try:
        proc = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return CmdResult(proc.returncode, proc.stdout, proc.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        return CmdResult(127, "", str(exc))


def parse_ps_output(raw: str) -> list[ProcRow]:
    rows: list[ProcRow] = []
    for line in raw.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        rows.append(ProcRow(pid=pid, ppid=ppid, user=parts[2], args=parts[3]))
    return rows


def probe_runner_idle(
    runner_user: str,
    state_dir: Path,
    *,
    own_pid: int | None = None,
    run_cmd: Runner = default_run_cmd,
) -> tuple[bool, str]:
    """Return (True, reason) only when ps succeeds and proves no runner job is active."""
    res = run_cmd(["/bin/ps", "-eo", "pid=,ppid=,user=,args="], 10.0)
    if res.returncode != 0:
        return False, f"ps probe failed (exit {res.returncode})"
    rows = parse_ps_output(res.stdout)
    if not rows:
        return False, "ps probe returned no processes"

    me = os.getpid() if own_pid is None else own_pid
    by_pid = {r.pid: r for r in rows}
    ignored_pids: set[int] = {me}
    # Ignore our own wrapper shell/subprocesses, never the runner daemon.
    cur = by_pid.get(me)
    while cur is not None and cur.ppid > 1:
        parent = by_pid.get(cur.ppid)
        if parent is None or _DAEMON_RE.search(parent.args):
            break
        if "gitea-runner-cache-prune" in parent.args or "gitea_runner_cache_prune" in parent.args:
            ignored_pids.add(parent.pid)
        cur = parent
    for r in rows:
        if r.ppid == me:
            ignored_pids.add(r.pid)

    user_rows = [r for r in rows if r.user == runner_user and r.pid not in ignored_pids]
    daemon_pids = {r.pid for r in user_rows if _DAEMON_RE.search(r.args)}

    # Any descendant of gitea-runner daemon indicates an active CI step, including non-Xcode phases.
    descendants: set[int] = set()
    frontier = set(daemon_pids)
    while frontier:
        children = {r.pid for r in user_rows if r.ppid in frontier and r.pid not in descendants}
        descendants.update(children)
        frontier = children
    if descendants:
        sample = by_pid[min(descendants)].args[:100]
        return False, f"active runner daemon child pid={min(descendants)}: {sample}"

    work_marker = str(state_dir / "work") + "/"
    for r in user_rows:
        if r.pid in daemon_pids:
            continue
        if work_marker in r.args:
            return False, f"active job workspace process pid={r.pid}: {r.args[:100]}"
        if _ACTIVE_JOB_RE.search(r.args):
            return False, f"active build/simulator process pid={r.pid}: {r.args[:100]}"

    return True, "idle"


def prune_actcache(actcache_dir: Path, max_gib: int) -> int:
    """Trim actcache LRU to 80% of max_gib when above cap; returns deleted file count."""
    if max_gib <= 0 or not actcache_dir.is_dir():
        return 0
    max_bytes = max_gib * 1024 * 1024 * 1024
    target_bytes = (max_bytes * 80) // 100
    entries: list[tuple[float, int, Path]] = []
    total = 0
    for root, _dirs, files in os.walk(actcache_dir):
        for name in files:
            p = Path(root) / name
            try:
                st = p.lstat()
            except OSError:
                continue
            entries.append((st.st_atime, st.st_size, p))
            total += st.st_size
    if total <= max_bytes:
        return 0
    entries.sort(key=lambda item: item[0])
    removed = 0
    for _atime, size, p in entries:
        try:
            p.unlink()
            removed += 1
            total -= size
        except OSError:
            continue
        if total <= target_bytes:
            break
    for root, dirs, files in os.walk(actcache_dir, topdown=False):
        cur = Path(root)
        if cur == actcache_dir:
            continue
        if not dirs and not files:
            try:
                cur.rmdir()
            except OSError:
                pass
    return removed


def prune_derived_data(
    dd_dir: Path,
    max_age_days: int,
    *,
    idle: bool,
    now: float | None = None,
) -> list[str]:
    """Delete expired DerivedData directories only when runner is confirmed idle."""
    if not idle or max_age_days <= 0 or not dd_dir.is_dir():
        return []
    ts = time.time() if now is None else now
    cutoff = ts - (max_age_days * 86400)
    removed: list[str] = []
    try:
        children = sorted(dd_dir.iterdir())
    except OSError:
        return []
    for child in children:
        if not child.is_dir() or child.is_symlink():
            continue
        if child.name.endswith(".noindex") or child.name == "SDKExplicitPrecompiledModules":
            continue
        try:
            mtime = child.stat().st_mtime
        except OSError:
            continue
        if mtime < cutoff:
            shutil.rmtree(child, ignore_errors=True)
            removed.append(child.name)
    return removed


def device_latest_mtime(dev_dir: Path) -> float | None:
    """Return latest mtime across a CoreSimulator device dir and key metadata, or None if unreadable."""
    if not dev_dir.is_dir():
        return None
    latest: float | None = None
    candidates = [dev_dir, dev_dir / "device.plist", dev_dir / "data"]
    try:
        for child in dev_dir.iterdir():
            candidates.append(child)
    except OSError:
        return None
    for path in candidates:
        try:
            m = path.stat().st_mtime
        except OSError:
            continue
        if latest is None or m > latest:
            latest = m
    return latest


def dir_size_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).lstat().st_size
            except OSError:
                continue
    return total


def prune_simulators(
    state_dir: Path,
    *,
    max_device_gib: int,
    orphan_min_age_seconds: int,
    idle: bool,
    xcrun_bin: str = "/usr/bin/xcrun",
    now: float | None = None,
    run_cmd: Runner = default_run_cmd,
) -> dict[str, list[str]]:
    """Prune only confirmed idle, aged -ci- orphans and oversized shutdown baseline simulators."""
    actions: dict[str, list[str]] = {"deleted": [], "erased": [], "skipped": []}
    if not idle:
        return actions
    if xcrun_bin == "/usr/bin/xcrun" and not Path(xcrun_bin).is_file():
        return actions

    listing = run_cmd([xcrun_bin, "simctl", "list", "devices", "-j"], 30.0)
    if listing.returncode != 0:
        return actions
    try:
        payload: dict[str, Any] = json.loads(listing.stdout)
    except json.JSONDecodeError:
        return actions
    devices_map = payload.get("devices")
    if not isinstance(devices_map, dict):
        return actions

    # Never invoke global `simctl shutdown all`; act only on individually verified idle devices.
    run_cmd([xcrun_bin, "simctl", "delete", "unavailable"], 30.0)

    ts = time.time() if now is None else now
    sim_root = state_dir / "Library" / "Developer" / "CoreSimulator" / "Devices"
    max_device_bytes = max_device_gib * 1024 * 1024 * 1024

    for entries in devices_map.values():
        if not isinstance(entries, list):
            continue
        for dev in entries:
            if not isinstance(dev, dict):
                continue
            udid = str(dev.get("udid") or "").strip()
            name = str(dev.get("name") or "").strip()
            state = str(dev.get("state") or "").strip().lower()
            if not udid:
                continue
            dev_dir = sim_root / udid
            latest_mtime = device_latest_mtime(dev_dir)
            if latest_mtime is None:
                actions["skipped"].append(f"{udid}:missing-dir")
                continue
            age = ts - latest_mtime

            if "-ci-" in name.lower():
                if age < orphan_min_age_seconds:
                    actions["skipped"].append(f"{udid}:recent-ci")
                    continue
                if state != "shutdown":
                    run_cmd([xcrun_bin, "simctl", "shutdown", udid], 30.0)
                del_res = run_cmd([xcrun_bin, "simctl", "delete", udid], 30.0)
                if del_res.returncode == 0:
                    actions["deleted"].append(udid)
            elif (
                max_device_gib > 0
                and state == "shutdown"
                and age >= orphan_min_age_seconds
                and dir_size_bytes(dev_dir) >= max_device_bytes
            ):
                erase_res = run_cmd([xcrun_bin, "simctl", "erase", udid], 60.0)
                if erase_res.returncode == 0:
                    actions["erased"].append(udid)

    return actions


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gitea-runner-cache-prune")
    p.add_argument("--user", required=True, help="Runner username (e.g. _gitea-runner).")
    p.add_argument("--state-dir", type=Path, required=True, help="Runner state/home directory.")
    p.add_argument("--actcache-dir", type=Path, required=True, help="Runner actcache directory.")
    p.add_argument("--actcache-max-gib", type=int, default=DEFAULT_ACTCACHE_MAX_GIB)
    p.add_argument("--derived-data-max-age-days", type=int, default=DEFAULT_DERIVED_DATA_MAX_AGE_DAYS)
    p.add_argument("--simulator-max-device-gib", type=int, default=DEFAULT_SIMULATOR_MAX_DEVICE_GIB)
    p.add_argument("--orphan-min-age-minutes", type=int, default=DEFAULT_ORPHAN_MIN_AGE_MINUTES)
    p.add_argument("--xcrun", default="/usr/bin/xcrun")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    prune_actcache(args.actcache_dir, args.actcache_max_gib)
    idle, reason = probe_runner_idle(args.user, args.state_dir)
    if not idle:
        print(f"gitea-runner-cache-prune: skipping Xcode/simulator prune ({reason})", flush=True)
        return 0
    dd_dir = args.state_dir / "Library" / "Developer" / "Xcode" / "DerivedData"
    prune_derived_data(dd_dir, args.derived_data_max_age_days, idle=idle)
    prune_simulators(
        args.state_dir,
        max_device_gib=args.simulator_max_device_gib,
        orphan_min_age_seconds=max(60, args.orphan_min_age_minutes * 60),
        idle=idle,
        xcrun_bin=args.xcrun,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
