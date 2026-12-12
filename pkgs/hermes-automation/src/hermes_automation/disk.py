"""Disk usage and git worktree inspection helpers."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

GIB = 1024**3
MIB = 1024**2
KIB = 1024

_IGNORED_MTIME_DIRS = frozenset({"target", "node_modules", ".build"})


@dataclass(frozen=True, slots=True)
class DiskUsageSnapshot:
    used_pct: float
    used_gib: float
    avail_gib: float
    total_gib: float


def dir_size_bytes(path: Path, *, timeout: int = 60) -> int:
    """Measure directory disk usage via ``du -sk``, returning 0 on missing path or error."""
    if not path.exists():
        return 0
    try:
        proc = subprocess.run(
            ["du", "-sk", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    if proc.returncode != 0 or not proc.stdout.strip():
        return 0
    try:
        return int(proc.stdout.split()[0]) * KIB
    except (IndexError, ValueError):
        return 0


def format_bytes_human(size_bytes: int) -> str:
    if size_bytes >= GIB:
        return f"{size_bytes / GIB:.1f} GiB"
    if size_bytes >= MIB:
        return f"{size_bytes / MIB:.1f} MiB"
    if size_bytes >= KIB:
        return f"{size_bytes / KIB:.1f} KiB"
    return f"{size_bytes} B"


def disk_usage_snapshot(path: Path) -> DiskUsageSnapshot:
    usage = shutil.disk_usage(path)
    used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0
    return DiskUsageSnapshot(
        used_pct=used_pct,
        used_gib=round(usage.used / GIB, 1),
        avail_gib=round(usage.free / GIB, 1),
        total_gib=round(usage.total / GIB, 1),
    )


def worktree_latest_mtime(wt: Path) -> float:
    """Return latest mtime across *wt* and its top-level entries, skipping build caches."""
    try:
        latest = wt.stat().st_mtime
    except OSError:
        return 0.0
    try:
        entries = list(wt.iterdir())
    except OSError:
        return latest
    for entry in entries:
        if entry.name in _IGNORED_MTIME_DIRS:
            continue
        try:
            mt = entry.stat().st_mtime
        except OSError:
            continue
        if mt > latest:
            latest = mt
    return latest


def worktree_git_info(wt: Path) -> tuple[str, int]:
    """Return ``(branch, dirty_file_count)`` for a git worktree."""
    branch = "?"
    dirty = 0
    try:
        p_br = subprocess.run(
            ["git", "-C", str(wt), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if p_br.returncode == 0 and p_br.stdout.strip():
            branch = p_br.stdout.strip()
        p_st = subprocess.run(
            ["git", "-C", str(wt), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if p_st.returncode == 0:
            dirty = sum(1 for line in p_st.stdout.splitlines() if line.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return branch, dirty


def is_cargo_target_dir(target_dir: Path) -> bool:
    """Verify *target_dir* looks like a regenerable Cargo build directory."""
    if not target_dir.is_dir():
        return False
    return (
        (target_dir / "CACHEDIR.TAG").is_file()
        or (target_dir / "debug").is_dir()
        or (target_dir / "release").is_dir()
    )
