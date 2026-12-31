"""Standalone stdlib-only remote disk probe executed on remote Rex worker hosts."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

GIB = 1024**3
MARKER = "__DISK_JSON__"
_IGNORED_MTIME_DIRS = frozenset({"node_modules", ".build", "DerivedData"})
_CI_RUNNER_RE = re.compile(r"\b(?:act_runner|gitea-runner)\b")
_BUILD_PROC_RE = re.compile(r"\b(?:cargo|rustc|swiftc|xcodebuild|vitest|pytest)\b")
_CARGO_PROC_RE = re.compile(r"(?:^|[\s/])(?:cargo|rustc)(?=$|\s)")
_TASK_ID_RE = re.compile(r"(?:^|[^A-Za-z0-9])(t_[0-9a-f]{6,12})(?:[^A-Za-z0-9]|$)")
_UID_LINE_RE = re.compile(r"^uid=(\d+)\s+(.*)$")


def _filter_ps_blob_for_uid(ps_blob: str, uid: int) -> str:
    kept: list[str] = []
    for line in ps_blob.splitlines():
        match = _UID_LINE_RE.match(line)
        if match is not None:
            if int(match.group(1)) == uid:
                kept.append(match.group(2))
        else:
            kept.append(line)
    return "\n".join(kept)


def _collect_load_metrics(active_ps_blob: str) -> dict[str, Any]:
    try:
        l1, l5, l15 = os.getloadavg()
    except (OSError, AttributeError):
        l1 = l5 = l15 = 0.0
    cpu_count = os.cpu_count() or 1
    ci_jobs = 0
    build_procs = 0
    for line in active_ps_blob.splitlines():
        if _CI_RUNNER_RE.search(line):
            ci_jobs += 1
        if _BUILD_PROC_RE.search(line):
            build_procs += 1
    return {
        "load_1m": round(float(l1), 2),
        "load_5m": round(float(l5), 2),
        "load_15m": round(float(l15), 2),
        "cpu_count": int(cpu_count),
        "ci_jobs": ci_jobs,
        "build_procs": build_procs,
    }


def _is_target_dir_name(name: str) -> bool:
    return name in {"target", "cargo-target"} or name.startswith("target-") or name.endswith("-target")


def _target_owner_stem(name: str) -> str:
    for suffix in ("-probe-target", "-target"):
        if name.endswith(suffix):
            stem = name[: -len(suffix)]
            return stem if stem else ""
    return ""


def _du_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        proc = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True, check=False)
    except (OSError, subprocess.SubprocessError):
        return 0
    if proc.returncode == 0 and proc.stdout.strip():
        return int(proc.stdout.split()[0]) * 1024
    return 0


def _worktree_latest_mtime(wt: Path) -> float:
    try:
        latest = wt.stat().st_mtime
    except OSError:
        return 0.0
    try:
        for entry in wt.iterdir():
            if entry.name in _IGNORED_MTIME_DIRS or _is_target_dir_name(entry.name):
                continue
            try:
                mt = entry.stat().st_mtime
                if mt > latest:
                    latest = mt
            except OSError:
                continue
    except OSError:
        pass
    return latest


def _is_cargo_target(target_dir: Path) -> bool:
    return target_dir.is_dir() and (
        (target_dir / "CACHEDIR.TAG").is_file()
        or (target_dir / "debug").is_dir()
        or (target_dir / "release").is_dir()
    )


def _find_cargo_targets(wt: Path) -> list[Path]:
    if _is_target_dir_name(wt.name) and _is_cargo_target(wt):
        return [wt]
    found: list[Path] = []
    try:
        children = sorted(wt.iterdir())
    except OSError:
        children = []
    for child in children:
        if not child.is_dir() or child.is_symlink() or child.name.startswith("."):
            continue
        if _is_target_dir_name(child.name) and _is_cargo_target(child):
            found.append(child)
            continue
        try:
            grandchildren = sorted(child.iterdir())
        except OSError:
            grandchildren = []
        for grand in grandchildren:
            if (
                grand.is_dir()
                and not grand.is_symlink()
                and not grand.name.startswith(".")
                and _is_target_dir_name(grand.name)
                and _is_cargo_target(grand)
            ):
                found.append(grand)
    return found


def _worktree_parent(wt: Path) -> Path | None:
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
    gdir = (wt / lines[0]).resolve() if not Path(lines[0]).is_absolute() else Path(lines[0]).resolve()
    cdir = (wt / lines[1]).resolve() if not Path(lines[1]).is_absolute() else Path(lines[1]).resolve()
    return None if gdir == cdir else cdir.parent


def _try_prune_merged(wt: Path, fetched_parents: set[Path], *, fetch_origin: bool) -> dict[str, Any] | None:
    parent = _worktree_parent(wt)
    if parent is None or wt.resolve() == parent.resolve():
        return None
    try:
        st = subprocess.run(
            ["git", "-C", str(wt), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if st.returncode != 0 or st.stdout.strip():
            return None
        br_p = subprocess.run(
            ["git", "-C", str(wt), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        branch = br_p.stdout.strip() if br_p.returncode == 0 else "?"
        if branch in {"main", "master"}:
            return None
        sha_p = subprocess.run(
            ["git", "-C", str(wt), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        head_sha = sha_p.stdout.strip() if sha_p.returncode == 0 else ""
        if len(head_sha) < 7:
            return None
        if fetch_origin and parent not in fetched_parents:
            fetched_parents.add(parent)
            subprocess.run(
                ["git", "-C", str(parent), "fetch", "--prune", "origin", "main"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        anc = subprocess.run(
            ["git", "-C", str(parent), "merge-base", "--is-ancestor", head_sha, "origin/main"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if anc.returncode != 0:
            return None
        size_b = _du_bytes(wt)
        rm = subprocess.run(
            ["git", "-C", str(parent), "worktree", "remove", str(wt)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if rm.returncode != 0:
            return None
        subprocess.run(
            ["git", "-C", str(parent), "worktree", "prune"], capture_output=True, timeout=15, check=False
        )
        if branch not in {"HEAD", "main", "master", "?"}:
            subprocess.run(
                ["git", "-C", str(parent), "branch", "-D", branch],
                capture_output=True,
                timeout=10,
                check=False,
            )
        return {
            "worktree": wt.name,
            "repo": parent.name,
            "branch": branch,
            "head_sha": head_sha[:12],
            "reason": "ancestor-of-origin/main",
            "reclaimed_gib": round(size_b / GIB, 2),
        }
    except (OSError, subprocess.SubprocessError):
        return None


def _has_unscoped_cargo_build(active_ps_blob: str, targets_root: Path) -> bool:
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


def _prune_shared_cargo_targets(
    targets_root: Path,
    *,
    max_total_gib: float,
    active_rex_blob: str,
    active_ps_blob: str,
    now: float,
    stale_days: float = 2.0,
) -> list[dict[str, Any]]:
    if not targets_root.is_dir():
        return []
    cargo_busy = _has_unscoped_cargo_build(active_ps_blob, targets_root)
    cleaned: list[dict[str, Any]] = []
    entries: list[tuple[int, float, int, Path, bool]] = []
    for entry in sorted(targets_root.iterdir()):
        if not entry.is_dir() or entry.is_symlink():
            continue
        entry_str = str(entry)
        exec_busy = entry_str in active_ps_blob
        tid_match = _TASK_ID_RE.search(entry.name)
        if tid_match is not None:
            tid = tid_match.group(1)
            if any(tok in active_rex_blob or tok in active_ps_blob for tok in (entry.name, entry_str, tid)):
                continue
        elif any(
            _CARGO_PROC_RE.search(line)
            and not ("/gitea-runner/" in line and entry_str not in line)
            and (entry_str in line or entry.name in line)
            for line in active_ps_blob.splitlines()
        ):
            continue
        mtime = _worktree_latest_mtime(entry)
        if (
            not cargo_busy
            and not exec_busy
            and stale_days > 0
            and mtime > 0
            and mtime <= (now - stale_days * 86400.0)
        ):
            size_b = _du_bytes(entry)
            shutil.rmtree(entry, ignore_errors=True)
            cleaned.append(
                {
                    "worktree": f"cargo-targets/{entry.name}",
                    "path": str(entry),
                    "reclaimed_gib": round(size_b / GIB, 2),
                }
            )
            continue
        if not cargo_busy:
            for inc in (entry / "debug" / "incremental", entry / "release" / "incremental"):
                if inc.is_dir() and not inc.is_symlink():
                    sz = _du_bytes(inc)
                    shutil.rmtree(inc, ignore_errors=True)
                    if sz > 0:
                        cleaned.append(
                            {
                                "worktree": f"cargo-targets/{entry.name}/{inc.parent.name}/incremental",
                                "path": str(inc),
                                "reclaimed_gib": round(sz / GIB, 2),
                            }
                        )
        size_b = _du_bytes(entry)
        prio = 1 if re.search(r"(?:-t_[0-9a-f]{8}|-[0-9a-f]{7,})$", entry.name) else 2
        entries.append((prio, mtime, size_b, entry, exec_busy))

    if not cargo_busy and max_total_gib >= 0:
        cap_b = int(max_total_gib * GIB)
        total_b = sum(sz for _, _, sz, _, _ in entries)
        if total_b > cap_b:
            updated: list[tuple[int, float, int, Path, bool]] = []
            for prio, mtime, sz, entry, exec_busy in sorted(entries, key=lambda item: (item[0], item[1])):
                cur_sz = sz
                for bdir in (entry / "debug" / "build", entry / "release" / "build"):
                    if total_b <= cap_b:
                        break
                    if bdir.is_dir() and not bdir.is_symlink():
                        bsz = _du_bytes(bdir)
                        shutil.rmtree(bdir, ignore_errors=True)
                        total_b = max(0, total_b - bsz)
                        cur_sz = max(0, cur_sz - bsz)
                        if bsz > 0:
                            cleaned.append(
                                {
                                    "worktree": f"cargo-targets/{entry.name}/{bdir.parent.name}/build",
                                    "path": str(bdir),
                                    "reclaimed_gib": round(bsz / GIB, 2),
                                }
                            )
                updated.append((prio, mtime, cur_sz, entry, exec_busy))
            entries = updated
        for _prio, _mtime, sz, entry, exec_busy in sorted(entries, key=lambda item: (item[0], item[1])):
            if total_b <= cap_b:
                break
            if exec_busy:
                continue
            shutil.rmtree(entry, ignore_errors=True)
            total_b = max(0, total_b - sz)
            cleaned.append(
                {
                    "worktree": f"cargo-targets/{entry.name}",
                    "path": str(entry),
                    "reclaimed_gib": round(sz / GIB, 2),
                }
            )
    return cleaned


def run_probe(
    *,
    host_id: str,
    worktree_root: str,
    auto_clean_days: float,
    active_rex_blob: str = "",
    active_ps_blob: str | None = None,
    disk_path: str = "/",
    extra_dirs: dict[str, str] | None = None,
    prune_merged_hours: float = 2.0,
    cargo_targets_dir: str | None = None,
    cargo_targets_max_gib: float = 50.0,
    fetch_origin: bool = True,
    now_ts: float | None = None,
) -> dict[str, Any]:
    wt_root = Path(worktree_root)
    now = time.time() if now_ts is None else now_ts
    cleaned: list[dict[str, Any]] = []
    pruned: list[dict[str, Any]] = []
    ps_ok = active_ps_blob is not None
    all_ps_blob = active_ps_blob or ""
    if active_ps_blob is None:
        try:
            ps_proc = subprocess.run(["ps", "-eo", "uid=,args="], capture_output=True, text=True, check=False)
            if ps_proc.returncode == 0:
                lines: list[str] = []
                for raw in ps_proc.stdout.splitlines():
                    stripped = raw.strip()
                    if not stripped:
                        continue
                    parts = stripped.split(None, 1)
                    if len(parts) == 2 and parts[0].isdigit():
                        lines.append(f"uid={parts[0]} {parts[1]}")
                    else:
                        lines.append(stripped)
                all_ps_blob = "\n".join(lines)
                active_ps_blob = _filter_ps_blob_for_uid(all_ps_blob, os.geteuid())
                ps_ok = True
        except (OSError, subprocess.SubprocessError):
            ps_ok = False
    else:
        active_ps_blob = _filter_ps_blob_for_uid(all_ps_blob, os.geteuid())

    if wt_root.is_dir() and ps_ok and active_ps_blob is not None:
        cutoff = now - auto_clean_days * 86400.0
        prune_cutoff = now - prune_merged_hours * 3600.0
        fetched_parents: set[Path] = set()
        for wt in sorted(wt_root.iterdir()):
            if not wt.is_dir() or wt.is_symlink():
                continue
            stem = _target_owner_stem(wt.name)
            if wt.name in active_rex_blob or str(wt) in active_rex_blob:
                continue
            if wt.name in active_ps_blob or str(wt) in active_ps_blob:
                continue
            if stem and (stem in active_rex_blob or stem in active_ps_blob):
                continue
            is_standalone_target = _is_target_dir_name(wt.name) and _is_cargo_target(wt)
            mtime = _worktree_latest_mtime(wt)
            if (
                not is_standalone_target
                and prune_merged_hours >= 0
                and (prune_merged_hours == 0 or (mtime > 0 and mtime <= prune_cutoff))
            ):
                pruned_entry = _try_prune_merged(wt, fetched_parents, fetch_origin=fetch_origin)
                if pruned_entry is not None:
                    pruned.append(pruned_entry)
                    continue
            if auto_clean_days > 0 and mtime > 0 and mtime <= cutoff:
                for target_dir in _find_cargo_targets(wt):
                    size_b = _du_bytes(target_dir)
                    shutil.rmtree(target_dir, ignore_errors=True)
                    cleaned.append(
                        {
                            "worktree": wt.name,
                            "path": str(target_dir),
                            "reclaimed_gib": round(size_b / GIB, 2),
                        }
                    )

    if ps_ok and active_ps_blob is not None:
        ct_root = Path(cargo_targets_dir) if cargo_targets_dir else (Path.home() / ".cache" / "cargo-targets")
        cleaned.extend(
            _prune_shared_cargo_targets(
                ct_root,
                max_total_gib=cargo_targets_max_gib,
                active_rex_blob=active_rex_blob,
                active_ps_blob=active_ps_blob,
                now=now,
            )
        )

    usage = shutil.disk_usage(disk_path)
    worktrees: list[dict[str, Any]] = []
    wt_total = 0
    if wt_root.is_dir():
        for wt in sorted(wt_root.iterdir()):
            if not wt.is_dir():
                continue
            sz = _du_bytes(wt)
            wt_total += sz
            worktrees.append(
                {
                    "name": wt.name,
                    "size_gib": round(sz / GIB, 2),
                    "age_days": round((now - _worktree_latest_mtime(wt)) / 86400.0, 1),
                }
            )
    worktrees.sort(key=lambda item: item["size_gib"], reverse=True)

    dirs_to_check = extra_dirs or {
        "sccache": "/var/cache/feedme-sccache",
        "cargo": str(Path.home() / ".cargo"),
        "cargo_targets": str(Path.home() / ".cache" / "cargo-targets"),
    }
    extras: dict[str, float] = {}
    for label, raw_path in dirs_to_check.items():
        path = Path(raw_path)
        if path.exists():
            extras[label] = round(_du_bytes(path) / GIB, 2)

    return {
        "host": host_id,
        "used_pct": round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0,
        "used_gib": round(usage.used / GIB, 1),
        "avail_gib": round(usage.free / GIB, 1),
        "total_gib": round(usage.total / GIB, 1),
        "worktrees_gib": round(wt_total / GIB, 2),
        "worktrees": worktrees[:10],
        "extras_gib": extras,
        "cleaned_targets": cleaned,
        "pruned_worktrees": pruned,
        **_collect_load_metrics(all_ps_blob),
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    cfg = json.loads(args[0])
    result = run_probe(
        host_id=str(cfg["host_id"]),
        worktree_root=str(cfg["worktree_root"]),
        auto_clean_days=float(cfg.get("auto_clean_days", 1.0)),
        active_rex_blob=str(cfg.get("active_rex_blob", "")),
    )
    print(MARKER + json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
