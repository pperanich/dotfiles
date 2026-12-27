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

_IGNORED_MTIME_DIRS = frozenset({"node_modules", ".build", "DerivedData"})
_ORIGIN_SLUG_RE = re.compile(r"(?:://[^/]+/|[:/])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_TASK_ID_RE = re.compile(r"(?:^|[^A-Za-z0-9])(t_[0-9a-f]{6,12})(?:[^A-Za-z0-9]|$)")


def is_target_dir_name(name: str) -> bool:
    """Return True for Cargo target directory names (`target`, `cargo-target`, `target-*`, `*-target`)."""
    return name in {"target", "cargo-target"} or name.startswith("target-") or name.endswith("-target")


def target_dir_owner_stem(name: str) -> str:
    """Strip cache directory suffixes to find a sibling worktree's owner name."""
    for suffix in ("-probe-target", "-target", "-derived-data", "-dd"):
        if name.endswith(suffix):
            stem = name[: -len(suffix)]
            return stem if stem else ""
    return ""


def extract_task_id(name: str) -> str | None:
    """Extract a Kanban task ID (`t_<hex>`) embedded in a directory name, or None."""
    match = _TASK_ID_RE.search(name)
    return match.group(1) if match else None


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
        if entry.name in _IGNORED_MTIME_DIRS or is_target_dir_name(entry.name):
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


def is_xcode_derived_data_dir(path: Path) -> bool:
    """Verify *path* looks like a regenerable Xcode DerivedData directory."""
    if not path.is_dir() or path.is_symlink():
        return False
    return (
        (path / "Build" / "Products").is_dir()
        or (path / "Build" / "Intermediates.noindex").is_dir()
        or (path / "ModuleCache.noindex").is_dir()
        or (path / "Index.noindex").is_dir()
        or ((path / "Build").is_dir() and (path / "info.plist").is_file())
    )


def _apple_generated_has_tracked_files(repo_root: Path) -> bool | None:
    """Return True if tracked files exist under apple/generated, False if clean, None if unknown."""
    try:
        inside = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return None
        tracked = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "--", "apple/generated"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if tracked.returncode != 0:
            return None
        return bool(tracked.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None


def find_regenerable_build_dirs(wt: Path) -> list[Path]:
    """Return safe-to-delete Cargo target and Apple build directories inside *wt*."""
    if not wt.is_dir() or wt.is_symlink():
        return []
    if is_target_dir_name(wt.name) and is_cargo_target_dir(wt):
        return [wt]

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

    # Scan depth-1 and depth-2 Cargo target dirs (e.g. target, checkout/target, scratch/cargo-target).
    try:
        children = sorted(wt.iterdir())
    except OSError:
        children = []
    for child in children:
        if not child.is_dir() or child.is_symlink() or child.name.startswith("."):
            continue
        if is_target_dir_name(child.name) and is_cargo_target_dir(child):
            _add(child)
            continue
        try:
            grandchildren = sorted(child.iterdir())
        except OSError:
            grandchildren = []
        for grand in grandchildren:
            if not grand.is_dir() or grand.is_symlink() or grand.name.startswith("."):
                continue
            if is_target_dir_name(grand.name) and is_cargo_target_dir(grand):
                _add(grand)

    # Regenerable SwiftPM / Xcode build directories at root, checkout/, or depth-1 nested git checkouts.
    bases = [wt]
    seen_bases = {wt.resolve()}
    for cand in (wt / "checkout", *children):
        if not cand.is_dir() or cand.is_symlink() or cand.name.startswith("."):
            continue
        if cand.name != "checkout" and not (cand / ".git").exists():
            continue
        resolved_base = cand.resolve()
        if resolved_base not in seen_bases:
            seen_bases.add(resolved_base)
            bases.append(cand)
    for base in bases:
        for rel in (".build", "DerivedData", "apple/.build", "apple/Build", "apple/DerivedData"):
            _add(base / rel)
        is_generated_apple = (base / "Cargo.toml").is_file() or (base / "apple" / "project.yml").is_file()
        if not is_generated_apple:
            continue
        apple_gen = base / "apple" / "generated"
        if apple_gen.is_dir() and not apple_gen.is_symlink():
            if _apple_generated_has_tracked_files(base) is False:
                _add(apple_gen)
            else:
                for entry in sorted(apple_gen.glob("*.xcframework")):
                    _add(entry)
        for parent_rel in ("apple/build", "apple/Frameworks"):
            parent_dir = base / parent_rel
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
