"""Weekly systemd/launchd backup freshness and host disk audit pushing signed Hermes webhooks."""

from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from typing import Any

from hermes_automation.disk import GIB
from hermes_automation.relay.signing import post_signed_webhook
from hermes_automation.timeutil import parse_systemd_timestamp, parse_timestamp

_LAUNCHD_EXIT_RE = re.compile(r"last exit code\s*=\s*(-?\d+)")
_LAUNCHD_STATE_RE = re.compile(r"state\s*=\s*(\S+)")


def inspect_systemd_unit(unit: str) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "systemctl",
            "show",
            unit,
            "--timestamp=unix",
            "-p",
            "Result",
            "-p",
            "ActiveState",
            "-p",
            "ExecMainExitTimestamp",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    kv: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            key, val = line.split("=", 1)
            kv[key.strip()] = val.strip()
    return {
        "unit": unit,
        "result": kv.get("Result", "unknown"),
        "active_state": kv.get("ActiveState", "unknown"),
        "exit_ts": parse_systemd_timestamp(kv.get("ExecMainExitTimestamp", "")),
        "has_timestamp": True,
    }


def inspect_launchd_job(spec: str) -> dict[str, Any]:
    """Inspect a macOS launchd job (``system/<label>``, ``gui/<uid>/<label>``, or bare ``<label>``)."""
    target = spec if "/" in spec else f"system/{spec}"
    proc = subprocess.run(
        ["launchctl", "print", target],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        return {
            "unit": spec,
            "result": "missing",
            "active_state": "missing",
            "exit_ts": 0.0,
            "has_timestamp": False,
        }
    out = proc.stdout
    state_match = _LAUNCHD_STATE_RE.search(out)
    state = state_match.group(1) if state_match else "unknown"
    exit_match = _LAUNCHD_EXIT_RE.search(out)
    if exit_match:
        code = int(exit_match.group(1))
        result = "success" if code == 0 else f"exit-{code}"
    elif state == "running":
        result = "success"
    else:
        result = "unknown"
    return {
        "unit": spec,
        "result": result,
        "active_state": state,
        "exit_ts": 0.0,
        "has_timestamp": False,
    }


def inspect_status_file(spec: str, *, now: float) -> tuple[dict[str, Any], str | None]:
    """Check a ``<path>:<max_hours>`` status file containing ``exit_code=`` and ``timestamp=``."""
    path_str, sep, max_h_str = spec.rpartition(":")
    if not sep or not path_str:
        return {"spec": spec, "ok": False}, f"invalid status_file spec: {spec}"
    try:
        max_h = float(max_h_str)
    except ValueError:
        return {"spec": spec, "ok": False}, f"invalid status_file max_hours: {spec}"

    if not os.path.isfile(path_str):
        return (
            {"spec": spec, "path": path_str, "exit_code": None, "age_hours": None, "ok": False},
            f"status {path_str}: missing",
        )
    try:
        with open(path_str, encoding="utf-8") as fh:
            raw = fh.read()
        mtime = os.stat(path_str).st_mtime
    except OSError as exc:
        return (
            {"spec": spec, "path": path_str, "exit_code": None, "age_hours": None, "ok": False},
            f"status {path_str}: unreadable ({exc})",
        )

    kv: dict[str, str] = {}
    for line in raw.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()

    raw_code = kv.get("exit_code")
    exit_code: int | None = None
    if raw_code is not None:
        try:
            exit_code = int(raw_code)
        except ValueError:
            exit_code = None
    ts = parse_timestamp(kv.get("timestamp"))
    if ts is None:
        ts = mtime
    age_h = round(max(0.0, (now - ts) / 3600.0), 1)
    ok = exit_code == 0 and age_h <= max_h
    problem: str | None = None
    if exit_code != 0:
        problem = f"status {path_str}: exit_code={raw_code!r}"
    elif age_h > max_h:
        problem = f"status {path_str}: age {age_h}h exceeds {max_h}h"
    return (
        {"spec": spec, "path": path_str, "exit_code": exit_code, "age_hours": age_h, "ok": ok},
        problem,
    )


def collect_backup_audit(
    host_label: str,
    units: Sequence[str],
    fresh_globs: Sequence[str],
    disk_paths: Sequence[str],
    *,
    status_files: Sequence[str] = (),
    platform: str = "auto",
    max_unit_age_hours: float = 30.0,
    now_ts: float | None = None,
    unit_inspector: Callable[[str], dict[str, Any]] | None = None,
    disk_inspector: Callable[[str], Any] = shutil.disk_usage,
) -> dict[str, Any]:
    """Verify recent backup systemd/launchd jobs, status files, dump globs, and disk space."""
    now = time.time() if now_ts is None else now_ts
    resolved_platform = (
        ("launchd" if sys.platform == "darwin" else "systemd") if platform == "auto" else platform
    )
    inspector = unit_inspector or (
        inspect_launchd_job if resolved_platform == "launchd" else inspect_systemd_unit
    )

    problems: list[str] = []
    unit_reports: list[dict[str, Any]] = []

    for unit in units:
        info = inspector(unit)
        has_ts = bool(info.get("has_timestamp", True))
        exit_ts = float(info.get("exit_ts") or 0.0)
        age_h = round((now - exit_ts) / 3600.0, 1) if exit_ts > 0 else None
        result = str(info.get("result") or "unknown")
        if has_ts:
            unit_ok = result == "success" and age_h is not None and age_h <= max_unit_age_hours
        else:
            unit_ok = result == "success"
        if not unit_ok:
            if result != "success":
                problems.append(f"unit {unit}: result={result}")
            elif has_ts and age_h is None:
                problems.append(f"unit {unit}: never completed since boot")
            elif has_ts:
                problems.append(f"unit {unit}: last completed {age_h}h ago (>{max_unit_age_hours}h)")
        unit_reports.append({"unit": unit, "result": result, "age_hours": age_h, "ok": unit_ok})

    status_reports: list[dict[str, Any]] = []
    for spec in status_files:
        report, problem = inspect_status_file(spec, now=now)
        status_reports.append(report)
        if problem:
            problems.append(problem)

    file_reports: list[dict[str, Any]] = []
    for spec in fresh_globs:
        parts = spec.split(":")
        if len(parts) != 3:
            problems.append(f"invalid fresh_glob spec: {spec}")
            continue
        base_dir, pattern, max_h_str = parts
        max_h = float(max_h_str)
        matches = glob.glob(os.path.join(base_dir, pattern))
        newest_path = ""
        newest_mtime = 0.0
        newest_size = 0
        for match in matches:
            try:
                st = os.stat(match)
            except OSError:
                continue
            if st.st_size > 0 and st.st_mtime > newest_mtime:
                newest_mtime = st.st_mtime
                newest_path = match
                newest_size = st.st_size
        age_h = round((now - newest_mtime) / 3600.0, 1) if newest_mtime > 0 else None
        file_ok = bool(newest_path) and age_h is not None and age_h <= max_h
        if not file_ok:
            if not newest_path:
                problems.append(f"file {base_dir}/{pattern}: no non-empty match")
            else:
                problems.append(f"file {newest_path}: age {age_h}h exceeds {max_h}h")
        file_reports.append(
            {
                "spec": spec,
                "newest": newest_path,
                "size_bytes": newest_size,
                "age_hours": age_h,
                "ok": file_ok,
            }
        )

    disk_reports: list[dict[str, Any]] = []
    for dpath in disk_paths:
        try:
            usage = disk_inspector(dpath)
            used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0
            avail_gib = round(usage.free / GIB, 1)
            if used_pct >= 85.0:
                problems.append(f"disk {dpath}: {used_pct}% used ({avail_gib} GiB free)")
            disk_reports.append({"path": dpath, "used_pct": used_pct, "avail_gib": avail_gib})
        except OSError as exc:
            problems.append(f"disk {dpath}: {exc}")

    return {
        "host": host_label,
        "platform": resolved_platform,
        "ok": len(problems) == 0,
        "checked_at": datetime.datetime.fromtimestamp(now, tz=datetime.UTC).isoformat(),
        "units": unit_reports,
        "status_files": status_reports,
        "files": file_reports,
        "disks": disk_reports,
        "problems": problems,
    }


def run_backup_audit(args: argparse.Namespace) -> int:
    report = collect_backup_audit(
        host_label=args.host_label,
        units=args.unit or [],
        fresh_globs=args.fresh_glob or [],
        disk_paths=args.disk_path or ["/"],
        status_files=args.status_file or [],
        platform=args.platform,
        max_unit_age_hours=args.max_unit_age_hours,
    )
    if report["ok"] and not args.always_send:
        return 0
    encoded = json.dumps(report).encode("utf-8")
    status, resp = post_signed_webhook(args.target_url, args.secret_file, "backup_audit", encoded)
    if not (200 <= status < 300):
        sys.stderr.write(f"[backup-audit] webhook POST failed: HTTP {status} {resp!r}\n")
        return 1
    return 0
