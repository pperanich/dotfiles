"""Weekly systemd backup freshness and host disk audit pushing signed Hermes webhooks."""

from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from typing import Any

from hermes_automation.disk import GIB
from hermes_automation.relay.signing import post_signed_webhook
from hermes_automation.timeutil import parse_systemd_timestamp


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
    }


def collect_backup_audit(
    host_label: str,
    units: Sequence[str],
    fresh_globs: Sequence[str],
    disk_paths: Sequence[str],
    *,
    max_unit_age_hours: float = 30.0,
    now_ts: float | None = None,
    unit_inspector: Callable[[str], dict[str, Any]] = inspect_systemd_unit,
    disk_inspector: Callable[[str], Any] = shutil.disk_usage,
) -> dict[str, Any]:
    """Verify recent backup systemd units, fresh dump globs, and host disk space."""
    now = time.time() if now_ts is None else now_ts
    problems: list[str] = []
    unit_reports: list[dict[str, Any]] = []

    for unit in units:
        info = unit_inspector(unit)
        exit_ts = float(info.get("exit_ts") or 0.0)
        age_h = round((now - exit_ts) / 3600.0, 1) if exit_ts > 0 else None
        result = str(info.get("result") or "unknown")
        unit_ok = result == "success" and age_h is not None and age_h <= max_unit_age_hours
        if not unit_ok:
            if result != "success":
                problems.append(f"unit {unit}: result={result}")
            elif age_h is None:
                problems.append(f"unit {unit}: never completed since boot")
            else:
                problems.append(f"unit {unit}: last completed {age_h}h ago (>{max_unit_age_hours}h)")
        unit_reports.append({"unit": unit, "result": result, "age_hours": age_h, "ok": unit_ok})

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
        "ok": len(problems) == 0,
        "checked_at": datetime.datetime.fromtimestamp(now, tz=datetime.UTC).isoformat(),
        "units": unit_reports,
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
