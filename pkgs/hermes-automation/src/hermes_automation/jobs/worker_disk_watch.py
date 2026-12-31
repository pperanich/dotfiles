"""Multi-host disk watchdog and safe idle worktree target/ cleaner for Hermes workers."""

from __future__ import annotations

import argparse
import contextlib
import importlib.resources
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any

from hermes_automation import _remote_disk_probe
from hermes_automation.config import HermesPaths, env_float
from hermes_automation.disk import (
    GIB,
    dir_size_bytes,
    discover_local_worktree_dirs,
    disk_usage_snapshot,
    extract_task_id,
    find_regenerable_build_dirs,
    is_cargo_target_dir,
    is_target_dir_name,
    is_xcode_derived_data_dir,
    repo_origin_slug,
    target_dir_owner_stem,
    worktree_git_info,
    worktree_head_sha,
    worktree_latest_mtime,
    worktree_parent_repo,
)
from hermes_automation.gitea import GiteaClient, GiteaError
from hermes_automation.hermes_store import query_active_kanban_tasks, query_all_kanban_task_statuses
from hermes_automation.rex import (
    RexError,
    active_sessions_blob,
    discover_remote_hosts,
    run_ephemeral_command,
)
from hermes_automation.state import load_json_state, save_json_state

PROTECTED_CARD_STATUSES = frozenset({"running", "ready", "review", "scheduled"})
_SIM_BUSY_TOKENS = ("xcodebuild", "simctl", "xctest", "swift-test", "boltffi")
_SIM_UDID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_COMPACT_TASK_HEX_RE = re.compile(r"(?:^|-)t([0-9a-f]{4,12})(?:$|-)")
_CARGO_PROC_RE = re.compile(r"(?:^|[\s/])(?:cargo|rustc)(?=$|\s)")
_UID_LINE_RE = re.compile(r"^uid=(\d+)\s+(.*)$")


