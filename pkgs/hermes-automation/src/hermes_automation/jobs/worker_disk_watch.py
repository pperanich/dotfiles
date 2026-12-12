"""Multi-host disk watchdog and safe idle worktree target/ cleaner for Hermes workers."""

from __future__ import annotations

import argparse
import importlib.resources
import json
import shutil
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from hermes_automation import _remote_disk_probe
from hermes_automation.config import HermesPaths, env_float
from hermes_automation.disk import (
    GIB,
    dir_size_bytes,
    disk_usage_snapshot,
    is_cargo_target_dir,
    worktree_git_info,
    worktree_latest_mtime,
)
from hermes_automation.rex import (
    RexError,
    active_sessions_blob,
    discover_remote_hosts,
    run_ephemeral_command,
)
from hermes_automation.state import load_json_state, save_json_state


def _active_processes_blob() -> str:
    try:
        proc = subprocess.run(
            ["ps", "-eo", "args"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def clean_idle_worktree_targets(
    worktrees_dir: Path,
    auto_clean_days: float,
    active_rex_blob: str,
    active_ps_blob: str,
    *,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Remove regenerable Rust target/ dirs inside idle worktrees older than auto_clean_days."""
    if auto_clean_days <= 0 or not worktrees_dir.is_dir():
        return []
    now = time.time() if now_ts is None else now_ts
    cutoff = now - (auto_clean_days * 86400.0)
    cleaned: list[dict[str, Any]] = []
    for wt in sorted(worktrees_dir.iterdir()):
        if not wt.is_dir():
            continue
        if wt.name in active_rex_blob or str(wt) in active_rex_blob:
            continue
        if wt.name in active_ps_blob or str(wt) in active_ps_blob:
            continue
        mtime = worktree_latest_mtime(wt)
        if mtime <= 0 or mtime > cutoff:
            continue
        target_dir = wt / "target"
        if not is_cargo_target_dir(target_dir):
            continue
        size_b = dir_size_bytes(target_dir)
        try:
            shutil.rmtree(target_dir)
            cleaned.append(
                {
                    "worktree": wt.name,
                    "path": str(target_dir),
                    "reclaimed_gib": round(size_b / GIB, 2),
                }
            )
        except OSError:
            continue
    return cleaned


def inspect_local_host(
    host_label: str,
    disk_path: Path,
    worktrees_dir: Path,
    extra_dirs: dict[str, Path],
    *,
    auto_clean_days: float = 7.0,
    now_ts: float | None = None,
) -> dict[str, Any]:
    now = time.time() if now_ts is None else now_ts
    cleaned = clean_idle_worktree_targets(
        worktrees_dir,
        auto_clean_days,
        active_sessions_blob(None),
        _active_processes_blob(),
        now_ts=now,
    )

    usage = disk_usage_snapshot(disk_path)
    worktrees: list[dict[str, Any]] = []
    wt_total_b = 0
    if worktrees_dir.is_dir():
        for wt in sorted(worktrees_dir.iterdir()):
            if not wt.is_dir():
                continue
            sz = dir_size_bytes(wt)
            wt_total_b += sz
            age_d = round((now - worktree_latest_mtime(wt)) / 86400.0, 1)
            branch, dirty = worktree_git_info(wt)
            worktrees.append(
                {
                    "name": wt.name,
                    "size_gib": round(sz / GIB, 2),
                    "age_days": age_d,
                    "branch": branch,
                    "dirty_files": dirty,
                }
            )
    worktrees.sort(key=lambda item: item["size_gib"], reverse=True)

    extras = {
        label: round(dir_size_bytes(path) / GIB, 2) for label, path in extra_dirs.items() if path.exists()
    }

    return {
        "host": host_label,
        "used_pct": usage.used_pct,
        "used_gib": usage.used_gib,
        "avail_gib": usage.avail_gib,
        "total_gib": usage.total_gib,
        "worktrees_gib": round(wt_total_b / GIB, 2),
        "worktrees": worktrees,
        "extras_gib": extras,
        "cleaned_targets": cleaned,
    }


def _load_remote_probe_source() -> str:
    return (
        importlib.resources.files("hermes_automation")
        .joinpath("_remote_disk_probe.py")
        .read_text(encoding="utf-8")
    )


def inspect_remote_rex_host(
    host_id: str,
    server: str,
    worktree_root: str,
    *,
    auto_clean_days: float = 7.0,
) -> dict[str, Any]:
    """Probe a remote Rex worker via an ephemeral session (always destroyed in finally)."""
    remote_rex_blob = active_sessions_blob(server)
    probe_cfg = json.dumps(
        {
            "host_id": host_id,
            "worktree_root": worktree_root,
            "auto_clean_days": float(auto_clean_days),
            "active_rex_blob": remote_rex_blob,
        }
    )
    try:
        output = run_ephemeral_command(
            server=server,
            label="disk-probe",
            command=["python3", "-c", _load_remote_probe_source(), probe_cfg],
            timeout=90,
        )
    except RexError as exc:
        return {"host": host_id, "error": str(exc)}

    for line in output.splitlines():
        if _remote_disk_probe.MARKER in line:
            try:
                return json.loads(line.split(_remote_disk_probe.MARKER, 1)[1])
            except json.JSONDecodeError as exc:
                return {"host": host_id, "error": f"invalid remote probe JSON: {exc}"}
    return {"host": host_id, "error": "remote probe returned no JSON output"}


def evaluate_and_format(
    reports: Sequence[dict[str, Any]],
    state_path: Path,
    *,
    warn_pct: float = 70.0,
    urgent_pct: float = 85.0,
    min_avail_gib: float = 150.0,
    warn_worktrees_gib: float = 40.0,
    growth_warn_gib: float = 30.0,
) -> str:
    prev_state, _ = load_json_state(state_path)
    prev_used = (prev_state or {}).get("used_gib") or {}

    alerts: list[str] = []
    severity = "OK"
    next_used: dict[str, float] = dict(prev_used)

    for rep in reports:
        host = rep.get("host", "unknown")
        if rep.get("error"):
            alerts.append(f"- **{host}**: probe error — {rep['error']}")
            if severity == "OK":
                severity = "WARN"
            continue
        used_pct = float(rep.get("used_pct", 0.0))
        used_gib = float(rep.get("used_gib", 0.0))
        avail_gib = float(rep.get("avail_gib", 0.0))
        wt_gib = float(rep.get("worktrees_gib", 0.0))
        next_used[host] = used_gib

        reclaimed_host = sum(float(c.get("reclaimed_gib", 0.0)) for c in rep.get("cleaned_targets") or [])

        host_flags: list[str] = []
        if used_pct >= urgent_pct or avail_gib < (min_avail_gib / 2.0):
            severity = "URGENT"
            host_flags.append(f"disk urgent ({used_pct}% used, {avail_gib} GiB free)")
        elif used_pct >= warn_pct or avail_gib < min_avail_gib:
            if severity == "OK":
                severity = "WARN"
            host_flags.append(f"disk high ({used_pct}% used, {avail_gib} GiB free)")

        if wt_gib >= warn_worktrees_gib:
            if severity == "OK":
                severity = "WARN"
            host_flags.append(f"worktrees={wt_gib} GiB (>= {warn_worktrees_gib} GiB)")

        if host in prev_used:
            delta = round(used_gib - float(prev_used[host]), 1)
            if delta >= growth_warn_gib:
                if severity == "OK":
                    severity = "WARN"
                host_flags.append(f"grew +{delta} GiB since last check")

        if reclaimed_host >= 1.0:
            if severity == "OK":
                severity = "CLEANED"
            host_flags.append(f"auto-reclaimed {round(reclaimed_host, 1)} GiB from idle target/ dirs")

        if host_flags:
            alerts.append(f"- **{host}**: " + "; ".join(host_flags))

    save_json_state(state_path, {"used_gib": next_used})

    if not alerts:
        return "wakeAgent=false"

    lines = [f"### Worker/CI Disk Watch ({severity})", "", *alerts, ""]
    for rep in reports:
        host = rep.get("host", "unknown")
        if rep.get("error"):
            continue
        lines.append(
            f"#### {host}: {rep['used_gib']}/{rep['total_gib']} GiB "
            f"({rep['used_pct']}% used, {rep['avail_gib']} GiB free)"
        )
        if rep.get("cleaned_targets"):
            items = ", ".join(f"`{c['worktree']}` ({c['reclaimed_gib']} GiB)" for c in rep["cleaned_targets"])
            lines.append(f"- Auto-cleaned idle `target/` dirs: {items}")
        if rep.get("worktrees"):
            lines.append(f"- Worktrees total: `{rep['worktrees_gib']} GiB`")
            for wt in rep["worktrees"][:6]:
                dirty_note = f", dirty={wt['dirty_files']}" if wt.get("dirty_files") else ", clean"
                br_note = f", branch=`{wt['branch']}`" if wt.get("branch") else ""
                lines.append(
                    f"  - `{wt['name']}`: {wt['size_gib']} GiB (age {wt['age_days']}d{br_note}{dirty_note})"
                )
        if rep.get("extras_gib"):
            ext = ", ".join(f"{k}={v} GiB" for k, v in sorted(rep["extras_gib"].items()))
            lines.append(f"- Caches: {ext}")
        lines.append("")
    return "\n".join(lines).strip()


def _build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="worker-disk-watch",
        description="Monitor coordinator and remote Rex worker disk space and clean idle Cargo target/ dirs.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    auto_clean_days = env_float("HERMES_AUTO_CLEAN_TARGET_DAYS", 7.0)

    reports = [
        inspect_local_host(
            host_label="pp-ms1",
            disk_path=Path("/"),
            worktrees_dir=paths.worktrees_dir,
            extra_dirs={
                "colima": paths.user_home / ".colima",
                "cargo": paths.user_home / ".cargo",
                "cache": paths.user_home / ".cache",
            },
            auto_clean_days=auto_clean_days,
        )
    ]
    for host in discover_remote_hosts():
        reports.append(
            inspect_remote_rex_host(
                host.host_id,
                host.server,
                host.worktree_root,
                auto_clean_days=auto_clean_days,
            )
        )

    out = evaluate_and_format(
        reports,
        paths.state_file("worker-disk-watch.json"),
        warn_pct=env_float("HERMES_DISK_WARN_PCT", 70.0),
        urgent_pct=env_float("HERMES_DISK_URGENT_PCT", 85.0),
        min_avail_gib=env_float("HERMES_DISK_MIN_AVAIL_GIB", 150.0),
        warn_worktrees_gib=env_float("HERMES_WORKTREES_WARN_GIB", 40.0),
        growth_warn_gib=env_float("HERMES_DISK_GROWTH_WARN_GIB", 30.0),
    )
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
