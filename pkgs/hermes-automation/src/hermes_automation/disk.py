"""Disk usage and git worktree inspection helpers."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

GIB = 1024**3
MIB = 1024**2
KIB = 1024

_IGNORED_MTIME_DIRS = frozenset({"target", "node_modules", ".build", "DerivedData"})
_ORIGIN_SLUG_RE = re.compile(r"(?:://[^/]+/|[:/])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")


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


def find_regenerable_build_dirs(wt: Path) -> list[Path]:
    """Return safe-to-delete Cargo target/ and Apple build directories inside *wt*."""
    found: list[Path] = []
    seen: set[Path] = set()

    def _add(cand: Path) -> None:
        if not cand.is_dir() or cand.is_symlink():
            return
        resolved = cand.resolve()
        if any(parent == resolved or parent in resolved.parents for parent in seen):
            return
        seen.add(resolved)
        found.append(cand)

    # Top-level and depth-1 Cargo target/ directories.
    if is_cargo_target_dir(wt / "target"):
        _add(wt / "target")
    try:
        children = sorted(wt.iterdir())
    except OSError:
        children = []
    for child in children:
        if child.is_dir() and not child.is_symlink() and not child.name.startswith("."):
            nested = child / "target"
            if is_cargo_target_dir(nested):
                _add(nested)

    # Regenerable SwiftPM / Xcode build directories.
    for rel in (".build", "DerivedData", "apple/.build", "apple/Build", "apple/DerivedData"):
        _add(wt / rel)

    # Generated .xcframework bundles under apple build/framework output dirs when Cargo or XcodeGen builds them.
    is_generated_apple = (wt / "Cargo.toml").is_file() or (wt / "apple" / "project.yml").is_file()
    if is_generated_apple:
        for parent_rel in ("apple/build", "apple/Frameworks", "apple/generated"):
            parent_dir = wt / parent_rel
            if parent_dir.is_dir() and not parent_dir.is_symlink():
                for entry in sorted(parent_dir.glob("*.xcframework")):
                    _add(entry)

    return found


def discover_local_worktree_dirs(repos_dir: Path, primary_worktrees_dir: Path) -> list[Path]:
    """Return existing managed .worktrees directories across top-level and per-repo layouts."""
    seen: set[Path] = set()
    roots: list[Path] = []

    def _add(cand: Path) -> None:
        if not cand.is_dir():
            return
        resolved = cand.resolve()
        if resolved not in seen:
            seen.add(resolved)
            roots.append(cand)

    _add(primary_worktrees_dir)
    if repos_dir.is_dir():
        for entry in sorted(repos_dir.iterdir()):
            if entry.is_dir() and not entry.name.startswith("."):
                _add(entry / ".worktrees")
    return roots


def worktree_parent_repo(wt: Path) -> Path | None:
    """Return the main checkout root if *wt* is a linked git worktree, else None."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(wt), "rev-parse", "--git-dir", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    git_dir = Path(lines[0])
    common_dir = Path(lines[1])
    git_dir = (wt / git_dir).resolve() if not git_dir.is_absolute() else git_dir.resolve()
    common_dir = (wt / common_dir).resolve() if not common_dir.is_absolute() else common_dir.resolve()
    if git_dir == common_dir:
        return None
    return common_dir.parent


def worktree_head_sha(wt: Path) -> str | None:
    """Return the full HEAD commit SHA for a git worktree, or None on error."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(wt), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha if len(sha) >= 7 else None


def repo_origin_slug(repo_dir: Path) -> str | None:
    """Extract ``owner/name`` from ``origin`` remote URL, or None if unavailable."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    match = _ORIGIN_SLUG_RE.search(raw)
    return match.group(1) if match else None