def _active_processes_blob() -> str:
    try:
        proc = subprocess.run(
            ["ps", "-eo", "uid=,args="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            return ""
        lines: list[str] = []
        for raw in proc.stdout.splitlines():
            stripped = raw.strip()
            if not stripped:
                continue
            parts = stripped.split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                lines.append(f"uid={parts[0]} {parts[1]}")
            else:
                lines.append(stripped)
        return "\n".join(lines)
    except (OSError, subprocess.SubprocessError):
        return ""


def _filter_ps_blob_for_uid(ps_blob: str, uid: int) -> str:
    """Return process lines owned by *uid*, keeping untagged synthetic lines."""
    kept: list[str] = []
    for line in ps_blob.splitlines():
        match = _UID_LINE_RE.match(line)
        if match is not None:
            if int(match.group(1)) == uid:
                kept.append(match.group(2))
        else:
            kept.append(line)
    return "\n".join(kept)


def _has_active_cargo(active_ps_blob: str) -> bool:
    for line in active_ps_blob.splitlines():
        if not _CARGO_PROC_RE.search(line):
            continue
        if "/gitea-runner/" in line:
            continue
        return True
    return False


def _collect_protected_worktree_refs(
    state_root: Path | None,
    task_statuses: Mapping[tuple[str, str], str],
) -> tuple[set[str], str]:
    """Return protected Kanban task IDs and combined text references for active/review/scheduled cards."""
    protected_ids = {
        tid for (_board, tid), status in task_statuses.items() if status in PROTECTED_CARD_STATUSES
    }
    if state_root is None:
        return protected_ids, ""
    chunks: list[str] = []
    for task in query_active_kanban_tasks(state_root, statuses=tuple(PROTECTED_CARD_STATUSES)):
        protected_ids.add(task.card_id)
        chunks.extend([task.body, task.result, *task.comments])
    return protected_ids, "\n".join(c for c in chunks if c)


def clean_idle_worktree_targets(
    worktrees_dir: Path,
    auto_clean_days: float,
    active_rex_blob: str,
    active_ps_blob: str,
    *,
    now_ts: float | None = None,
    protected_task_ids: AbstractSet[str] = frozenset(),
    protected_refs_blob: str = "",
    emergency: bool = False,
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
        stem = target_dir_owner_stem(wt.name)
        if wt.name in active_rex_blob or str(wt) in active_rex_blob:
            continue
        if wt.name in active_ps_blob or str(wt) in active_ps_blob:
            continue
        if stem and (stem in active_rex_blob or stem in active_ps_blob):
            continue
        if not emergency:
            tid = extract_task_id(wt.name) or (extract_task_id(stem) if stem else None)
            if (
                wt.name in protected_task_ids
                or (stem and stem in protected_task_ids)
                or (tid and tid in protected_task_ids)
            ):
                continue
            if protected_refs_blob and (
                wt.name in protected_refs_blob
                or str(wt) in protected_refs_blob
                or (stem and stem in protected_refs_blob)
            ):
                continue
        mtime = worktree_latest_mtime(wt)
        if mtime <= 0 or mtime > cutoff:
            continue
        for build_dir in find_regenerable_build_dirs(wt):
            size_b = dir_size_bytes(build_dir)
            try:
                shutil.rmtree(build_dir)
                cleaned.append(
                    {
                        "worktree": wt.name,
                        "path": str(build_dir),
                        "reclaimed_gib": round(size_b / GIB, 2),
                    }
                )
            except OSError:
                continue
    return cleaned


def _is_worktree_clean(wt: Path) -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(wt), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and not proc.stdout.strip()


def _is_ancestor_of_origin_main(parent_repo: Path, head_sha: str) -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(parent_repo), "merge-base", "--is-ancestor", head_sha, "origin/main"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _fetch_merged_pr_head_shas(repo_slug: str, client: GiteaClient | None = None) -> set[str]:
    try:
        api = client or GiteaClient.from_env()
        pulls = api.get_json(f"/api/v1/repos/{repo_slug}/pulls?state=closed&limit=50")
    except (GiteaError, Exception):
        return set()
    if not isinstance(pulls, list):
        return set()
    shas: set[str] = set()
    for pr in pulls:
        if not isinstance(pr, dict) or not pr.get("merged"):
            continue
        sha = str((pr.get("head") or {}).get("sha") or "").strip().lower()
        if sha:
            shas.add(sha)
    return shas


def prune_merged_worktrees(
    worktree_dirs: Sequence[Path],
    active_rex_blob: str,
    active_ps_blob: str,
    *,
    min_prune_hours: float = 2.0,
    now_ts: float | None = None,
    merged_shas_fetcher: Callable[[str], set[str]] | None = None,
    fetch_origin: bool = True,
) -> list[dict[str, Any]]:
    """Safely remove clean, inactive linked worktrees verified merged into origin/main or Gitea."""
    if min_prune_hours < 0:
        return []
    now = time.time() if now_ts is None else now_ts
    cutoff = now - (min_prune_hours * 3600.0)
    fetcher = merged_shas_fetcher or _fetch_merged_pr_head_shas
    fetched_parents: set[Path] = set()
    merged_sha_cache: dict[str, set[str]] = {}
    pruned: list[dict[str, Any]] = []

    for wt_root in worktree_dirs:
        if not wt_root.is_dir():
            continue
        for wt in sorted(wt_root.iterdir()):
            if not wt.is_dir() or wt.is_symlink():
                continue
            if wt.name in active_rex_blob or str(wt) in active_rex_blob:
                continue
            if wt.name in active_ps_blob or str(wt) in active_ps_blob:
                continue
            mtime = worktree_latest_mtime(wt)
            if min_prune_hours > 0 and (mtime <= 0 or mtime > cutoff):
                continue
            parent = worktree_parent_repo(wt)
            if parent is None or wt.resolve() == parent.resolve():
                continue
            if not _is_worktree_clean(wt):
                continue
            branch, _ = worktree_git_info(wt)
            if branch in {"main", "master"}:
                continue
            head_sha = worktree_head_sha(wt)
            if not head_sha:
                continue

            if fetch_origin and parent not in fetched_parents:
                fetched_parents.add(parent)
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(
                        ["git", "-C", str(parent), "fetch", "--prune", "origin", "main"],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )

            reason = ""
            if _is_ancestor_of_origin_main(parent, head_sha):
                reason = "ancestor-of-origin/main"
            else:
                slug = repo_origin_slug(parent)
                if slug:
                    if slug not in merged_sha_cache:
                        merged_sha_cache[slug] = {s.lower() for s in fetcher(slug)}
                    if head_sha.lower() in merged_sha_cache[slug]:
                        reason = "merged-pr-head-sha"
            if not reason:
                continue

            size_b = dir_size_bytes(wt)
            try:
                rm_proc = subprocess.run(
                    ["git", "-C", str(parent), "worktree", "remove", str(wt)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if rm_proc.returncode != 0:
                continue
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    ["git", "-C", str(parent), "worktree", "prune"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if branch not in {"HEAD", "main", "master", "?"}:
                    subprocess.run(
                        ["git", "-C", str(parent), "branch", "-D", branch],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
            pruned.append(
                {
                    "worktree": wt.name,
                    "repo": parent.name,
                    "path": str(wt),
                    "branch": branch,
                    "head_sha": head_sha[:12],
                    "reason": reason,
                    "reclaimed_gib": round(size_b / GIB, 2),
                }
            )
    return pruned


def _discover_workspace_checkouts(ws: Path) -> list[Path]:
    """Return git checkouts at ws, ws/checkout, or depth-1 subdirectories (e.g. ws/feed-me)."""
    candidates: list[Path] = [ws, ws / "checkout"]
    try:
        for child in sorted(ws.iterdir()):
            if child.is_dir() and not child.is_symlink() and not child.name.startswith("."):
                candidates.append(child)
    except OSError:
        pass
    checkouts: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        if not cand.is_dir() or cand.is_symlink() or not (cand / ".git").exists():
            continue
        resolved = cand.resolve()
        if resolved not in seen:
            seen.add(resolved)
            checkouts.append(cand)
    return checkouts


_DERIVED_DATA_CACHE_DIRS = frozenset(
    {
        "CompilationCache.noindex",
        "ModuleCache.noindex",
        "SDKStatCaches.noindex",
        "SDKExplicitPrecompiledModules",
    }
)


def _derived_data_latest_mtime(entry: Path) -> float:
    try:
        latest = entry.stat().st_mtime
    except OSError:
        return 0.0
    try:
        children = list(entry.iterdir())
    except OSError:
        return latest
    for child in children:
        try:
            mt = child.stat().st_mtime
        except OSError:
            continue
        if mt > latest:
            latest = mt
    return latest


def clean_stale_derived_data(
    derived_data_dir: Path,
    max_days: float,
    active_ps_blob: str,
    *,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Remove stale inactive Xcode DerivedData project directories older than max_days."""
    if max_days <= 0 or not derived_data_dir.is_dir():
        return []
    now = time.time() if now_ts is None else now_ts
    cutoff = now - (max_days * 86400.0)
    xcode_busy = "xcodebuild" in active_ps_blob
    cleaned: list[dict[str, Any]] = []
    for entry in sorted(derived_data_dir.iterdir()):
        if not entry.is_dir() or entry.is_symlink() or entry.name in _DERIVED_DATA_CACHE_DIRS:
            continue
        if entry.name in active_ps_blob or str(entry) in active_ps_blob:
            continue
        proj_stem = entry.name.rsplit("-", 1)[0] if "-" in entry.name else entry.name
        if xcode_busy and proj_stem and proj_stem in active_ps_blob:
            continue
        mtime = _derived_data_latest_mtime(entry)
        if mtime <= 0 or mtime > cutoff:
            continue
        size_b = dir_size_bytes(entry)
        try:
            shutil.rmtree(entry)
        except OSError:
            continue
        cleaned.append(
            {
                "name": entry.name,
                "path": str(entry),
                "reclaimed_gib": round(size_b / GIB, 2),
            }
        )
    return cleaned


def clean_merged_dirty_worktree_targets(
    worktree_dirs: Sequence[Path],
    active_rex_blob: str,
    active_ps_blob: str,
    *,
    min_prune_hours: float = 2.0,
    now_ts: float | None = None,
    merged_shas_fetcher: Callable[[str], set[str]] | None = None,
    fetch_origin: bool = True,
    task_statuses: Mapping[tuple[str, str], str] | None = None,
) -> list[dict[str, Any]]:
    """Reclaim regenerable build dirs from merged/terminal worktrees even when dirty proof files remain."""
    if min_prune_hours < 0:
        return []
    now = time.time() if now_ts is None else now_ts
    cutoff = now - (min_prune_hours * 3600.0)
    fetcher = merged_shas_fetcher or _fetch_merged_pr_head_shas
    fetched_parents: set[Path] = set()
    merged_sha_cache: dict[str, set[str]] = {}
    cleaned: list[dict[str, Any]] = []

    statuses_by_id: dict[str, set[str]] = {}
    for (_board, tid), status in (task_statuses or {}).items():
        statuses_by_id.setdefault(tid, set()).add(status)

    for wt_root in worktree_dirs:
        if not wt_root.is_dir():
            continue
        for wt in sorted(wt_root.iterdir()):
            if not wt.is_dir() or wt.is_symlink():
                continue
            if wt.name in active_rex_blob or str(wt) in active_rex_blob:
                continue
            if wt.name in active_ps_blob or str(wt) in active_ps_blob:
                continue
            mtime = worktree_latest_mtime(wt)
            if min_prune_hours > 0 and (mtime <= 0 or mtime > cutoff):
                continue
            parent = worktree_parent_repo(wt)
            if parent is None or wt.resolve() == parent.resolve():
                continue
            branch, _ = worktree_git_info(wt)
            if branch in {"main", "master"}:
                continue

            reason = ""
            card_states = statuses_by_id.get(wt.name)
            if card_states and card_states <= {"done", "archived"}:
                reason = "terminal-card"
            else:
                head_sha = worktree_head_sha(wt)
                if head_sha:
                    if fetch_origin and parent not in fetched_parents:
                        fetched_parents.add(parent)
                        with contextlib.suppress(OSError, subprocess.SubprocessError):
                            subprocess.run(
                                ["git", "-C", str(parent), "fetch", "--prune", "origin", "main"],
                                capture_output=True,
                                text=True,
                                timeout=30,
                                check=False,
                            )
                    if _is_ancestor_of_origin_main(parent, head_sha):
                        reason = "ancestor-of-origin/main"
                    else:
                        slug = repo_origin_slug(parent)
                        if slug:
                            if slug not in merged_sha_cache:
                                merged_sha_cache[slug] = {s.lower() for s in fetcher(slug)}
                            if head_sha.lower() in merged_sha_cache[slug]:
                                reason = "merged-pr-head-sha"
            if not reason:
                continue

            for build_dir in find_regenerable_build_dirs(wt):
                size_b = dir_size_bytes(build_dir)
                try:
                    shutil.rmtree(build_dir)
                except OSError:
                    continue
                cleaned.append(
                    {
                        "worktree": wt.name,
                        "path": str(build_dir),
                        "reclaimed_gib": round(size_b / GIB, 2),
                        "reason": reason,
                    }
                )
    return cleaned


def _discover_kanban_workspace_roots(state_root: Path) -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    default_ws = state_root / "kanban" / "workspaces"
    if default_ws.is_dir():
        roots.append(("default", default_ws))
    boards_dir = state_root / "kanban" / "boards"
    if boards_dir.is_dir():
        for board in sorted(boards_dir.iterdir()):
            ws_dir = board / "workspaces"
            if board.is_dir() and ws_dir.is_dir():
                roots.append((board.name, ws_dir))
    return roots


def _checkout_is_safe_to_remove(
    checkout: Path,
    *,
    merged_shas_fetcher: Callable[[str], set[str]],
    merged_sha_cache: dict[str, set[str]],
    fetched_parents: set[Path],
    fetch_origin: bool,
) -> tuple[bool, Path | None]:
    """Return ``(safe, linked_parent_repo)`` for a git checkout inside a Kanban workspace."""
    if not (checkout / ".git").exists():
        return True, None
    parent = worktree_parent_repo(checkout)
    if not _is_worktree_clean(checkout):
        return False, parent
    head_sha = worktree_head_sha(checkout)
    if not head_sha:
        return False, parent
    ref_repo = parent if parent is not None else checkout
    if fetch_origin and ref_repo not in fetched_parents:
        fetched_parents.add(ref_repo)
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["git", "-C", str(ref_repo), "fetch", "--prune", "origin", "main"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
    if _is_ancestor_of_origin_main(ref_repo, head_sha):
        return True, parent
    slug = repo_origin_slug(ref_repo)
    if slug:
        if slug not in merged_sha_cache:
            merged_sha_cache[slug] = {s.lower() for s in merged_shas_fetcher(slug)}
        if head_sha.lower() in merged_sha_cache[slug]:
            return True, parent
    return False, parent


def clean_orphaned_cache_worktree_dirs(
    cache_dir: Path,
    active_rex_blob: str,
    active_ps_blob: str,
    *,
    min_prune_hours: float = 2.0,
    now_ts: float | None = None,
    task_statuses: Mapping[tuple[str, str], str] | None = None,
) -> list[dict[str, Any]]:
    """Remove orphaned per-task dirs under ~/.cache/*-worktrees/ once their Kanban card is terminal or absent."""
    if min_prune_hours < 0 or not cache_dir.is_dir():
        return []
    now = time.time() if now_ts is None else now_ts
    cutoff = now - (min_prune_hours * 3600.0)
    statuses_by_id: dict[str, set[str]] = {}
    for (_board, tid), status in (task_statuses or {}).items():
        statuses_by_id.setdefault(tid, set()).add(status)

    cleaned: list[dict[str, Any]] = []
    for parent in sorted(cache_dir.glob("*-worktrees")):
        if not parent.is_dir() or parent.is_symlink():
            continue
        for entry in sorted(parent.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            tid = extract_task_id(entry.name)
            if not tid:
                continue
            if (
                entry.name in active_rex_blob
                or str(entry) in active_rex_blob
                or tid in active_rex_blob
                or entry.name in active_ps_blob
                or str(entry) in active_ps_blob
                or tid in active_ps_blob
            ):
                continue
            card_states = statuses_by_id.get(tid)
            if card_states and (card_states & PROTECTED_CARD_STATUSES):
                continue
            if card_states and not (card_states <= {"done", "archived"}):
                continue
            mtime = worktree_latest_mtime(entry)
            if min_prune_hours > 0 and (mtime <= 0 or mtime > cutoff):
                continue
            size_b = dir_size_bytes(entry)
            try:
                shutil.rmtree(entry)
            except OSError:
                continue
            cleaned.append(
                {
                    "cache_group": parent.name,
                    "entry": entry.name,
                    "path": str(entry),
                    "reason": "terminal-card" if card_states else "orphaned-card",
                    "reclaimed_gib": round(size_b / GIB, 2),
                }
            )
    return cleaned


def _looks_like_custom_dd_name(name: str) -> bool:
    lower = name.lower()
    return (
        "derived-data" in lower
        or "deriveddata" in lower
        or "-derived-" in lower
        or lower.endswith(("-dd", "-derived"))
        or "-dd-" in lower
    )


def _resolve_temp_task_id(name: str, known_task_ids: AbstractSet[str]) -> str | None:
    """Resolve a Kanban task ID from a temp dir name, including compact forms like `gsc-t00a7`."""
    tid = extract_task_id(name)
    if tid is not None:
        return tid
    match = _COMPACT_TASK_HEX_RE.search(name)
    if match is None or not known_task_ids:
        return None
    prefix = f"t_{match.group(1)}"
    matches = [cand for cand in known_task_ids if cand.startswith(prefix)]
    return matches[0] if len(matches) == 1 else None


def _is_xcode_products_dir(path: Path) -> bool:
    if not path.is_dir() or path.is_symlink():
        return False
    try:
        for child in path.iterdir():
            if child.name.startswith(("Debug-", "Release-")) or child.name.endswith((".xctestrun", ".app")):
                return True
    except OSError:
        return False
    return False


def _collect_temp_proof_build_dirs(
    root: Path,
    parent_tid: str | None,
    *,
    dd_candidates: list[tuple[Path, str | None, str | None, bool]],
    target_candidates: list[tuple[Path, str | None, str | None]],
) -> None:
    """Collect regenerable DerivedData, Cargo targets, products, and xcresults under a proof dir."""

    def _walk(node: Path, depth: int) -> None:
        if depth > 3:
            return
        try:
            children = sorted(node.iterdir())
        except OSError:
            return
        for entry in children:
            if not entry.is_dir() or entry.is_symlink() or entry.name.startswith("."):
                continue
            rel_label = f"{root.name}/{entry.relative_to(root).as_posix()}"
            if is_xcode_derived_data_dir(entry):
                dd_candidates.append((entry, parent_tid, rel_label, False))
                continue
            if (is_target_dir_name(entry.name) or entry.name.startswith("cargo-")) and is_cargo_target_dir(
                entry
            ):
                target_candidates.append((entry, parent_tid, rel_label))
                continue
            if entry.name == "xcresults" or entry.name.endswith(".xcresult"):
                dd_candidates.append((entry, parent_tid, rel_label, True))
                continue
            if (entry.name == "products" or entry.name.startswith("products-")) and _is_xcode_products_dir(
                entry
            ):
                dd_candidates.append((entry, parent_tid, rel_label, True))
                continue
            if depth < 3:
                _walk(entry, depth + 1)

    _walk(root, 1)


def clean_external_cache_dirs(
    *,
    cache_root: Path | None,
    library_caches_dir: Path | None,
    temp_dirs: Sequence[Path],
    auto_clean_days: float,
    min_prune_hours: float,
    active_rex_blob: str,
    active_ps_blob: str,
    task_statuses: Mapping[tuple[str, str], str] | None = None,
    now_ts: float | None = None,
    current_uid: int | None = None,
    emergency: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Reclaim stale external worktree caches and custom Xcode DerivedData dirs."""
    now = time.time() if now_ts is None else now_ts
    uid = os.geteuid() if current_uid is None else current_uid
    statuses_by_id: dict[str, set[str]] = {}
    for (_board, tid), status in (task_statuses or {}).items():
        statuses_by_id.setdefault(tid, set()).add(status)
    xcode_busy = "xcodebuild" in active_ps_blob
    cargo_busy = _has_active_cargo(active_ps_blob)
    cleaned_targets: list[dict[str, Any]] = []
    cleaned_dd: list[dict[str, Any]] = []
    seen: set[Path] = set()

    def _is_busy_or_protected(entry: Path, stem: str, task_id: str | None) -> bool:
        tokens = [entry.name, str(entry)]
        if stem:
            tokens.append(stem)
        if task_id:
            tokens.append(task_id)
        if any(tok in active_rex_blob or tok in active_ps_blob for tok in tokens):
            return True
        if not emergency and task_id:
            card_states = statuses_by_id.get(task_id)
            if card_states and (card_states & PROTECTED_CARD_STATUSES):
                return True
        return False

    def _is_due(mtime: float, task_id: str | None) -> bool:
        if mtime <= 0:
            return False
        card_states = statuses_by_id.get(task_id) if task_id else None
        if card_states and card_states <= {"done", "archived"} and min_prune_hours >= 0:
            return mtime <= (now - min_prune_hours * 3600.0)
        return auto_clean_days > 0 and mtime <= (now - auto_clean_days * 86400.0)

    def _try_remove(entry: Path, *, kind: str, label: str) -> None:
        resolved = entry.resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        size_b = dir_size_bytes(entry)
        try:
            shutil.rmtree(entry)
        except OSError:
            return
        if kind == "target":
            cleaned_targets.append(
                {"worktree": label, "path": str(entry), "reclaimed_gib": round(size_b / GIB, 2)}
            )
        else:
            cleaned_dd.append({"name": label, "path": str(entry), "reclaimed_gib": round(size_b / GIB, 2)})

    # 1) External worktree caches under ~/.cache/*-worktrees and top-level ~/.cache/*-target dirs.
    if cache_root is not None and cache_root.is_dir():
        for bucket in sorted(cache_root.iterdir()):
            if not bucket.is_dir() or bucket.is_symlink():
                continue
            if bucket.name.endswith("-worktrees"):
                for entry in sorted(bucket.iterdir()):
                    if not entry.is_dir() or entry.is_symlink():
                        continue
                    is_tgt = is_target_dir_name(entry.name) and is_cargo_target_dir(entry)
                    is_dd = (
                        (not is_tgt)
                        and _looks_like_custom_dd_name(entry.name)
                        and is_xcode_derived_data_dir(entry)
                    )
                    if not is_tgt and not is_dd:
                        continue
                    stem = target_dir_owner_stem(entry.name)
                    task_id = extract_task_id(entry.name)
                    if _is_busy_or_protected(entry, stem, task_id):
                        continue
                    if _is_due(_derived_data_latest_mtime(entry), task_id):
                        _try_remove(
                            entry,
                            kind="target" if is_tgt else "derived_data",
                            label=f"{bucket.name}/{entry.name}",
                        )
            elif (
                bucket.name not in {"cargo-targets", "sccache"}
                and is_target_dir_name(bucket.name)
                and is_cargo_target_dir(bucket)
            ):
                stem = target_dir_owner_stem(bucket.name)
                task_id = extract_task_id(bucket.name)
                if _is_busy_or_protected(bucket, stem, task_id):
                    continue
                if task_id is None and cargo_busy:
                    continue
                if _is_due(_derived_data_latest_mtime(bucket), task_id):
                    _try_remove(bucket, kind="target", label=bucket.name)

    # 2) Custom DerivedData and build dirs owned by this user in $TMPDIR, /tmp, ~/Library/Caches, ~/.cache.
    known_task_ids = set(statuses_by_id.keys())
    dd_candidates: list[tuple[Path, str | None, str | None, bool]] = []
    target_candidates: list[tuple[Path, str | None, str | None]] = []
    temp_terminal_candidates: list[tuple[Path, str]] = []
    seen_roots: set[Path] = set()
    temp_resolved = {r.resolve() for r in temp_dirs if r is not None and r.is_dir()}
    for root in (*temp_dirs, library_caches_dir, cache_root):
        if root is None or not root.is_dir():
            continue
        resolved_root = root.resolve()
        if resolved_root in seen_roots:
            continue
        seen_roots.add(resolved_root)
        try:
            children = sorted(root.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or child.is_symlink():
                continue
            if _looks_like_custom_dd_name(child.name):
                dd_candidates.append((child, _resolve_temp_task_id(child.name, known_task_ids), None, False))
            elif root == cache_root and not child.name.endswith("-worktrees"):
                nested = child / "derived-data"
                if nested.is_dir() and not nested.is_symlink():
                    dd_candidates.append((nested, None, f"{child.name}/{nested.name}", False))
            elif resolved_root in temp_resolved:
                resolved_tid = _resolve_temp_task_id(child.name, known_task_ids)
                if child.name.startswith("kanban-proof-"):
                    _collect_temp_proof_build_dirs(
                        child,
                        resolved_tid,
                        dd_candidates=dd_candidates,
                        target_candidates=target_candidates,
                    )
                elif (is_target_dir_name(child.name) or "-target-" in child.name) and is_cargo_target_dir(
                    child
                ):
                    target_candidates.append((child, resolved_tid, child.name))
                elif resolved_tid is not None:
                    card_states = statuses_by_id.get(resolved_tid)
                    if card_states and card_states <= {"done", "archived"}:
                        temp_terminal_candidates.append((child, resolved_tid))
                    else:
                        _collect_temp_proof_build_dirs(
                            child,
                            resolved_tid,
                            dd_candidates=dd_candidates,
                            target_candidates=target_candidates,
                        )
                elif child.name.startswith(("kanban-build-", "kanban-work-")):
                    _collect_temp_proof_build_dirs(
                        child,
                        None,
                        dd_candidates=dd_candidates,
                        target_candidates=target_candidates,
                    )
                elif child.name.endswith("-work"):
                    try:
                        if child.stat().st_uid != uid:
                            continue
                        grandchildren = sorted(child.iterdir())
                    except OSError:
                        continue
                    for grand in grandchildren:
                        if not grand.is_dir() or grand.is_symlink() or grand.name.startswith("."):
                            continue
                        rel_label = f"{child.name}/{grand.name}"
                        if is_xcode_derived_data_dir(grand):
                            dd_candidates.append((grand, None, rel_label, False))
                        elif is_target_dir_name(grand.name) and is_cargo_target_dir(grand):
                            target_candidates.append((grand, None, rel_label))

    for entry, task_id in temp_terminal_candidates:
        try:
            st = entry.stat()
        except OSError:
            continue
        if st.st_uid != uid:
            continue
        stem = target_dir_owner_stem(entry.name)
        if _is_busy_or_protected(entry, stem, task_id):
            continue
        if _is_due(_derived_data_latest_mtime(entry), task_id):
            _try_remove(entry, kind="target", label=entry.name)

    for entry, inherited_tid, custom_label, preverified in dd_candidates:
        try:
            st = entry.stat()
        except OSError:
            continue
        if st.st_uid != uid or (not preverified and not is_xcode_derived_data_dir(entry)):
            continue
        stem = target_dir_owner_stem(entry.name)
        task_id = _resolve_temp_task_id(entry.name, known_task_ids) or inherited_tid
        if _is_busy_or_protected(entry, stem, task_id):
            continue
        if task_id is None and xcode_busy:
            continue
        if _is_due(_derived_data_latest_mtime(entry), task_id):
            label = custom_label or (
                f"{entry.parent.name}/{entry.name}" if entry.name == "derived-data" else entry.name
            )
            _try_remove(entry, kind="derived_data", label=label)

    for entry, inherited_tid, custom_label in target_candidates:
        try:
            st = entry.stat()
        except OSError:
            continue
        if st.st_uid != uid or not is_cargo_target_dir(entry):
            continue
        stem = target_dir_owner_stem(entry.name)
        task_id = _resolve_temp_task_id(entry.name, known_task_ids) or inherited_tid
        if _is_busy_or_protected(entry, stem, task_id):
            continue
        if task_id is None and cargo_busy:
            continue
        if _is_due(_derived_data_latest_mtime(entry), task_id):
            _try_remove(entry, kind="target", label=custom_label or entry.name)

    return cleaned_targets, cleaned_dd


def clean_idle_main_repo_targets(
    repos_dir: Path,
    auto_clean_days: float,
    active_ps_blob: str,
    *,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Remove stale Cargo target/ dirs inside main repo checkouts when Cargo is idle."""
    if auto_clean_days <= 0 or not repos_dir.is_dir():
        return []
    if _has_active_cargo(active_ps_blob):
        return []
    now = time.time() if now_ts is None else now_ts
    cutoff = now - (auto_clean_days * 86400.0)
    cleaned: list[dict[str, Any]] = []
    for repo in sorted(repos_dir.iterdir()):
        if not repo.is_dir() or repo.is_symlink() or not (repo / ".git").exists():
            continue
        tgt = repo / "target"
        if not tgt.is_dir() or tgt.is_symlink() or not is_cargo_target_dir(tgt):
            continue
        if str(tgt) in active_ps_blob:
            continue
        mtime = _derived_data_latest_mtime(tgt)
        if mtime <= 0 or mtime > cutoff:
            continue
        size_b = dir_size_bytes(tgt)
        try:
            shutil.rmtree(tgt)
        except OSError:
            continue
        cleaned.append(
            {
                "worktree": f"repos/{repo.name}/target",
                "path": str(tgt),
                "reclaimed_gib": round(size_b / GIB, 2),
            }
        )
    return cleaned


def _has_unscoped_cargo_build(active_ps_blob: str, targets_root: Path) -> bool:
    """Return True when a non-CI cargo/rustc process may be using targets_root without naming a subdir."""
    root_prefix = f"{targets_root}/"
    for line in active_ps_blob.splitlines():
        if not _CARGO_PROC_RE.search(line):
            continue
        if "/gitea-runner/" in line and str(targets_root) not in line:
            continue
        if root_prefix in line:
            continue
        return True
    return False


def _cargo_target_eviction_priority(name: str, task_id: str | None, is_terminal: bool) -> int:
    if is_terminal:
        return 0
    if task_id is not None or re.search(r"-[0-9a-f]{7,}$", name):
        return 1
    return 2


def _default_temp_dirs() -> tuple[Path, ...]:
    dirs: list[Path] = [Path(tempfile.gettempdir()), Path("/tmp")]
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["getconf", "DARWIN_USER_TEMP_DIR"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            raw = proc.stdout.strip() if proc.returncode == 0 else ""
            if raw:
                dirs.insert(0, Path(raw))
        except (OSError, subprocess.SubprocessError):
            pass
    unique: list[Path] = []
    seen: set[Path] = set()
    for d in dirs:
        if d.is_dir():
            resolved = d.resolve()
            if resolved not in seen:
                seen.add(resolved)
                unique.append(d)
    return tuple(unique)


def clean_shared_cargo_targets(
    targets_root: Path,
    active_rex_blob: str,
    active_ps_blob: str,
    *,
    auto_clean_days: float = 1.0,
    shared_stale_days: float = 2.0,
    min_prune_hours: float = 2.0,
    terminal_prune_hours: float | None = None,
    max_total_gib: float = 35.0,
    task_statuses: Mapping[tuple[str, str], str] | None = None,
    now_ts: float | None = None,
    emergency: bool = False,
    shed_scheduled_build: bool = False,
) -> list[dict[str, Any]]:
    """Bound ~/.cache/cargo-targets/ by pruning incremental caches, stale dirs, and overflow."""
    if not targets_root.is_dir():
        return []
    now = time.time() if now_ts is None else now_ts
    cargo_busy = _has_unscoped_cargo_build(active_ps_blob, targets_root)
    effective_terminal_hours = (
        terminal_prune_hours
        if terminal_prune_hours is not None
        else (
            0.0
            if emergency
            else (min(min_prune_hours, 1.0 / 6.0) if min_prune_hours > 0 else min_prune_hours)
        )
    )
    statuses_by_id: dict[str, set[str]] = {}
    for (_board, tid), status in (task_statuses or {}).items():
        statuses_by_id.setdefault(tid, set()).add(status)

    cleaned: list[dict[str, Any]] = []
    remaining: list[tuple[int, float, int, Path, str | None]] = []

    def _is_entry_cargo_busy(entry: Path, task_id: str | None) -> bool:
        entry_str = str(entry)
        if task_id is not None:
            tokens = (entry.name, entry_str, task_id)
            return any(tok in active_rex_blob or tok in active_ps_blob for tok in tokens)
        if cargo_busy:
            return True
        # Shared repo targets are only cargo-busy when an active cargo/rustc process references them.
        for line in active_ps_blob.splitlines():
            if not _CARGO_PROC_RE.search(line):
                continue
            if "/gitea-runner/" in line and entry_str not in line:
                continue
            if entry_str in line or entry.name in line:
                return True
        return False

    def _is_entry_remove_busy(entry: Path, task_id: str | None) -> bool:
        # Keep the target root intact when a live binary runs from it, while still shedding build caches.
        return str(entry) in active_ps_blob or _is_entry_cargo_busy(entry, task_id)

    for entry in sorted(targets_root.iterdir()):
        if not entry.is_dir() or entry.is_symlink():
            continue
        task_id = extract_task_id(entry.name)
        entry_cargo_busy = _is_entry_cargo_busy(entry, task_id) or (task_id is None and cargo_busy)
        entry_remove_busy = _is_entry_remove_busy(entry, task_id) or entry_cargo_busy
        # Snapshot mtime BEFORE pruning incremental/, which otherwise touches debug/release mtime to now.
        mtime = _derived_data_latest_mtime(entry)
        card_states = statuses_by_id.get(task_id) if task_id else None
        is_terminal = bool(task_id is not None and card_states and card_states <= {"done", "archived"})
        is_protected = bool(not emergency and card_states and (card_states & PROTECTED_CARD_STATUSES))
        prio = _cargo_target_eviction_priority(entry.name, task_id, is_terminal)

        if not entry_remove_busy and not is_protected:
            stale = False
            if is_terminal and effective_terminal_hours >= 0:
                stale = effective_terminal_hours == 0 or (
                    mtime > 0 and mtime <= (now - effective_terminal_hours * 3600.0)
                )
            elif task_id is not None and auto_clean_days > 0:
                stale = mtime > 0 and mtime <= (now - auto_clean_days * 86400.0)
            elif task_id is None and shared_stale_days > 0:
                stale = mtime > 0 and mtime <= (now - shared_stale_days * 86400.0)

            if stale:
                size_b = dir_size_bytes(entry)
                try:
                    shutil.rmtree(entry)
                except OSError:
                    remaining.append((prio, mtime, size_b, entry, task_id))
                    continue
                cleaned.append(
                    {
                        "worktree": f"cargo-targets/{entry.name}",
                        "path": str(entry),
                        "reclaimed_gib": round(size_b / GIB, 2),
                    }
                )
                continue

        if not entry_cargo_busy:
            for profile in ("debug", "release"):
                inc = entry / profile / "incremental"
                if inc.is_dir() and not inc.is_symlink():
                    inc_size = dir_size_bytes(inc)
                    try:
                        shutil.rmtree(inc)
                    except OSError:
                        continue
                    cleaned.append(
                        {
                            "worktree": f"cargo-targets/{entry.name}/{profile}/incremental",
                            "path": str(inc),
                            "reclaimed_gib": round(inc_size / GIB, 2),
                        }
                    )

        size_b = dir_size_bytes(entry)
        remaining.append((prio, mtime, size_b, entry, task_id))

    if max_total_gib >= 0:
        cap_b = int(max_total_gib * GIB)
        total_b = sum(sz for _, _, sz, _, _ in remaining)
        # First shed oversized debug/release build dirs before evicting entire shared target dirs.
        if total_b > cap_b:
            updated_remaining: list[tuple[int, float, int, Path, str | None]] = []
            for prio, mtime, sz, entry, task_id in sorted(remaining, key=lambda item: (item[0], item[1])):
                cur_sz = sz
                if total_b > cap_b and not (
                    _is_entry_cargo_busy(entry, task_id) or (task_id is None and cargo_busy)
                ):
                    card_states = statuses_by_id.get(task_id) if task_id else None
                    build_protected = (
                        PROTECTED_CARD_STATUSES - {"scheduled"}
                        if shed_scheduled_build
                        else PROTECTED_CARD_STATUSES
                    )
                    if emergency or not (card_states and (card_states & build_protected)):
                        for profile in ("debug", "release"):
                            if total_b <= cap_b:
                                break
                            bdir = entry / profile / "build"
                            if bdir.is_dir() and not bdir.is_symlink():
                                bsz = dir_size_bytes(bdir)
                                try:
                                    shutil.rmtree(bdir)
                                except OSError:
                                    continue
                                total_b = max(0, total_b - bsz)
                                cur_sz = max(0, cur_sz - bsz)
                                cleaned.append(
                                    {
                                        "worktree": f"cargo-targets/{entry.name}/{profile}/build",
                                        "path": str(bdir),
                                        "reclaimed_gib": round(bsz / GIB, 2),
                                    }
                                )
                updated_remaining.append((prio, mtime, cur_sz, entry, task_id))
            remaining = updated_remaining

        for _prio, _mtime, sz, entry, task_id in sorted(remaining, key=lambda item: (item[0], item[1])):
            if total_b <= cap_b:
                break
            if _is_entry_remove_busy(entry, task_id) or (task_id is None and cargo_busy):
                continue
            card_states = statuses_by_id.get(task_id) if task_id else None
            if not emergency and card_states and (card_states & PROTECTED_CARD_STATUSES):
                continue
            try:
                shutil.rmtree(entry)
            except OSError:
                continue
            total_b = max(0, total_b - sz)
            cleaned.append(
                {
                    "worktree": f"cargo-targets/{entry.name}",
                    "path": str(entry),
                    "reclaimed_gib": round(sz / GIB, 2),
                }
            )

    return cleaned


def shutdown_idle_simulators(
    active_ps_blob: str,
    *,
    platform: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[dict[str, str]]:
    """Shut down orphaned booted CoreSimulators on macOS when no Apple build or test process is running."""
    if (platform or sys.platform) != "darwin":
        return []
    low_ps = active_ps_blob.lower()
    if any(tok in low_ps for tok in _SIM_BUSY_TOKENS):
        return []
    run = runner or subprocess.run
    try:
        listed = run(
            ["xcrun", "simctl", "list", "devices", "booted", "-j"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if listed.returncode != 0 or not listed.stdout.strip():
        return []
    try:
        payload = json.loads(listed.stdout)
    except json.JSONDecodeError:
        return []
    devices_map = payload.get("devices") if isinstance(payload, dict) else None
    if not isinstance(devices_map, dict):
        return []

    shut_down: list[dict[str, str]] = []
    for runtime, devs in sorted(devices_map.items()):
        if not isinstance(devs, list):
            continue
        for dev in devs:
            if not isinstance(dev, dict) or str(dev.get("state") or "") != "Booted":
                continue
            udid = str(dev.get("udid") or "").strip()
            name = str(dev.get("name") or udid).strip()
            if not udid:
                continue
            try:
                res = run(
                    ["xcrun", "simctl", "shutdown", udid],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if res.returncode == 0:
                shut_down.append({"udid": udid, "name": name, "runtime": str(runtime)})
    return shut_down


def delete_terminal_task_simulators(
    devices_dir: Path,
    active_ps_blob: str,
    task_statuses: Mapping[tuple[str, str], str] | None = None,
    *,
    platform: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[dict[str, Any]]:
    """Delete Shutdown per-task simulators whose Kanban card is done or archived."""
    if (platform or sys.platform) != "darwin" or not task_statuses:
        return []
    statuses_by_id: dict[str, set[str]] = {}
    for (_board, tid), status in task_statuses.items():
        statuses_by_id.setdefault(tid, set()).add(status)
    known_task_ids = set(statuses_by_id.keys())
    run = runner or subprocess.run
    try:
        listed = run(
            ["xcrun", "simctl", "list", "devices", "-j"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if listed.returncode != 0 or not listed.stdout.strip():
        return []
    try:
        payload = json.loads(listed.stdout)
    except json.JSONDecodeError:
        return []
    devices_map = payload.get("devices") if isinstance(payload, dict) else None
    if not isinstance(devices_map, dict):
        return []

    low_ps = active_ps_blob.lower()
    deleted: list[dict[str, Any]] = []
    for devs in devices_map.values():
        if not isinstance(devs, list):
            continue
        for dev in devs:
            if not isinstance(dev, dict) or str(dev.get("state") or "") != "Shutdown":
                continue
            udid = str(dev.get("udid") or "").strip()
            name = str(dev.get("name") or "").strip()
            if not udid or not name:
                continue
            tid = _resolve_temp_task_id(name, known_task_ids)
            if tid is None:
                continue
            card_states = statuses_by_id.get(tid)
            if not (card_states and card_states <= {"done", "archived"}):
                continue
            if udid.lower() in low_ps or tid.lower() in low_ps or name.lower() in low_ps:
                continue
            size_b = dir_size_bytes(devices_dir / udid) if devices_dir.is_dir() else 0
            try:
                res = run(
                    ["xcrun", "simctl", "delete", udid],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if res.returncode == 0:
                deleted.append(
                    {
                        "udid": udid,
                        "name": name,
                        "task_id": tid,
                        "reclaimed_gib": round(size_b / GIB, 2),
                    }
                )
    return deleted


def _list_shutdown_simulator_udids(
    run: Callable[..., subprocess.CompletedProcess[str]],
) -> set[str] | None:
    try:
        listed = run(
            ["xcrun", "simctl", "list", "devices", "-j"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if listed.returncode != 0 or not listed.stdout.strip():
        return None
    try:
        payload = json.loads(listed.stdout)
    except json.JSONDecodeError:
        return None
    devices_map = payload.get("devices") if isinstance(payload, dict) else None
    if not isinstance(devices_map, dict):
        return None
    shutdown: set[str] = set()
    for devs in devices_map.values():
        if not isinstance(devs, list):
            continue
        for dev in devs:
            if isinstance(dev, dict) and str(dev.get("state") or "") == "Shutdown":
                udid = str(dev.get("udid") or "").strip()
                if udid:
                    shutdown.add(udid)
    return shutdown


def erase_bloated_idle_simulators(
    devices_dir: Path,
    active_ps_blob: str,
    *,
    max_device_gib: float = 2.0,
    platform: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[dict[str, Any]]:
    """Erase idle CoreSimulator devices larger than max_device_gib on macOS."""
    if (platform or sys.platform) != "darwin" or max_device_gib <= 0 or not devices_dir.is_dir():
        return []
    run = runner or subprocess.run
    busy_lines = [
        line for line in active_ps_blob.splitlines() if any(tok in line.lower() for tok in _SIM_BUSY_TOKENS)
    ]
    shutdown_only_udids: set[str] | None = None
    if busy_lines:
        # Allow erasing confirmed Shutdown simulators when every active Apple build targets explicit UDIDs.
        if not all(_SIM_UDID_RE.search(line) for line in busy_lines):
            return []
        shutdown_only_udids = _list_shutdown_simulator_udids(run)
        if not shutdown_only_udids:
            return []
    low_ps = active_ps_blob.lower()
    threshold_b = int(max_device_gib * GIB)
    erased: list[dict[str, Any]] = []
    for dev_dir in sorted(devices_dir.iterdir()):
        if not dev_dir.is_dir() or dev_dir.is_symlink():
            continue
        udid = dev_dir.name
        if udid.lower() in low_ps:
            continue
        if shutdown_only_udids is not None and udid not in shutdown_only_udids:
            continue
        size_b = dir_size_bytes(dev_dir)
        if size_b < threshold_b:
            continue
        try:
            res = run(
                ["xcrun", "simctl", "erase", udid],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if res.returncode == 0:
            after_b = dir_size_bytes(dev_dir)
            reclaimed_b = max(0, size_b - after_b) if after_b < size_b else size_b
            erased.append({"udid": udid, "reclaimed_gib": round(reclaimed_b / GIB, 2)})
    if erased:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            run(
                ["xcrun", "simctl", "delete", "unavailable"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
    return erased


def clean_kanban_workspaces(
    state_root: Path,
    auto_clean_days: float,
    min_prune_hours: float,
    active_rex_blob: str,
    active_ps_blob: str,
    *,
    now_ts: float | None = None,
    merged_shas_fetcher: Callable[[str], set[str]] | None = None,
    fetch_origin: bool = True,
    emergency: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float]:
    """Clean Kanban workspace build dirs and remove safe terminal/orphaned workspaces."""
    roots = _discover_kanban_workspace_roots(state_root)
    if not roots:
        return [], [], 0.0
    now = time.time() if now_ts is None else now_ts
    target_cutoff = now - (auto_clean_days * 86400.0)
    prune_cutoff = now - (min_prune_hours * 3600.0)
    statuses = query_all_kanban_task_statuses(state_root)
    fetcher = merged_shas_fetcher or _fetch_merged_pr_head_shas
    merged_sha_cache: dict[str, set[str]] = {}
    fetched_parents: set[Path] = set()

    cleaned_targets: list[dict[str, Any]] = []
    pruned_workspaces: list[dict[str, Any]] = []
    remaining_bytes = 0

    for board_name, ws_root in roots:
        for ws in sorted(ws_root.iterdir()):
            if not ws.is_dir() or ws.is_symlink():
                continue
            if ws.name in active_rex_blob or str(ws) in active_rex_blob:
                remaining_bytes += dir_size_bytes(ws)
                continue
            if ws.name in active_ps_blob or str(ws) in active_ps_blob:
                remaining_bytes += dir_size_bytes(ws)
                continue
            status = statuses.get((board_name, ws.name))
            mtime = worktree_latest_mtime(ws)
            is_terminal = status in {"done", "archived"} or status is None
            if (
                is_terminal
                and min_prune_hours >= 0
                and (min_prune_hours == 0 or (mtime > 0 and mtime <= prune_cutoff))
            ):
                checkouts = _discover_workspace_checkouts(ws)
                safe = True
                linked_checkouts: list[tuple[Path, Path]] = []
                for checkout in checkouts:
                    ok, parent = _checkout_is_safe_to_remove(
                        checkout,
                        merged_shas_fetcher=fetcher,
                        merged_sha_cache=merged_sha_cache,
                        fetched_parents=fetched_parents,
                        fetch_origin=fetch_origin,
                    )
                    if not ok:
                        safe = False
                        break
                    if parent is not None:
                        linked_checkouts.append((parent, checkout))
                if safe:
                    size_b = dir_size_bytes(ws)
                    removed_ok = True
                    for parent, checkout in linked_checkouts:
                        try:
                            rm_proc = subprocess.run(
                                ["git", "-C", str(parent), "worktree", "remove", str(checkout)],
                                capture_output=True,
                                text=True,
                                timeout=30,
                                check=False,
                            )
                        except (OSError, subprocess.SubprocessError):
                            removed_ok = False
                            break
                        if rm_proc.returncode != 0:
                            removed_ok = False
                            break
                        with contextlib.suppress(OSError, subprocess.SubprocessError):
                            subprocess.run(
                                ["git", "-C", str(parent), "worktree", "prune"],
                                capture_output=True,
                                text=True,
                                timeout=15,
                                check=False,
                            )
                    if removed_ok:
                        if ws.exists():
                            try:
                                shutil.rmtree(ws)
                            except OSError:
                                removed_ok = False
                        if removed_ok:
                            pruned_workspaces.append(
                                {
                                    "board": board_name,
                                    "workspace": ws.name,
                                    "status": status or "orphaned",
                                    "path": str(ws),
                                    "reclaimed_gib": round(size_b / GIB, 2),
                                }
                            )
                            continue
            is_protected = status in PROTECTED_CARD_STATUSES and not emergency
            clean_due = not is_protected and (
                (auto_clean_days > 0 and mtime > 0 and mtime <= target_cutoff)
                or (
                    is_terminal
                    and min_prune_hours >= 0
                    and (min_prune_hours == 0 or (mtime > 0 and mtime <= prune_cutoff))
                )
            )
            if clean_due:
                for build_dir in find_regenerable_build_dirs(ws):
                    size_b = dir_size_bytes(build_dir)
                    try:
                        shutil.rmtree(build_dir)
                        cleaned_targets.append(
                            {
                                "worktree": f"kanban/{board_name}/{ws.name}",
                                "path": str(build_dir),
                                "reclaimed_gib": round(size_b / GIB, 2),
                            }
                        )
                    except OSError:
                        continue
            remaining_bytes += dir_size_bytes(ws)

    return cleaned_targets, pruned_workspaces, round(remaining_bytes / GIB, 2)


def inspect_local_host(
    host_label: str,
    disk_path: Path,
    worktrees_dir: Path,
    extra_dirs: dict[str, Path],
    *,
    extra_worktree_dirs: Sequence[Path] = (),
    repos_dir: Path | None = None,
    state_root: Path | None = None,
    cache_dir: Path | None = None,
    library_caches_dir: Path | None = None,
    temp_dirs: Sequence[Path] = (),
    current_uid: int | None = None,
    auto_clean_days: float = 1.0,
    prune_merged_hours: float = 2.0,
    pressure_clean_pct: float = 70.0,
    pressure_clean_hours: float = 2.0,
    emergency_clean_pct: float = 82.0,
    derived_data_dir: Path | None = None,
    derived_data_max_days: float = 2.0,
    cargo_targets_max_gib: float = 35.0,
    simulator_devices_dir: Path | None = None,
    simulator_max_device_gib: float = 2.0,
    shutdown_simulators: bool = True,
    simctl_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    now_ts: float | None = None,
    merged_shas_fetcher: Callable[[str], set[str]] | None = None,
    fetch_origin: bool = True,
) -> dict[str, Any]:
    now = time.time() if now_ts is None else now_ts
    uid = os.geteuid() if current_uid is None else current_uid
    active_rex = active_sessions_blob(None)
    all_ps = _active_processes_blob()
    active_ps = _filter_ps_blob_for_uid(all_ps, uid)

    pre_usage = disk_usage_snapshot(disk_path)
    emergency = pre_usage.used_pct >= emergency_clean_pct
    effective_clean_days = (
        min(auto_clean_days, pressure_clean_hours / 24.0)
        if auto_clean_days > 0 and pressure_clean_hours > 0 and pre_usage.used_pct >= pressure_clean_pct
        else auto_clean_days
    )
    effective_dd_days = (
        min(derived_data_max_days, effective_clean_days)
        if derived_data_max_days > 0 and effective_clean_days > 0 and pre_usage.used_pct >= pressure_clean_pct
        else derived_data_max_days
    )
    effective_ct_max_gib = (
        0.0
        if emergency
        else (
            cargo_targets_max_gib / 2.0 if pre_usage.used_pct >= pressure_clean_pct else cargo_targets_max_gib
        )
    )

    seen_dirs: set[Path] = set()
    all_wt_dirs: list[Path] = []
    for cand in (worktrees_dir, *extra_worktree_dirs):
        if cand.is_dir():
            resolved = cand.resolve()
            if resolved not in seen_dirs:
                seen_dirs.add(resolved)
                all_wt_dirs.append(cand)

    pruned = prune_merged_worktrees(
        all_wt_dirs,
        active_rex,
        active_ps,
        min_prune_hours=prune_merged_hours,
        now_ts=now,
        merged_shas_fetcher=merged_shas_fetcher,
        fetch_origin=fetch_origin,
    )

    task_statuses = query_all_kanban_task_statuses(state_root) if state_root is not None else {}
    protected_ids, protected_refs_blob = _collect_protected_worktree_refs(state_root, task_statuses)
    cleaned: list[dict[str, Any]] = clean_merged_dirty_worktree_targets(
        all_wt_dirs,
        active_rex,
        active_ps,
        min_prune_hours=prune_merged_hours,
        now_ts=now,
        merged_shas_fetcher=merged_shas_fetcher,
        fetch_origin=fetch_origin,
        task_statuses=task_statuses,
    )
    for wt_dir in all_wt_dirs:
        cleaned.extend(
            clean_idle_worktree_targets(
                wt_dir,
                effective_clean_days,
                active_rex,
                active_ps,
                now_ts=now,
                protected_task_ids=protected_ids,
                protected_refs_blob=protected_refs_blob,
                emergency=emergency,
            )
        )

    pruned_kanban: list[dict[str, Any]] = []
    kanban_ws_gib = 0.0
    if state_root is not None:
        kb_cleaned, pruned_kanban, kanban_ws_gib = clean_kanban_workspaces(
            state_root,
            effective_clean_days,
            prune_merged_hours,
            active_rex,
            active_ps,
            now_ts=now,
            merged_shas_fetcher=merged_shas_fetcher,
            fetch_origin=fetch_origin,
            emergency=emergency,
        )
        cleaned.extend(kb_cleaned)

    cleaned_cache_worktrees = (
        clean_orphaned_cache_worktree_dirs(
            cache_dir,
            active_rex,
            active_ps,
            min_prune_hours=prune_merged_hours,
            now_ts=now,
            task_statuses=task_statuses,
        )
        if cache_dir is not None
        else []
    )

    cleaned_derived_data = (
        clean_stale_derived_data(
            derived_data_dir,
            effective_dd_days,
            active_ps,
            now_ts=now,
        )
        if derived_data_dir is not None
        else []
    )
    ext_targets, ext_dd = clean_external_cache_dirs(
        cache_root=cache_dir,
        library_caches_dir=library_caches_dir,
        temp_dirs=temp_dirs,
        auto_clean_days=effective_clean_days,
        min_prune_hours=prune_merged_hours,
        active_rex_blob=active_rex,
        active_ps_blob=active_ps,
        task_statuses=task_statuses,
        now_ts=now,
        current_uid=current_uid,
        emergency=emergency,
    )
    cleaned.extend(ext_targets)
    cleaned_derived_data.extend(ext_dd)
    if repos_dir is not None:
        cleaned.extend(
            clean_idle_main_repo_targets(
                repos_dir,
                effective_clean_days,
                active_ps,
                now_ts=now,
            )
        )
    if cache_dir is not None:
        cleaned.extend(
            clean_shared_cargo_targets(
                cache_dir / "cargo-targets",
                active_rex,
                active_ps,
                auto_clean_days=effective_clean_days,
                min_prune_hours=prune_merged_hours,
                terminal_prune_hours=0.0 if pre_usage.used_pct >= pressure_clean_pct else None,
                max_total_gib=effective_ct_max_gib,
                task_statuses=task_statuses,
                now_ts=now,
                emergency=emergency,
                shed_scheduled_build=pre_usage.used_pct >= pressure_clean_pct,
            )
        )

    stopped_simulators = (
        shutdown_idle_simulators(active_ps, runner=simctl_runner) if shutdown_simulators else []
    )
    deleted_simulators = (
        delete_terminal_task_simulators(
            simulator_devices_dir,
            active_ps,
            task_statuses,
            runner=simctl_runner,
        )
        if shutdown_simulators and simulator_devices_dir is not None
        else []
    )
    erased_simulators = (
        erase_bloated_idle_simulators(
            simulator_devices_dir,
            active_ps,
            max_device_gib=simulator_max_device_gib,
            runner=simctl_runner,
        )
        if shutdown_simulators and simulator_devices_dir is not None
        else []
    )

    usage = disk_usage_snapshot(disk_path)
    worktrees: list[dict[str, Any]] = []
    wt_total_b = 0
    for wt_dir in all_wt_dirs:
        for wt in sorted(wt_dir.iterdir()):
            if not wt.is_dir():
                continue
            sz = dir_size_bytes(wt)
            wt_total_b += sz
            age_d = round((now - worktree_latest_mtime(wt)) / 86400.0, 1)
            branch, dirty = worktree_git_info(wt)
            label = wt.name if wt_dir == worktrees_dir else f"{wt_dir.parent.name}/{wt.name}"
            worktrees.append(
                {
                    "name": label,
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
        "kanban_workspaces_gib": kanban_ws_gib,
        "extras_gib": extras,
        "cleaned_targets": cleaned,
        "cleaned_cache_worktrees": cleaned_cache_worktrees,
        "cleaned_derived_data": cleaned_derived_data,
        "shutdown_simulators": stopped_simulators,
        "deleted_simulators": deleted_simulators,
        "erased_simulators": erased_simulators,
        "pruned_worktrees": pruned,
        "pruned_kanban_workspaces": pruned_kanban,
        **_remote_disk_probe._collect_load_metrics(all_ps),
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
    auto_clean_days: float = 1.0,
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
    warn_kanban_gib: float = 15.0,
    growth_warn_gib: float = 30.0,
    warn_load_factor: float = 1.5,
) -> str:
    prev_state, _ = load_json_state(state_path)
    prev_used = (prev_state or {}).get("used_gib") or {}

    alerts: list[str] = []
    severity = "OK"
    next_used: dict[str, float] = dict(prev_used)

    for rep in reports:
        host = rep.get("host", "unknown")
        if rep.get("error"):
            alerts.append(f"- **{host}**: probe error: {rep['error']}")
            if severity == "OK":
                severity = "WARN"
            continue
        used_pct = float(rep.get("used_pct", 0.0))
        used_gib = float(rep.get("used_gib", 0.0))
        avail_gib = float(rep.get("avail_gib", 0.0))
        wt_gib = float(rep.get("worktrees_gib", 0.0))
        kanban_gib = float(rep.get("kanban_workspaces_gib", 0.0))
        next_used[host] = used_gib

        reclaimed_host = sum(float(c.get("reclaimed_gib", 0.0)) for c in rep.get("cleaned_targets") or [])
        cleaned_cache_wt = rep.get("cleaned_cache_worktrees") or []
        cleaned_cache_wt_gib = sum(float(c.get("reclaimed_gib", 0.0)) for c in cleaned_cache_wt)
        cleaned_dd = rep.get("cleaned_derived_data") or []
        cleaned_dd_gib = sum(float(d.get("reclaimed_gib", 0.0)) for d in cleaned_dd)
        stopped_sims = rep.get("shutdown_simulators") or []
        deleted_sims = rep.get("deleted_simulators") or []
        deleted_sims_gib = sum(float(s.get("reclaimed_gib", 0.0)) for s in deleted_sims)
        erased_sims = rep.get("erased_simulators") or []
        erased_sims_gib = sum(float(s.get("reclaimed_gib", 0.0)) for s in erased_sims)
        pruned_host = rep.get("pruned_worktrees") or []
        pruned_gib = sum(float(p.get("reclaimed_gib", 0.0)) for p in pruned_host)
        pruned_kb = rep.get("pruned_kanban_workspaces") or []
        pruned_kb_gib = sum(float(p.get("reclaimed_gib", 0.0)) for p in pruned_kb)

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

        if kanban_gib >= warn_kanban_gib:
            if severity == "OK":
                severity = "WARN"
            host_flags.append(f"kanban_workspaces={kanban_gib} GiB (>= {warn_kanban_gib} GiB)")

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

        if cleaned_cache_wt_gib >= 1.0:
            if severity == "OK":
                severity = "CLEANED"
            host_flags.append(
                f"auto-reclaimed {round(cleaned_cache_wt_gib, 1)} GiB from orphaned cache worktree dir(s)"
            )

        if cleaned_dd_gib >= 1.0:
            if severity == "OK":
                severity = "CLEANED"
            host_flags.append(
                f"auto-pruned {len(cleaned_dd)} stale Xcode DerivedData dir(s) ({round(cleaned_dd_gib, 1)} GiB)"
            )

        if stopped_sims:
            if severity == "OK":
                severity = "CLEANED"
            host_flags.append(f"shut down {len(stopped_sims)} idle CoreSimulator(s)")

        if deleted_sims:
            if severity == "OK":
                severity = "CLEANED"
            host_flags.append(
                f"deleted {len(deleted_sims)} terminal task CoreSimulator(s) ({round(deleted_sims_gib, 1)} GiB)"
            )

        if erased_sims:
            if severity == "OK":
                severity = "CLEANED"
            host_flags.append(
                f"erased {len(erased_sims)} bloated CoreSimulator(s) ({round(erased_sims_gib, 1)} GiB)"
            )

        if pruned_gib >= 1.0:
            if severity == "OK":
                severity = "CLEANED"
            host_flags.append(
                f"auto-pruned {len(pruned_host)} clean merged worktree(s) ({round(pruned_gib, 1)} GiB)"
            )

        if pruned_kb_gib >= 1.0:
            if severity == "OK":
                severity = "CLEANED"
            host_flags.append(
                f"auto-pruned {len(pruned_kb)} terminal/orphaned Kanban workspace(s) ({round(pruned_kb_gib, 1)} GiB)"
            )

        cpu_count = int(rep.get("cpu_count") or 0)
        load_5m = float(rep.get("load_5m") or 0.0)
        ci_jobs = int(rep.get("ci_jobs") or 0)
        build_procs = int(rep.get("build_procs") or 0)
        if cpu_count > 0 and load_5m > cpu_count * warn_load_factor:
            if severity == "OK":
                severity = "WARN"
            host_flags.append(
                f"high load ({load_5m:.1f} 5m on {cpu_count} CPUs, ci_jobs={ci_jobs}, build_procs={build_procs})"
            )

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
        if rep.get("pruned_worktrees"):
            items = ", ".join(
                f"`{p['repo']}/{p['worktree']}` ({p['reclaimed_gib']} GiB, {p['reason']})"
                for p in rep["pruned_worktrees"]
            )
            lines.append(f"- Auto-pruned clean merged worktrees: {items}")
        if rep.get("pruned_kanban_workspaces"):
            items = ", ".join(
                f"`{p['board']}/{p['workspace']}` ({p['reclaimed_gib']} GiB, {p['status']})"
                for p in rep["pruned_kanban_workspaces"]
            )
            lines.append(f"- Auto-pruned Kanban workspaces: {items}")
        if rep.get("cleaned_targets"):
            items = ", ".join(f"`{c['worktree']}` ({c['reclaimed_gib']} GiB)" for c in rep["cleaned_targets"])
            lines.append(f"- Auto-cleaned idle `target/` dirs: {items}")
        if rep.get("cleaned_cache_worktrees"):
            items = ", ".join(
                f"`{c['cache_group']}/{c['entry']}` ({c['reclaimed_gib']} GiB, {c['reason']})"
                for c in rep["cleaned_cache_worktrees"]
            )
            lines.append(f"- Auto-cleaned orphaned cache worktree dirs: {items}")
        if rep.get("cleaned_derived_data"):
            items = ", ".join(
                f"`{d['name']}` ({d['reclaimed_gib']} GiB)" for d in rep["cleaned_derived_data"]
            )
            lines.append(f"- Auto-pruned stale Xcode `DerivedData`: {items}")
        if rep.get("shutdown_simulators"):
            items = ", ".join(f"`{s['name']}`" for s in rep["shutdown_simulators"])
            lines.append(f"- Shut down idle CoreSimulators: {items}")
        if rep.get("deleted_simulators"):
            items = ", ".join(f"`{s['name']}` ({s['reclaimed_gib']} GiB)" for s in rep["deleted_simulators"])
            lines.append(f"- Deleted terminal task CoreSimulators: {items}")
        if rep.get("erased_simulators"):
            items = ", ".join(f"`{s['udid']}` ({s['reclaimed_gib']} GiB)" for s in rep["erased_simulators"])
            lines.append(f"- Erased bloated idle CoreSimulators: {items}")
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
        if int(rep.get("cpu_count") or 0) > 0:
            lines.append(
                f"- Load: {rep.get('load_1m', 0.0)}/{rep.get('load_5m', 0.0)}/{rep.get('load_15m', 0.0)} "
                f"on {rep['cpu_count']} CPUs (ci_jobs={rep.get('ci_jobs', 0)}, build_procs={rep.get('build_procs', 0)})"
            )
        lines.append("")
    return "\n".join(lines).strip()


def _format_sweep_summary(rep: dict[str, Any], *, now_ts: float | None = None) -> str:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now_ts is None else now_ts))
    reclaimed = sum(
        float(item.get("reclaimed_gib", 0.0))
        for key in (
            "cleaned_targets",
            "cleaned_cache_worktrees",
            "cleaned_derived_data",
            "erased_simulators",
            "deleted_simulators",
            "pruned_worktrees",
            "pruned_kanban_workspaces",
        )
        for item in (rep.get(key) or [])
    )
    return (
        f"{ts} sweep host={rep.get('host', 'local')} used={rep.get('used_pct', 0.0)}% "
        f"avail={rep.get('avail_gib', 0.0)}GiB reclaimed={round(reclaimed, 2)}GiB "
        f"targets={len(rep.get('cleaned_targets') or [])} dd={len(rep.get('cleaned_derived_data') or [])} "
        f"sims_erased={len(rep.get('erased_simulators') or [])} "
        f"sims_deleted={len(rep.get('deleted_simulators') or [])} "
        f"worktrees={len(rep.get('pruned_worktrees') or [])} "
        f"kanban={len(rep.get('pruned_kanban_workspaces') or [])}"
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="worker-disk-watch",
        description="Monitor coordinator and remote Rex worker disk space and clean idle Cargo target/ dirs.",
    )
    parser.add_argument(
        "--sweep-only",
        action="store_true",
        help="Run local cleanup only without probing remote hosts or updating alert state.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    auto_clean_days = env_float("HERMES_AUTO_CLEAN_TARGET_DAYS", 1.0)
    remote_auto_clean_days = env_float("HERMES_REMOTE_AUTO_CLEAN_TARGET_DAYS", 3.0)
    prune_merged_hours = env_float("HERMES_PRUNE_MERGED_WORKTREE_HOURS", 2.0)
    pressure_clean_pct = env_float("HERMES_DISK_PRESSURE_CLEAN_PCT", 70.0)
    pressure_clean_hours = env_float("HERMES_PRESSURE_CLEAN_TARGET_HOURS", 2.0)
    emergency_clean_pct = env_float("HERMES_DISK_EMERGENCY_CLEAN_PCT", 82.0)
    derived_data_max_days = env_float("HERMES_DERIVED_DATA_MAX_DAYS", 2.0)
    cargo_targets_max_gib = env_float("HERMES_CARGO_TARGETS_MAX_GIB", 35.0)
    simulator_max_device_gib = env_float("HERMES_SIMULATOR_MAX_DEVICE_GIB", 2.0)
    cache_dir = paths.user_home / ".cache"
    derived_data_dir = paths.user_home / "Library" / "Developer" / "Xcode" / "DerivedData"
    simulator_devices_dir = paths.user_home / "Library" / "Developer" / "CoreSimulator" / "Devices"
    local_wt_dirs = discover_local_worktree_dirs(paths.user_home / "repos", paths.worktrees_dir)
    extra_wt_dirs = [d for d in local_wt_dirs if d.resolve() != paths.worktrees_dir.resolve()]

    local_report = inspect_local_host(
        host_label="pp-ms1",
        disk_path=Path("/"),
        worktrees_dir=paths.worktrees_dir,
        extra_dirs={
            "colima": paths.user_home / ".colima",
            "cargo": paths.user_home / ".cargo",
            "cache": cache_dir,
            "cargo_targets": cache_dir / "cargo-targets",
            "sccache": cache_dir / "sccache",
            "derived_data": derived_data_dir,
            "simulators": simulator_devices_dir,
        },
        extra_worktree_dirs=extra_wt_dirs,
        repos_dir=paths.user_home / "repos",
        state_root=paths.state_root,
        cache_dir=cache_dir,
        library_caches_dir=paths.user_home / "Library" / "Caches",
        temp_dirs=_default_temp_dirs(),
        auto_clean_days=auto_clean_days,
        prune_merged_hours=prune_merged_hours,
        pressure_clean_pct=pressure_clean_pct,
        pressure_clean_hours=pressure_clean_hours,
        emergency_clean_pct=emergency_clean_pct,
        derived_data_dir=derived_data_dir,
        derived_data_max_days=derived_data_max_days,
        cargo_targets_max_gib=cargo_targets_max_gib,
        simulator_devices_dir=simulator_devices_dir,
        simulator_max_device_gib=simulator_max_device_gib,
    )
    if args.sweep_only:
        print(_format_sweep_summary(local_report))
        return 0

    reports = [local_report]
    for host in discover_remote_hosts():
        reports.append(
            inspect_remote_rex_host(
                host.host_id,
                host.server,
                host.worktree_root,
                auto_clean_days=remote_auto_clean_days,
            )
        )

    out = evaluate_and_format(
        reports,
        paths.state_file("worker-disk-watch.json"),
        warn_pct=env_float("HERMES_DISK_WARN_PCT", 70.0),
        urgent_pct=env_float("HERMES_DISK_URGENT_PCT", 85.0),
        min_avail_gib=env_float("HERMES_DISK_MIN_AVAIL_GIB", 150.0),
        warn_worktrees_gib=env_float("HERMES_WORKTREES_WARN_GIB", 40.0),
        warn_kanban_gib=env_float("HERMES_KANBAN_WORKSPACES_WARN_GIB", 15.0),
        growth_warn_gib=env_float("HERMES_DISK_GROWTH_WARN_GIB", 30.0),
        warn_load_factor=env_float("HERMES_WORKER_LOAD_FACTOR", 1.5),
    )
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
