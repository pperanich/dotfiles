"""Unit tests for ops watchdog jobs (disk, hygiene, upstream releases, TLS)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_automation import _remote_disk_probe
from hermes_automation.disk import DiskUsageSnapshot
from hermes_automation.jobs import hermes_hygiene_watch as hygiene
from hermes_automation.jobs import public_tls_watch as tls_watch
from hermes_automation.jobs import upstream_releases as releases
from hermes_automation.jobs import worker_disk_watch as disk_watch


def test_clean_idle_worktree_targets_respects_all_guards(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    old = now - 10 * 86400.0
    fresh = now - 2 * 86400.0

    # Idle old worktree -> target/ removed, source preserved.
    wt_old = tmp_path / "wt-old"
    (wt_old / "target" / "debug").mkdir(parents=True)
    (wt_old / "target" / "CACHEDIR.TAG").write_text("Signature", encoding="utf-8")
    (wt_old / "src.rs").write_text("fn main() {}", encoding="utf-8")
    os.utime(wt_old / "src.rs", (old, old))
    os.utime(wt_old, (old, old))

    # Active in Rex -> kept.
    wt_rex = tmp_path / "wt-rex"
    (wt_rex / "target" / "debug").mkdir(parents=True)
    os.utime(wt_rex, (old, old))

    # Active in ps -> kept.
    wt_ps = tmp_path / "wt-ps"
    (wt_ps / "target" / "debug").mkdir(parents=True)
    os.utime(wt_ps, (old, old))

    # Fresh worktree -> kept.
    wt_fresh = tmp_path / "wt-fresh"
    (wt_fresh / "target" / "debug").mkdir(parents=True)
    os.utime(wt_fresh, (fresh, fresh))

    cleaned = disk_watch.clean_idle_worktree_targets(
        tmp_path,
        auto_clean_days=7.0,
        active_rex_blob="session wt-rex",
        active_ps_blob="cargo build --manifest-path /x/wt-ps/Cargo.toml",
        now_ts=now,
    )
    assert [c["worktree"] for c in cleaned] == ["wt-old"]
    assert not (wt_old / "target").exists()
    assert (wt_old / "src.rs").is_file()
    assert (wt_rex / "target").is_dir()
    assert (wt_ps / "target").is_dir()
    assert (wt_fresh / "target").is_dir()


def test_remote_disk_probe_module_and_standalone_exec(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    old = now - 10 * 86400.0

    wt_idle = tmp_path / "wt-idle"
    (wt_idle / "target" / "release").mkdir(parents=True)
    os.utime(wt_idle, (old, old))

    wt_busy = tmp_path / "wt-busy"
    (wt_busy / "target" / "release").mkdir(parents=True)
    os.utime(wt_busy, (old, old))

    result = _remote_disk_probe.run_probe(
        host_id="pp-wsl1",
        worktree_root=str(tmp_path),
        auto_clean_days=7.0,
        active_rex_blob="label: wt-busy",
        active_ps_blob="",
        disk_path=str(tmp_path),
        extra_dirs={"cache": str(tmp_path)},
        now_ts=now,
    )
    assert result["host"] == "pp-wsl1"
    assert [c["worktree"] for c in result["cleaned_targets"]] == ["wt-idle"]
    assert not (wt_idle / "target").exists()
    assert (wt_busy / "target").is_dir()

    # Verify the source executes standalone via `python3 -c` just as over Rex.
    src = disk_watch._load_remote_probe_source()
    cfg = json.dumps({"host_id": "pp-wsl1", "worktree_root": str(tmp_path), "auto_clean_days": 0})
    proc = subprocess.run(
        [sys.executable, "-c", src, cfg],
        capture_output=True,
        text=True,
        check=True,
    )
    marker_lines = [ln for ln in proc.stdout.splitlines() if _remote_disk_probe.MARKER in ln]
    assert len(marker_lines) == 1
    parsed = json.loads(marker_lines[0].split(_remote_disk_probe.MARKER, 1)[1])
    assert parsed["host"] == "pp-wsl1"


def test_disk_watch_evaluate_thresholds(tmp_path: Path) -> None:
    state_path = tmp_path / "disk.json"
    ok_rep = [
        {
            "host": "pp-ms1",
            "used_pct": 40.0,
            "used_gib": 370.0,
            "avail_gib": 550.0,
            "total_gib": 920.0,
            "worktrees_gib": 5.0,
            "worktrees": [],
            "extras_gib": {},
            "cleaned_targets": [],
        }
    ]
    assert disk_watch.evaluate_and_format(ok_rep, state_path) == "wakeAgent=false"

    high_wt = [dict(ok_rep[0], worktrees_gib=80.0)]
    out = disk_watch.evaluate_and_format(high_wt, state_path)
    assert "WARN" in out
    assert "worktrees=80.0 GiB" in out

    urgent = [dict(ok_rep[0], used_pct=90.0, used_gib=820.0, avail_gib=50.0)]
    out_urgent = disk_watch.evaluate_and_format(urgent, state_path)
    assert "URGENT" in out_urgent
    assert "grew +450.0 GiB" in out_urgent


def test_hermes_hygiene_watch_clean_and_alerts(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    assert (
        hygiene.run_hygiene(
            tmp_path,
            now_ts=now,
            rex_lister=lambda: [{"label": "hermes-cli", "session_id": "cli"}],
        )
        == ""
    )

    conn = sqlite3.connect(tmp_path / "kanban.db")
    try:
        conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, updated_at REAL)")
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
            ("t1", "Stuck task", "blocked", "ops", now - 30 * 3600.0),
        )
        conn.commit()
    finally:
        conn.close()

    pdir = tmp_path / "profiles" / "ops" / "pending" / "memory"
    pdir.mkdir(parents=True)
    for i in range(6):
        (pdir / f"{i}.json").write_text("{}", encoding="utf-8")

    out = hygiene.run_hygiene(
        tmp_path,
        stale_hours=24.0,
        pending_threshold=5,
        max_rex_sessions=1,
        now_ts=now,
        rex_lister=lambda: [
            {"label": "hermes-cli", "session_id": "0"},
            {"label": "worker-a", "session_id": "1"},
            {"label": "worker-b", "session_id": "2"},
        ],
    )
    assert "Stuck task" in out
    assert "6 pending" in out
    assert "Lingering Rex worker sessions (2 > 1)" in out


def test_upstream_releases_atom_and_cache_fallback(tmp_path: Path) -> None:
    atom = b"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>tag:github.com,2008:Repository/1/v1.2.3</id>
        <link rel="alternate" type="text/html" href="https://github.com/org/repo/releases/tag/v1.2.3"/>
        <title>Release v1.2.3</title>
      </entry>
    </feed>"""
    cache = tmp_path / "releases.json"
    out1 = releases.collect_releases(["org/repo"], cache, fetcher=lambda _r: atom)
    assert out1 == "org/repo: v1.2.3 — Release v1.2.3"

    def fail(_r: str) -> bytes:
        raise RuntimeError("network blip")

    assert releases.collect_releases(["org/repo"], cache, fetcher=fail) == out1


def test_public_tls_watch_parsing_and_thresholds() -> None:
    assert tls_watch.parse_host_port("example.com") == ("example.com", 443)
    assert tls_watch.parse_host_port("hs.example.com:9443") == ("hs.example.com", 9443)
    assert tls_watch.parse_host_port("[::1]:8443") == ("::1", 8443)
    with pytest.raises(ValueError):
        tls_watch.parse_host_port("example.com:99999")

    assert tls_watch.run_tls_watch(["example.com:443"], warn_days=21.0, prober=lambda _h, _p: 45.0) == ""
    warn = tls_watch.run_tls_watch(["example.com:443"], warn_days=21.0, prober=lambda _h, _p: 10.0)
    assert "expires in `10.0` days" in warn


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def test_prune_merged_worktrees_prunes_ancestor_and_squash_and_preserves_dirty_active_unmerged(
    tmp_path: Path,
) -> None:
    now = 2_000_000_000.0
    old = now - 5 * 3600.0
    fresh = now - 600.0

    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)

    repos_dir = tmp_path / "repos"
    repo = repos_dir / "ferro"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "remote", "add", "origin", "https://gitea.prestonperanich.com:8444/pperanich/ferro.git")
    (repo / "README.md").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    base_sha = _git(repo, "rev-parse", "HEAD")
    # Create origin/main ref at base_sha without network.
    _git(repo, "update-ref", "refs/remotes/origin/main", base_sha)

    wt_root = repo / ".worktrees"
    wt_root.mkdir()

    # 1) Ancestor-merged clean old worktree -> PRUNED.
    wt_anc = wt_root / "t_ancestor"
    _git(repo, "worktree", "add", "-b", "wt/t_ancestor", str(wt_anc), "main")
    os.utime(wt_anc, (old, old))
    os.utime(wt_anc / "README.md", (old, old))

    # 2) Squash-merged clean old worktree (commit not ancestor of origin/main, but SHA in Gitea merged PRs) -> PRUNED.
    wt_sq = wt_root / "t_squashed"
    _git(repo, "worktree", "add", "-b", "wt/t_squashed", str(wt_sq), "main")
    (wt_sq / "squashed.txt").write_text("done\n", encoding="utf-8")
    _git(wt_sq, "add", "squashed.txt")
    _git(wt_sq, "commit", "-m", "feat: squashed")
    sq_sha = _git(wt_sq, "rev-parse", "HEAD")
    os.utime(wt_sq, (old, old))
    os.utime(wt_sq / "squashed.txt", (old, old))
    os.utime(wt_sq / "README.md", (old, old))

    # 3) Dirty merged worktree -> KEPT.
    wt_dirty = wt_root / "t_dirty"
    _git(repo, "worktree", "add", "-b", "wt/t_dirty", str(wt_dirty), "main")
    (wt_dirty / "untracked.txt").write_text("wip\n", encoding="utf-8")
    os.utime(wt_dirty, (old, old))
    os.utime(wt_dirty / "untracked.txt", (old, old))
    os.utime(wt_dirty / "README.md", (old, old))

    # 4) Active in Rex -> KEPT.
    wt_rex = wt_root / "t_active"
    _git(repo, "worktree", "add", "-b", "wt/t_active", str(wt_rex), "main")
    os.utime(wt_rex, (old, old))
    os.utime(wt_rex / "README.md", (old, old))

    # 5) Fresh (< 2h) merged worktree -> KEPT.
    wt_fresh = wt_root / "t_fresh"
    _git(repo, "worktree", "add", "-b", "wt/t_fresh", str(wt_fresh), "main")
    os.utime(wt_fresh, (fresh, fresh))
    os.utime(wt_fresh / "README.md", (fresh, fresh))

    # 6) Unmerged clean old worktree -> KEPT.
    wt_unmerged = wt_root / "t_unmerged"
    _git(repo, "worktree", "add", "-b", "wt/t_unmerged", str(wt_unmerged), "main")
    (wt_unmerged / "wip.txt").write_text("wip\n", encoding="utf-8")
    _git(wt_unmerged, "add", "wip.txt")
    _git(wt_unmerged, "commit", "-m", "feat: unmerged")
    os.utime(wt_unmerged, (old, old))
    os.utime(wt_unmerged / "wip.txt", (old, old))
    os.utime(wt_unmerged / "README.md", (old, old))

    found_dirs = disk_watch.discover_local_worktree_dirs(repos_dir, repos_dir / ".worktrees")
    assert wt_root in found_dirs

    pruned = disk_watch.prune_merged_worktrees(
        found_dirs,
        active_rex_blob="session t_active",
        active_ps_blob="",
        min_prune_hours=2.0,
        now_ts=now,
        merged_shas_fetcher=lambda slug: {sq_sha} if slug == "pperanich/ferro" else set(),
        fetch_origin=False,
    )
    assert [(p["worktree"], p["reason"]) for p in pruned] == [
        ("t_ancestor", "ancestor-of-origin/main"),
        ("t_squashed", "merged-pr-head-sha"),
    ]
    assert not wt_anc.exists()
    assert not wt_sq.exists()
    assert wt_dirty.is_dir()
    assert wt_rex.is_dir()
    assert wt_fresh.is_dir()
    assert wt_unmerged.is_dir()


def test_clean_idle_worktree_targets_cleans_nested_and_apple_artifacts(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    old = now - 30 * 3600.0  # > 24h

    wt = tmp_path / "wt-fuji"
    wt.mkdir()
    (wt / "Cargo.toml").write_text('[package]\nname = "fuji"\n', encoding="utf-8")
    (wt / "target" / "debug").mkdir(parents=True)
    (wt / "rust" / "target" / "release").mkdir(parents=True)
    (wt / "apple" / "Build").mkdir(parents=True)
    (wt / "apple" / "Frameworks" / "FujiCore.xcframework").mkdir(parents=True)
    (wt / "apple" / "Sources").mkdir(parents=True)
    (wt / "apple" / "Sources" / "App.swift").write_text("struct App {}", encoding="utf-8")
    for p in (wt, wt / "Cargo.toml", wt / "rust", wt / "apple"):
        os.utime(p, (old, old))

    cleaned = disk_watch.clean_idle_worktree_targets(
        tmp_path,
        auto_clean_days=1.0,
        active_rex_blob="",
        active_ps_blob="",
        now_ts=now,
    )
    cleaned_paths = {Path(c["path"]).relative_to(wt).as_posix() for c in cleaned}
    assert cleaned_paths == {
        "target",
        "rust/target",
        "apple/Build",
        "apple/Frameworks/FujiCore.xcframework",
    }
    assert (wt / "apple" / "Sources" / "App.swift").is_file()


def test_remote_disk_probe_cleans_nested_target_and_prunes_merged_worktree(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    old = now - 48 * 3600.0

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", sha)

    wt_root = tmp_path / "worktrees"
    wt_root.mkdir()
    wt_merged = wt_root / "wt-merged"
    _git(repo, "worktree", "add", "-b", "fix/merged", str(wt_merged), "main")
    os.utime(wt_merged, (old, old))
    os.utime(wt_merged / "README.md", (old, old))

    wt_nested = wt_root / "wt-nested"
    (wt_nested / "core" / "target" / "debug").mkdir(parents=True)
    os.utime(wt_nested, (old, old))
    os.utime(wt_nested / "core", (old, old))

    res = _remote_disk_probe.run_probe(
        host_id="pp-wsl1",
        worktree_root=str(wt_root),
        auto_clean_days=1.0,
        active_rex_blob="",
        active_ps_blob="",
        disk_path=str(tmp_path),
        extra_dirs={},
        prune_merged_hours=2.0,
        fetch_origin=False,
        now_ts=now,
    )
    assert [p["worktree"] for p in res["pruned_worktrees"]] == ["wt-merged"]
    assert not wt_merged.exists()
    assert [c["worktree"] for c in res["cleaned_targets"]] == ["wt-nested"]
    assert not (wt_nested / "core" / "target").exists()


def test_hermes_hygiene_watch_flags_policy_budget_violations(tmp_path: Path) -> None:
    wiki = tmp_path / "wiki"
    pdir = wiki / "policies"
    pdir.mkdir(parents=True)
    (pdir / "roles.yaml").write_text(
        "common_file: all-bots.md\nroles:\n  orchestrator:\n    file: orchestrator.md\n",
        encoding="utf-8",
    )
    (pdir / "all-bots.md").write_text("ok", encoding="utf-8")
    (pdir / "orchestrator.md").write_text("x" * 4250, encoding="utf-8")

    out = hygiene.run_hygiene(
        tmp_path,
        wiki_dir=wiki,
        rex_lister=lambda: [],
    )
    assert "Policy section budget violations" in out
    assert "`orchestrator.md`: 4250/4000 chars" in out


def test_sibling_target_cleanup_and_active_stem_protection(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    old = now - 48 * 3600.0

    wt_idle_tgt = tmp_path / "ferro-clippy-target"
    (wt_idle_tgt / "debug").mkdir(parents=True)
    (wt_idle_tgt / "CACHEDIR.TAG").write_text("Signature", encoding="utf-8")
    os.utime(wt_idle_tgt, (old, old))

    wt_active_tgt = tmp_path / "feed-me-crux-probe-target"
    (wt_active_tgt / "debug").mkdir(parents=True)
    (wt_active_tgt / "CACHEDIR.TAG").write_text("Signature", encoding="utf-8")
    os.utime(wt_active_tgt, (old, old))

    cleaned_local = disk_watch.clean_idle_worktree_targets(
        tmp_path,
        auto_clean_days=1.0,
        active_rex_blob="session feed-me-crux",
        active_ps_blob="",
        now_ts=now,
    )
    assert [c["worktree"] for c in cleaned_local] == ["ferro-clippy-target"]
    assert not wt_idle_tgt.exists()
    assert wt_active_tgt.is_dir()

    # Mirror check in standalone remote probe.
    wt_remote_tgt = tmp_path / "ferro-remote-target"
    (wt_remote_tgt / "debug").mkdir(parents=True)
    (wt_remote_tgt / "CACHEDIR.TAG").write_text("Signature", encoding="utf-8")
    os.utime(wt_remote_tgt, (old, old))

    res = _remote_disk_probe.run_probe(
        host_id="pp-wsl1",
        worktree_root=str(tmp_path),
        auto_clean_days=1.0,
        active_rex_blob="session feed-me-crux",
        active_ps_blob="",
        disk_path=str(tmp_path),
        extra_dirs={},
        prune_merged_hours=2.0,
        fetch_origin=False,
        now_ts=now,
    )
    assert [c["worktree"] for c in res["cleaned_targets"]] == ["ferro-remote-target"]
    assert not wt_remote_tgt.exists()
    assert wt_active_tgt.is_dir()


def test_clean_kanban_workspaces_and_warning_threshold(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    old = now - 48 * 3600.0

    board_dir = tmp_path / "kanban" / "boards" / "demo"
    ws_root = board_dir / "workspaces"
    ws_root.mkdir(parents=True)
    db_path = board_dir / "kanban.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE tasks (id TEXT, status TEXT)")
        conn.executemany(
            "INSERT INTO tasks VALUES (?, ?)",
            [
                ("t_done_clean", "done"),
                ("t_done_dirty", "done"),
                ("t_blocked", "blocked"),
                ("t_active", "triage"),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    # 1) Clean done scratch workspace -> removed entirely.
    ws_done_clean = ws_root / "t_done_clean"
    (ws_done_clean / "scratch" / "cargo-target" / "debug").mkdir(parents=True)
    (ws_done_clean / "notes.md").write_text("ok", encoding="utf-8")
    os.utime(ws_done_clean / "notes.md", (old, old))
    os.utime(ws_done_clean / "scratch", (old, old))
    os.utime(ws_done_clean, (old, old))

    # 2) Dirty done git workspace -> target pruned, source preserved.
    ws_done_dirty = ws_root / "t_done_dirty"
    co_dirty = ws_done_dirty / "checkout"
    co_dirty.mkdir(parents=True)
    _git(co_dirty, "init", "-b", "main")
    _git(co_dirty, "config", "user.email", "t@example.com")
    _git(co_dirty, "config", "user.name", "T")
    (co_dirty / "file.txt").write_text("wip", encoding="utf-8")
    (co_dirty / "target" / "debug").mkdir(parents=True)
    os.utime(co_dirty / "file.txt", (old, old))
    os.utime(co_dirty, (old, old))
    os.utime(ws_done_dirty, (old, old))

    # 3) Idle blocked workspace -> target pruned, source preserved.
    ws_blocked = ws_root / "t_blocked"
    (ws_blocked / "target" / "debug").mkdir(parents=True)
    (ws_blocked / "keep.txt").write_text("keep", encoding="utf-8")
    os.utime(ws_blocked / "keep.txt", (old, old))
    os.utime(ws_blocked, (old, old))

    # 4) Active in Rex -> untouched.
    ws_active = ws_root / "t_active"
    (ws_active / "target" / "debug").mkdir(parents=True)
    os.utime(ws_active, (old, old))

    cleaned, pruned, _rem_gib = disk_watch.clean_kanban_workspaces(
        tmp_path,
        auto_clean_days=1.0,
        min_prune_hours=2.0,
        active_rex_blob="cwd=/x/t_active",
        active_ps_blob="",
        now_ts=now,
        fetch_origin=False,
    )
    assert [(p["board"], p["workspace"], p["status"]) for p in pruned] == [("demo", "t_done_clean", "done")]
    assert not ws_done_clean.exists()
    cleaned_ws = {c["worktree"] for c in cleaned}
    assert cleaned_ws == {"kanban/demo/t_done_dirty", "kanban/demo/t_blocked"}
    assert not (co_dirty / "target").exists()
    assert (co_dirty / "file.txt").is_file()
    assert not (ws_blocked / "target").exists()
    assert (ws_blocked / "keep.txt").is_file()
    assert (ws_active / "target").is_dir()

    # Warning threshold for kanban_workspaces_gib.
    state_path = tmp_path / "disk.json"
    out = disk_watch.evaluate_and_format(
        [
            {
                "host": "pp-ms1",
                "used_pct": 40.0,
                "used_gib": 300.0,
                "avail_gib": 600.0,
                "total_gib": 900.0,
                "worktrees_gib": 5.0,
                "kanban_workspaces_gib": 20.0,
                "worktrees": [],
                "extras_gib": {},
                "cleaned_targets": [],
                "pruned_worktrees": [],
                "pruned_kanban_workspaces": [
                    {"board": "demo", "workspace": "t_done_clean", "status": "done", "reclaimed_gib": 2.5}
                ],
            }
        ],
        state_path,
        warn_kanban_gib=15.0,
    )
    assert "WARN" in out
    assert "kanban_workspaces=20.0 GiB" in out
    assert "Auto-pruned Kanban workspaces: `demo/t_done_clean` (2.5 GiB, done)" in out


def test_hermes_hygiene_watch_state_diffing_milestones_and_full_flag(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    state_path = tmp_path / "state" / "hermes-hygiene-watch.json"
    conn = sqlite3.connect(tmp_path / "kanban.db")
    try:
        conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, created_at REAL)")
        conn.execute(
            "CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT, created_at REAL)"
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
            ("t1", "Aged card", "blocked", "ops", now - 200 * 3600),
        )
        conn.execute(
            "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'blocked', '{}', ?)",
            ("t1", now - 25 * 3600),
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
            ("t2", "Legacy card", "blocked", "ops", now - 500 * 3600),
        )
        conn.commit()
    finally:
        conn.close()

    pdir = tmp_path / "profiles" / "ops" / "pending" / "memory"
    pdir.mkdir(parents=True)
    for i in range(6):
        (pdir / f"{i}.json").write_text("{}", encoding="utf-8")

    # Initial run emits both cards (t1 at 25h, t2 age unknown) and pending count 6.
    out1 = hygiene.run_hygiene(tmp_path, state_path=state_path, now_ts=now, rex_lister=lambda: [])
    assert "25.0h" in out1
    assert "age unknown" in out1
    assert "6 pending" in out1

    # At +5h (30h), same bucket and same pending count -> completely silent.
    out2 = hygiene.run_hygiene(tmp_path, state_path=state_path, now_ts=now + 5 * 3600, rex_lister=lambda: [])
    assert out2 == ""

    # At +50h (75h), t1 escalates past 72h milestone; t2 stays suppressed.
    out3 = hygiene.run_hygiene(tmp_path, state_path=state_path, now_ts=now + 50 * 3600, rex_lister=lambda: [])
    assert "t1" in out3
    assert "t2" not in out3

    # Pending queue growing by +10 (6 -> 16) re-alerts.
    for i in range(6, 16):
        (pdir / f"{i}.json").write_text("{}", encoding="utf-8")
    out4 = hygiene.run_hygiene(tmp_path, state_path=state_path, now_ts=now + 51 * 3600, rex_lister=lambda: [])
    assert "16 pending" in out4

    # --full bypasses diffing without hiding active items.
    out_full = hygiene.run_hygiene(
        tmp_path,
        state_path=state_path,
        full=True,
        now_ts=now + 51 * 3600,
        rex_lister=lambda: [],
    )
    assert "t1" in out_full
    assert "t2" in out_full
    assert "16 pending" in out_full

    # Resolving t1 clears it from persisted state so a new block alerts immediately.
    conn = sqlite3.connect(tmp_path / "kanban.db")
    try:
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = 't1'")
        conn.commit()
    finally:
        conn.close()
    hygiene.run_hygiene(tmp_path, state_path=state_path, now_ts=now + 52 * 3600, rex_lister=lambda: [])
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert "default:t1" not in saved["stuck_cards"]


def test_hermes_hygiene_watch_doctor_checks(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    user_home = tmp_path / "home"
    state_root = user_home / ".hermes"
    prof_dir = state_root / "profiles" / "ops"
    prof_dir.mkdir(parents=True)
    logs_dir = user_home / "logs"
    logs_dir.mkdir(parents=True)
    (user_home / "workspace").mkdir(parents=True)
    (state_root / "kanban" / "boards" / "demo").mkdir(parents=True)

    # 1) Missing terminal.cwd.
    (prof_dir / "config.yaml").write_text("terminal:\n  cwd: /nonexistent/path/for/test\n", encoding="utf-8")
    # 2) Oversized log (> 0.001 MiB threshold in test).
    (logs_dir / "rex.stderr.log").write_bytes(b"x" * 4096)
    # 3) AGENTS.md over budget.
    (prof_dir / "AGENTS.md").write_text("a" * 200, encoding="utf-8")
    # 4) kanban/boards disk over tiny test threshold.
    (state_root / "kanban" / "boards" / "demo" / "blob.bin").write_bytes(b"b" * 4096)
    # 5) Bloated active session (archived/ended ignored).
    sdb = sqlite3.connect(prof_dir / "state.db")
    try:
        sdb.execute(
            "CREATE TABLE sessions (id TEXT, title TEXT, api_call_count INT, message_count INT, "
            "input_tokens INT, cache_read_tokens INT, ended_at REAL, end_reason TEXT, archived INT)"
        )
        sdb.execute(
            "INSERT INTO sessions VALUES ('s_hot', 'Bot Chat', 10, 10, 1000000, 2000000, NULL, '', 0)"
        )
        sdb.execute(
            "INSERT INTO sessions VALUES ('s_bot_ok', 'Bot Chat', 100, 100, 20000000, 0, NULL, '', 0)"
        )
        sdb.execute(
            "INSERT INTO sessions VALUES ('s_bot_huge', 'Bot Chat', 1000, 1349, 20000000, 0, 12345.0, 'ws_orphan_reap', 0)"
        )
        sdb.execute(
            "INSERT INTO sessions VALUES ('s_norm_cum', 'Feature work', 100, 100, 6000000, 0, NULL, '', 0)"
        )
        sdb.execute("INSERT INTO sessions VALUES ('s_done', 'Old', 1, 1, 9000000, 0, 12345.0, 'closed', 0)")
        sdb.execute("CREATE TABLE messages (session_id TEXT, content TEXT)")
        sdb.execute("INSERT INTO messages VALUES ('s_bot_huge', ?)", ("x" * 2048,))
        sdb.execute("CREATE TABLE session_admissions (target_session_id TEXT, status TEXT)")
        sdb.execute("INSERT INTO session_admissions VALUES ('local-stuck-critic-1', 'unknown')")
        sdb.execute("INSERT INTO session_admissions VALUES ('local-ok-1', 'settled')")
        sdb.commit()
    finally:
        sdb.close()
    # 6) Stuck vs delivered cron deliveries.
    (prof_dir / "cron").mkdir(parents=True)
    ddb = sqlite3.connect(prof_dir / "cron" / "deliveries.db")
    try:
        ddb.execute("CREATE TABLE deliveries (execution_id TEXT, status TEXT, created_at REAL)")
        ddb.execute("INSERT INTO deliveries VALUES ('d_ok', 'delivered', ?)", (now - 3600,))
        ddb.execute("INSERT INTO deliveries VALUES ('d_stuck', 'queued', ?)", (now - 3600,))
        ddb.commit()
    finally:
        ddb.close()

    out = hygiene.run_hygiene(
        state_root,
        user_home=user_home,
        agents_max_chars=100,
        kanban_max_gb=0.000001,
        log_max_mb=0.001,
        max_tokens_per_turn=250_000,
        now_ts=now,
        rex_lister=lambda: [],
    )
    assert "Missing `terminal.cwd`" in out
    assert "/nonexistent/path/for/test" in out
    assert "rex.stderr.log" in out
    assert "AGENTS.md budget violations" in out
    assert "Kanban boards disk footprint" in out
    assert "Bot Chat" in out
    assert "s_bot_ok" not in out
    assert "s_bot_huge" in out
    assert "send /reset" in out
    assert "s_norm_cum" in out
    assert "s_done" not in out
    assert "Stuck cron deliveries" in out
    assert "1 undelivered row(s)" in out
    assert "Unsettled `unknown` session admissions" in out
    assert "local-stuck-critic" in out


def test_worker_disk_watch_load_contention_warning(tmp_path: Path) -> None:
    metrics = _remote_disk_probe._collect_load_metrics(
        "100 /usr/bin/act_runner daemon\n101 cargo build --release\n102 rustc foo.rs\n"
    )
    assert metrics["ci_jobs"] == 1
    assert metrics["build_procs"] == 2
    assert metrics["cpu_count"] >= 1

    state_path = tmp_path / "disk.json"
    out = disk_watch.evaluate_and_format(
        [
            {
                "host": "pp-wsl1",
                "used_pct": 30.0,
                "used_gib": 100.0,
                "avail_gib": 400.0,
                "total_gib": 500.0,
                "worktrees_gib": 2.0,
                "worktrees": [],
                "extras_gib": {},
                "cleaned_targets": [],
                "load_1m": 16.0,
                "load_5m": 14.5,
                "load_15m": 10.2,
                "cpu_count": 8,
                "ci_jobs": 6,
                "build_procs": 12,
            }
        ],
        state_path,
        warn_load_factor=1.5,
    )
    assert "WARN" in out
    assert "high load (14.5 5m on 8 CPUs, ci_jobs=6, build_procs=12)" in out


def test_scorecard_and_weekly_digest_integration(tmp_path: Path) -> None:
    from hermes_automation import scorecard
    from hermes_automation.jobs import gitea_weekly_digest as weekly

    now = 2_000_000_000.0
    user_home = tmp_path / "home"
    state_root = user_home / ".hermes"
    state_root.mkdir(parents=True)
    logs_dir = user_home / "logs"
    logs_dir.mkdir(parents=True)
    (logs_dir / "gateway.stderr.log").write_text(
        "2033-05-18T00:00:00Z Job is already being fired by the scheduler; not run again\n"
        "old line Job is already being fired by the scheduler; not run again\n",
        encoding="utf-8",
    )

    kdb = state_root / "kanban.db"
    conn = sqlite3.connect(kdb)
    try:
        conn.execute("CREATE TABLE tasks (id TEXT, status TEXT, completed_at REAL)")
        conn.execute("CREATE TABLE task_events (task_id TEXT, kind TEXT, created_at REAL)")
        conn.execute("INSERT INTO tasks VALUES ('t1', 'done', ?)", (now - 3600,))
        conn.execute("INSERT INTO tasks VALUES ('t2', 'blocked', NULL)")
        conn.execute("INSERT INTO tasks VALUES ('t3', 'review', NULL)")
        conn.executemany(
            "INSERT INTO task_events VALUES (?, ?, ?)",
            [
                ("t1", "spawned", now - 7200),
                ("t1", "completed", now - 3600),
                ("t2", "spawned", now - 7200),
                ("t2", "crashed", now - 3600),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    prof_dir = state_root / "profiles" / "ops"
    prof_dir.mkdir(parents=True)
    sdb = sqlite3.connect(prof_dir / "state.db")
    try:
        sdb.execute(
            "CREATE TABLE sessions (model TEXT, input_tokens INT, output_tokens INT, "
            "cache_read_tokens INT, started_at REAL, last_activity_at REAL)"
        )
        sdb.execute(
            "INSERT INTO sessions VALUES ('claude-sonnet-4', 1000, 200, 5000, ?, ?)", (now - 100, now)
        )
        sdb.execute("INSERT INTO sessions VALUES ('gpt-6.2-sol', 3000, 400, 9000, ?, ?)", (now - 100, now))
        sdb.commit()
    finally:
        sdb.close()

    mem_dir = prof_dir / "pending" / "memory"
    mem_dir.mkdir(parents=True)
    (mem_dir / "m1.json").write_text(json.dumps({"id": "m1", "summary": "Rule 1"}), encoding="utf-8")

    sc = scorecard.collect_hermes_scorecard(state_root, user_home, days=7, now_ts=now)
    assert sc["kanban"]["done_in_window"] == 1
    assert sc["kanban"]["blocked"] == 1
    assert sc["kanban"]["review"] == 1
    assert sc["kanban"]["crash_rate_pct"] == 50.0
    assert sc["tokens"]["by_family"]["claude"]["input"] == 1000
    assert sc["tokens"]["by_family"]["codex"]["input"] == 3000
    assert sc["approvals"]["raw_memory"] == 1
    assert sc["webhook_drops"]["total"] == 2

    out = weekly.summarize_weekly(
        ["pperanich/ferro"],
        fetcher=lambda _r: {"closed_prs": [], "open_prs": [], "open_issues": []},
        now_ts=now,
        state_root=state_root,
        user_home=user_home,
    )
    assert "### Weekly Hermes Self-Scorecard (last 7d)" in out
    assert "50.0% failure rate" in out
    assert "Webhook drops" in out
    assert "\u2014" not in out


def test_clean_merged_dirty_worktree_targets_preserves_proof_and_cleans_caches(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    old = now - 4 * 3600.0

    repo = tmp_path / "repos" / "ferro"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    (repo / "Cargo.toml").write_text("[package]\nname='ferro'\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    wt_root = repo / ".worktrees"
    wt_root.mkdir()

    # Merged worktree with untracked proof dir + regenerable Cargo/Apple caches.
    wt_merged = wt_root / "t_084e1235"
    _git(repo, "worktree", "add", "-b", "feat/merged-dirty", str(wt_merged), "HEAD")
    (wt_merged / "evidence").mkdir()
    (wt_merged / "evidence" / "proof.log").write_text("keep me", encoding="utf-8")
    (wt_merged / "target" / "debug").mkdir(parents=True)
    (wt_merged / "target" / "debug" / "bin").write_bytes(b"x" * 1024)
    (wt_merged / "apple" / "DerivedData").mkdir(parents=True)
    (wt_merged / "apple" / "DerivedData" / "cache").write_bytes(b"x" * 1024)
    for p in (wt_merged / "evidence", wt_merged / "apple", wt_merged):
        os.utime(p, (old, old))

    # Unmerged worktree with an active WIP commit must keep its target/.
    wt_wip = wt_root / "t_9f203496"
    _git(repo, "worktree", "add", "-b", "feat/wip", str(wt_wip), "HEAD")
    (wt_wip / "wip.txt").write_text("wip", encoding="utf-8")
    _git(wt_wip, "add", "wip.txt")
    _git(wt_wip, "commit", "-m", "wip")
    (wt_wip / "target" / "debug").mkdir(parents=True)
    os.utime(wt_wip, (old, old))

    cleaned = disk_watch.clean_merged_dirty_worktree_targets(
        [wt_root],
        active_rex_blob="",
        active_ps_blob="",
        min_prune_hours=2.0,
        now_ts=now,
        fetch_origin=False,
    )
    cleaned_paths = {Path(c["path"]) for c in cleaned}
    assert wt_merged / "target" in cleaned_paths
    assert wt_merged / "apple" / "DerivedData" in cleaned_paths
    assert not (wt_merged / "target").exists()
    assert not (wt_merged / "apple" / "DerivedData").exists()
    assert (wt_merged / "evidence" / "proof.log").read_text(encoding="utf-8") == "keep me"
    assert (wt_wip / "target").is_dir()


def test_clean_kanban_workspaces_nested_repo_checkout_and_stale_derived_data(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    three_hours_ago = now - 3 * 3600.0
    ten_days_ago = now - 10 * 86400.0

    # Parent repo with a nested linked worktree under workspaces/t_done_nested/feed-me.
    repo = tmp_path / "repos" / "feed-me"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    board_dir = tmp_path / "kanban" / "boards" / "feed-me"
    ws_root = board_dir / "workspaces"
    ws_root.mkdir(parents=True)
    conn = sqlite3.connect(board_dir / "kanban.db")
    try:
        conn.execute("CREATE TABLE tasks (id TEXT, status TEXT)")
        conn.executemany(
            "INSERT INTO tasks VALUES (?, ?)",
            [("t_done_nested", "done"), ("t_done_dirty_fast", "done")],
        )
        conn.commit()
    finally:
        conn.close()

    ws_nested = ws_root / "t_done_nested"
    ws_nested.mkdir()
    nested_co = ws_nested / "feed-me"
    _git(repo, "worktree", "add", "-b", "fix/nested", str(nested_co), "HEAD")
    os.utime(nested_co, (three_hours_ago, three_hours_ago))
    os.utime(ws_nested, (three_hours_ago, three_hours_ago))

    # Terminal dirty workspace only 3h old (< 24h auto_clean_days) still reclaims target/ at min_prune_hours.
    ws_dirty_fast = ws_root / "t_done_dirty_fast"
    (ws_dirty_fast / "feed-me").mkdir(parents=True)
    _git(ws_dirty_fast / "feed-me", "init", "-b", "main")
    (ws_dirty_fast / "feed-me" / "dirty.txt").write_text("dirty", encoding="utf-8")
    (ws_dirty_fast / "feed-me" / "target" / "debug").mkdir(parents=True)
    os.utime(ws_dirty_fast / "feed-me", (three_hours_ago, three_hours_ago))
    os.utime(ws_dirty_fast, (three_hours_ago, three_hours_ago))

    cleaned, pruned, _rem = disk_watch.clean_kanban_workspaces(
        tmp_path,
        auto_clean_days=1.0,
        min_prune_hours=2.0,
        active_rex_blob="",
        active_ps_blob="",
        now_ts=now,
        fetch_origin=False,
    )
    assert [p["workspace"] for p in pruned] == ["t_done_nested"]
    assert not ws_nested.exists()
    assert any(c["worktree"] == "kanban/feed-me/t_done_dirty_fast" for c in cleaned)
    assert not (ws_dirty_fast / "feed-me" / "target").exists()
    assert (ws_dirty_fast / "feed-me" / "dirty.txt").is_file()

    # Xcode DerivedData pruning preserves shared caches, recent dirs, and active builds.
    dd = tmp_path / "DerivedData"
    old_proj = dd / "FujiRecipeLabApp-aaaa1111"
    fresh_proj = dd / "FeedMe-bbbb2222"
    busy_proj = dd / "FerroApp-cccc3333"
    shared_cache = dd / "ModuleCache.noindex"
    for p in (old_proj, fresh_proj, busy_proj, shared_cache):
        p.mkdir(parents=True)
        (p / "marker").write_text("x", encoding="utf-8")
    for p in (old_proj, busy_proj, shared_cache):
        os.utime(p / "marker", (ten_days_ago, ten_days_ago))
        os.utime(p, (ten_days_ago, ten_days_ago))
    os.utime(fresh_proj / "marker", (three_hours_ago, three_hours_ago))
    os.utime(fresh_proj, (three_hours_ago, three_hours_ago))

    dd_cleaned = disk_watch.clean_stale_derived_data(
        dd,
        max_days=7.0,
        active_ps_blob="xcodebuild -scheme FerroApp test",
        now_ts=now,
    )
    assert [d["name"] for d in dd_cleaned] == ["FujiRecipeLabApp-aaaa1111"]
    assert not old_proj.exists()
    assert fresh_proj.is_dir()
    assert busy_proj.is_dir()
    assert shared_cache.is_dir()


def test_inspect_local_host_disk_pressure_shortens_target_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 2_000_000_000.0
    six_hours_ago = now - 6 * 3600.0
    wt_root = tmp_path / ".worktrees"
    wt_idle = wt_root / "idle-wt"
    (wt_idle / "target" / "debug").mkdir(parents=True)
    (wt_idle / "keep.rs").write_text("fn main() {}", encoding="utf-8")
    os.utime(wt_idle / "keep.rs", (six_hours_ago, six_hours_ago))
    os.utime(wt_idle, (six_hours_ago, six_hours_ago))

    monkeypatch.setattr(disk_watch, "active_sessions_blob", lambda _srv: "")
    monkeypatch.setattr(disk_watch, "_active_processes_blob", lambda: "")
    monkeypatch.setattr(
        disk_watch,
        "disk_usage_snapshot",
        lambda _p: DiskUsageSnapshot(used_pct=82.0, used_gib=740.0, avail_gib=160.0, total_gib=900.0),
    )

    rep = disk_watch.inspect_local_host(
        "pp-ms1",
        tmp_path,
        wt_root,
        {},
        auto_clean_days=1.0,
        pressure_clean_pct=75.0,
        pressure_clean_hours=4.0,
        now_ts=now,
        fetch_origin=False,
    )
    assert any(c["worktree"] == "idle-wt" for c in rep["cleaned_targets"])
    assert not (wt_idle / "target").exists()
    assert (wt_idle / "keep.rs").is_file()


def test_clean_external_cache_dirs_reclaims_worktree_caches_and_custom_dd_with_guards(
    tmp_path: Path,
) -> None:
    now = 2_000_000_000.0
    three_hours_ago = now - 3 * 3600.0
    two_days_ago = now - 48 * 3600.0

    cache_root = tmp_path / ".cache"
    lib_caches = tmp_path / "Library" / "Caches"
    tmp_dir = tmp_path / "tmp"

    # External worktree caches: stale triage target + dd removed; active task kept.
    ext_tgt = cache_root / "ferro-worktrees" / "t_22a0af5f-target"
    (ext_tgt / "debug").mkdir(parents=True)
    ext_dd = cache_root / "ferro-worktrees" / "t_22a0af5f-dd"
    (ext_dd / "Build" / "Products").mkdir(parents=True)
    ext_active = cache_root / "ferro-worktrees" / "t_7fbaf072-target"
    (ext_active / "debug").mkdir(parents=True)
    for p in (ext_tgt, ext_tgt / "debug", ext_dd, ext_dd / "Build", ext_active, ext_active / "debug"):
        os.utime(p, (two_days_ago, two_days_ago))

    # Custom DerivedData: done task cleaned at 3h, nested ~/.cache/ferro/derived-data cleaned at 48h,
    # active task kept, non-DerivedData dir in /tmp kept, unscoped dd kept when xcodebuild is active.
    done_dd = lib_caches / "ferro-derived-data-t_0332983e"
    (done_dd / "ModuleCache.noindex").mkdir(parents=True)
    os.utime(done_dd / "ModuleCache.noindex", (three_hours_ago, three_hours_ago))
    os.utime(done_dd, (three_hours_ago, three_hours_ago))

    active_dd = tmp_dir / "ferro-dd-t_c4404f37"
    (active_dd / "Build" / "Products").mkdir(parents=True)
    os.utime(active_dd / "Build", (two_days_ago, two_days_ago))
    os.utime(active_dd, (two_days_ago, two_days_ago))

    nested_dd = cache_root / "ferro" / "derived-data"
    (nested_dd / "Build" / "Intermediates.noindex").mkdir(parents=True)
    os.utime(nested_dd / "Build", (two_days_ago, two_days_ago))
    os.utime(nested_dd, (two_days_ago, two_days_ago))

    not_dd = tmp_dir / "ferro-derived-data-notes"
    not_dd.mkdir(parents=True)
    (not_dd / "readme.txt").write_text("keep", encoding="utf-8")
    os.utime(not_dd / "readme.txt", (two_days_ago, two_days_ago))
    os.utime(not_dd, (two_days_ago, two_days_ago))

    # With xcodebuild running: unscoped nested_dd is preserved; scoped done/stale caches are cleaned.
    targets, dds = disk_watch.clean_external_cache_dirs(
        cache_root=cache_root,
        library_caches_dir=lib_caches,
        temp_dirs=(tmp_dir,),
        auto_clean_days=1.0,
        min_prune_hours=2.0,
        active_rex_blob="session t_7fbaf072",
        active_ps_blob="xcodebuild -derivedDataPath /tmp/ferro-dd-t_c4404f37",
        task_statuses={("ferro", "t_0332983e"): "done", ("ferro", "t_22a0af5f"): "triage"},
        now_ts=now,
    )
    assert [t["worktree"] for t in targets] == ["ferro-worktrees/t_22a0af5f-target"]
    assert {d["name"] for d in dds} == {"ferro-worktrees/t_22a0af5f-dd", "ferro-derived-data-t_0332983e"}
    assert not ext_tgt.exists()
    assert not ext_dd.exists()
    assert not done_dd.exists()
    assert ext_active.is_dir()
    assert active_dd.is_dir()
    assert nested_dd.is_dir()
    assert not_dd.is_dir()

    # Once xcodebuild is idle, unscoped stale nested_dd is reclaimed while protected running card stays intact.
    targets2, dds2 = disk_watch.clean_external_cache_dirs(
        cache_root=cache_root,
        library_caches_dir=lib_caches,
        temp_dirs=(tmp_dir,),
        auto_clean_days=1.0,
        min_prune_hours=2.0,
        active_rex_blob="session t_7fbaf072",
        active_ps_blob="",
        task_statuses={("ferro", "t_0332983e"): "done", ("ferro", "t_c4404f37"): "running"},
        now_ts=now,
    )
    assert targets2 == []
    assert [d["name"] for d in dds2] == ["ferro/derived-data"]
    assert not nested_dd.exists()
    assert active_dd.is_dir()
    assert not_dd.is_dir()


def test_review_and_scheduled_cards_keep_warm_targets_under_pressure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 2_000_000_000.0
    twelve_hours_ago = now - 12 * 3600.0

    # Set up Kanban board DB with active review, scheduled, and done cards.
    board_dir = tmp_path / "kanban" / "boards" / "ferro"
    ws_root = board_dir / "workspaces"
    ws_root.mkdir(parents=True)
    conn = sqlite3.connect(board_dir / "kanban.db")
    try:
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, body TEXT, result TEXT)"
        )
        conn.executemany(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("t_rev11111", "Review card", "review", "critic", "wt: ferro-feat-ref", ""),
                ("t_sch22222", "Scheduled card", "scheduled", "ferro", "", ""),
                ("t_don33333", "Done card", "done", "ferro", "", ""),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    # Kanban workspaces for review, scheduled, and done cards.
    for tid in ("t_rev11111", "t_sch22222", "t_don33333"):
        ws = ws_root / tid
        (ws / "target" / "debug").mkdir(parents=True)
        (ws / "src.rs").write_text("fn main() {}", encoding="utf-8")
        os.utime(ws / "src.rs", (twelve_hours_ago, twelve_hours_ago))
        os.utime(ws, (twelve_hours_ago, twelve_hours_ago))

    # Worktrees directory: one named by task ID, one referenced in card body, one unreferenced idle.
    wt_root = tmp_path / ".worktrees"
    for name in ("t_rev11111", "ferro-feat-ref", "ferro-untracked"):
        wt = wt_root / name
        (wt / "target" / "debug").mkdir(parents=True)
        (wt / "src.rs").write_text("fn main() {}", encoding="utf-8")
        os.utime(wt / "src.rs", (twelve_hours_ago, twelve_hours_ago))
        os.utime(wt, (twelve_hours_ago, twelve_hours_ago))

    monkeypatch.setattr(disk_watch, "active_sessions_blob", lambda _srv: "")
    monkeypatch.setattr(disk_watch, "_active_processes_blob", lambda: "")
    monkeypatch.setattr(
        disk_watch,
        "disk_usage_snapshot",
        lambda _p: DiskUsageSnapshot(used_pct=78.0, used_gib=700.0, avail_gib=200.0, total_gib=900.0),
    )

    rep = disk_watch.inspect_local_host(
        "pp-ms1",
        tmp_path,
        wt_root,
        {},
        state_root=tmp_path,
        auto_clean_days=1.0,
        prune_merged_hours=2.0,
        pressure_clean_pct=75.0,
        pressure_clean_hours=4.0,
        emergency_clean_pct=90.0,
        shutdown_simulators=False,
        now_ts=now,
        fetch_origin=False,
    )
    # Protected review/scheduled cards keep warm targets at 78% disk; unreferenced/done cards clean up.
    assert (ws_root / "t_rev11111" / "target").is_dir()
    assert (ws_root / "t_sch22222" / "target").is_dir()
    assert not (ws_root / "t_don33333").exists()
    assert (wt_root / "t_rev11111" / "target").is_dir()
    assert (wt_root / "ferro-feat-ref" / "target").is_dir()
    assert not (wt_root / "ferro-untracked" / "target").exists()
    assert any(c["worktree"] == "ferro-untracked" for c in rep["cleaned_targets"])

    # At emergency 92% disk usage, even protected inactive review targets can be reclaimed.
    monkeypatch.setattr(
        disk_watch,
        "disk_usage_snapshot",
        lambda _p: DiskUsageSnapshot(used_pct=92.0, used_gib=828.0, avail_gib=72.0, total_gib=900.0),
    )
    disk_watch.inspect_local_host(
        "pp-ms1",
        tmp_path,
        wt_root,
        {},
        state_root=tmp_path,
        auto_clean_days=1.0,
        prune_merged_hours=2.0,
        pressure_clean_pct=75.0,
        pressure_clean_hours=4.0,
        emergency_clean_pct=90.0,
        shutdown_simulators=False,
        now_ts=now,
        fetch_origin=False,
    )
    assert not (ws_root / "t_rev11111" / "target").exists()
    assert not (wt_root / "t_rev11111" / "target").exists()


def test_clean_orphaned_cache_worktree_dirs_and_shutdown_idle_simulators(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    old = now - 5 * 3600.0

    cache_dir = tmp_path / ".cache"
    ferro_wt_cache = cache_dir / "ferro-worktrees"
    orphan_entry = ferro_wt_cache / "t_22a0af5f-target"
    done_entry = ferro_wt_cache / "t_deadbeef-dd"
    review_entry = ferro_wt_cache / "t_aaaa1111-target"
    non_task_entry = ferro_wt_cache / "shared-baseline"
    for p in (orphan_entry, done_entry, review_entry, non_task_entry):
        p.mkdir(parents=True)
        (p / "blob").write_bytes(b"x" * 1024)
        os.utime(p / "blob", (old, old))
        os.utime(p, (old, old))

    task_statuses = {
        ("ferro", "t_deadbeef"): "done",
        ("ferro", "t_aaaa1111"): "review",
    }
    cleaned = disk_watch.clean_orphaned_cache_worktree_dirs(
        cache_dir,
        active_rex_blob="",
        active_ps_blob="",
        min_prune_hours=2.0,
        now_ts=now,
        task_statuses=task_statuses,
    )
    cleaned_names = {c["entry"] for c in cleaned}
    assert cleaned_names == {"t_22a0af5f-target", "t_deadbeef-dd"}
    assert not orphan_entry.exists()
    assert not done_entry.exists()
    assert review_entry.is_dir()
    assert non_task_entry.is_dir()

    # Idle simulator shutdown skips when xcodebuild/simctl is running or on Linux, and shuts down when idle.
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "list" in cmd:
            payload = {
                "devices": {
                    "com.apple.CoreSimulator.SimRuntime.iOS-27-2": [
                        {"udid": "UUID-1", "name": "iPhone 18 Pro", "state": "Booted"},
                        {"udid": "UUID-2", "name": "iPhone 17", "state": "Shutdown"},
                    ]
                }
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert (
        disk_watch.shutdown_idle_simulators("xcodebuild -scheme Ferro", platform="darwin", runner=fake_run)
        == []
    )
    assert disk_watch.shutdown_idle_simulators("", platform="linux", runner=fake_run) == []
    assert calls == []

    stopped = disk_watch.shutdown_idle_simulators("zsh\npython3", platform="darwin", runner=fake_run)
    assert stopped == [
        {
            "udid": "UUID-1",
            "name": "iPhone 18 Pro",
            "runtime": "com.apple.CoreSimulator.SimRuntime.iOS-27-2",
        }
    ]
    assert calls == [
        ["xcrun", "simctl", "list", "devices", "booted", "-j"],
        ["xcrun", "simctl", "shutdown", "UUID-1"],
    ]

    # Verify evaluate_and_format surfaces cache worktree cleanup and simulator shutdown without em dashes.
    out = disk_watch.evaluate_and_format(
        [
            {
                "host": "pp-ms1",
                "used_pct": 60.0,
                "used_gib": 540.0,
                "avail_gib": 360.0,
                "total_gib": 900.0,
                "worktrees_gib": 10.0,
                "kanban_workspaces_gib": 2.0,
                "cleaned_targets": [],
                "cleaned_cache_worktrees": [
                    {
                        "cache_group": "ferro-worktrees",
                        "entry": "t_22a0af5f-target",
                        "reclaimed_gib": 29.0,
                        "reason": "orphaned-card",
                    }
                ],
                "cleaned_derived_data": [],
                "shutdown_simulators": stopped,
                "pruned_worktrees": [],
                "pruned_kanban_workspaces": [],
            }
        ],
        tmp_path / "disk-state.json",
    )
    assert "(CLEANED)" in out
    assert "ferro-worktrees/t_22a0af5f-target" in out
    assert "iPhone 18 Pro" in out
    assert "\u2014" not in out


def test_clean_shared_cargo_targets_and_nested_proof_dd_and_bloated_simulators(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    six_hours_ago = now - 6 * 3600.0
    three_days_ago = now - 72 * 3600.0

    # 1) Nested derived-data inside /tmp/kanban-proof-<tid>/ preserves logs & screenshots.
    tmp_dir = tmp_path / "tmp"
    proof = tmp_dir / "kanban-proof-t_13e03f70"
    dd1 = proof / "derived-data"
    dd2 = proof / "round2" / "derived-data"
    (dd1 / "Build" / "Products").mkdir(parents=True)
    (dd2 / "ModuleCache.noindex").mkdir(parents=True)
    (proof / "r4-ci.log").write_text("ok", encoding="utf-8")
    (proof / "round2" / "shot.png").write_bytes(b"png")
    for p in (dd1 / "Build", dd1, dd2 / "ModuleCache.noindex", dd2):
        os.utime(p, (three_days_ago, three_days_ago))

    _t, dds = disk_watch.clean_external_cache_dirs(
        cache_root=None,
        library_caches_dir=None,
        temp_dirs=(tmp_dir,),
        auto_clean_days=1.0,
        min_prune_hours=2.0,
        active_rex_blob="",
        active_ps_blob="",
        task_statuses={("ferro", "t_13e03f70"): "triage"},
        now_ts=now,
    )
    assert {d["name"] for d in dds} == {
        "kanban-proof-t_13e03f70/derived-data",
        "kanban-proof-t_13e03f70/round2/derived-data",
    }
    assert not dd1.exists()
    assert not dd2.exists()
    assert (proof / "r4-ci.log").is_file()
    assert (proof / "round2" / "shot.png").is_file()

    # 2) Shared ~/.cache/cargo-targets pruning: incremental stripped, stale/done task removed,
    #    busy cargo preserves shared repo dir, and size cap evicts oldest idle shared dir.
    ct_root = tmp_path / "cargo-targets"
    done_dir = ct_root / "feed-me-t_28db06e7"
    (done_dir / "debug" / "incremental").mkdir(parents=True)
    (done_dir / "debug" / "bin").write_bytes(b"a" * 4096)
    for p in (done_dir / "debug", done_dir):
        os.utime(p, (six_hours_ago, six_hours_ago))

    old_shared = ct_root / "ferro-strength-profile"
    (old_shared / "debug" / "incremental").mkdir(parents=True)
    (old_shared / "debug" / "bin").write_bytes(b"b" * 4096)
    for p in (old_shared / "debug", old_shared):
        os.utime(p, (three_days_ago, three_days_ago))

    fresh_a = ct_root / "ferro"
    (fresh_a / "debug" / "incremental" / "x").mkdir(parents=True)
    (fresh_a / "debug" / "incremental" / "x" / "blob").write_bytes(b"i" * 4096)
    (fresh_a / "debug" / "bin").write_bytes(b"c" * 4096)
    os.utime(fresh_a / "debug", (now - 3600.0, now - 3600.0))
    os.utime(fresh_a, (now - 3600.0, now - 3600.0))

    fresh_b = ct_root / "feed-me"
    (fresh_b / "debug").mkdir(parents=True)
    (fresh_b / "debug" / "bin").write_bytes(b"d" * 4096)
    os.utime(fresh_b / "debug", (now - 60.0, now - 60.0))
    os.utime(fresh_b, (now - 60.0, now - 60.0))

    # While cargo is busy, shared dirs stay untouched; done task-scoped dir still cleans.
    busy_cleaned = disk_watch.clean_shared_cargo_targets(
        ct_root,
        active_rex_blob="",
        active_ps_blob="cargo test -p ferro",
        auto_clean_days=1.0,
        shared_stale_days=2.0,
        min_prune_hours=2.0,
        max_total_gib=0.0,
        task_statuses={("feed-me", "t_28db06e7"): "done"},
        now_ts=now,
    )
    assert any(c["worktree"] == "cargo-targets/feed-me-t_28db06e7" for c in busy_cleaned)
    assert not done_dir.exists()
    assert old_shared.is_dir()
    assert (fresh_a / "debug" / "incremental").is_dir()

    # When cargo is idle, incremental is stripped, stale old_shared is removed, and max_total_gib=0 evicts fresh dirs.
    idle_cleaned = disk_watch.clean_shared_cargo_targets(
        ct_root,
        active_rex_blob="",
        active_ps_blob="",
        auto_clean_days=1.0,
        shared_stale_days=2.0,
        min_prune_hours=2.0,
        max_total_gib=0.0,
        now_ts=now,
    )
    names = {c["worktree"] for c in idle_cleaned}
    assert "cargo-targets/ferro/debug/incremental" in names
    assert "cargo-targets/ferro-strength-profile" in names
    assert "cargo-targets/ferro" in names
    assert "cargo-targets/feed-me" in names
    assert not old_shared.exists()
    assert not fresh_a.exists()
    assert not fresh_b.exists()

    # 3) Bloated idle CoreSimulator erasure skips when Apple builds run and erases oversized devices when idle.
    sim_root = tmp_path / "Devices"
    big_dev = sim_root / "UUID-BIG"
    small_dev = sim_root / "UUID-SMALL"
    big_dev.mkdir(parents=True)
    small_dev.mkdir(parents=True)
    (big_dev / "poster.bin").write_bytes(b"z" * 16384)
    (small_dev / "tiny.bin").write_bytes(b"s" * 10)

    sim_calls: list[list[str]] = []

    def fake_simctl(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        sim_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    assert (
        disk_watch.erase_bloated_idle_simulators(
            sim_root, "xcodebuild test", max_device_gib=0.000008, platform="darwin", runner=fake_simctl
        )
        == []
    )
    erased = disk_watch.erase_bloated_idle_simulators(
        sim_root, "zsh", max_device_gib=0.000008, platform="darwin", runner=fake_simctl
    )
    assert [e["udid"] for e in erased] == ["UUID-BIG"]
    assert sim_calls == [
        ["xcrun", "simctl", "erase", "UUID-BIG"],
        ["xcrun", "simctl", "delete", "unavailable"],
    ]

    # 4) Remote disk probe bounds cargo-targets too.
    rem_ct = tmp_path / "remote-ct"
    rem_old = rem_ct / "ferro"
    (rem_old / "debug" / "incremental").mkdir(parents=True)
    (rem_old / "debug" / "bin").write_bytes(b"r" * 4096)
    os.utime(rem_old / "debug", (three_days_ago, three_days_ago))
    os.utime(rem_old, (three_days_ago, three_days_ago))
    rem_res = _remote_disk_probe.run_probe(
        host_id="pp-wsl1",
        worktree_root=str(tmp_path / "empty-wt"),
        auto_clean_days=1.0,
        active_rex_blob="",
        active_ps_blob="",
        disk_path=str(tmp_path),
        extra_dirs={},
        cargo_targets_dir=str(rem_ct),
        cargo_targets_max_gib=50.0,
        now_ts=now,
    )
    assert any(c["worktree"] == "cargo-targets/ferro" for c in rem_res["cleaned_targets"])
    assert not rem_old.exists()


def test_clean_shared_cargo_targets_does_not_clobber_mtime_on_done_dir_with_incremental(
    tmp_path: Path,
) -> None:
    now = 2_000_000_000.0
    twenty_min_ago = now - 1200.0
    ct_root = tmp_path / "cargo-targets"
    done_with_inc = ct_root / "feed-me-t_e6fd0ac8"
    (done_with_inc / "debug" / "incremental" / "crate").mkdir(parents=True)
    (done_with_inc / "debug" / "incremental" / "crate" / "dep.bin").write_bytes(b"i" * 4096)
    (done_with_inc / "debug" / "app").write_bytes(b"a" * 4096)
    os.utime(done_with_inc / "debug", (twenty_min_ago, twenty_min_ago))
    os.utime(done_with_inc, (twenty_min_ago, twenty_min_ago))

    cleaned = disk_watch.clean_shared_cargo_targets(
        ct_root,
        active_rex_blob="",
        active_ps_blob="",
        auto_clean_days=1.0,
        shared_stale_days=2.0,
        min_prune_hours=2.0,
        max_total_gib=50.0,
        task_statuses={("feed-me", "t_e6fd0ac8"): "done"},
        now_ts=now,
    )
    assert any(c["worktree"] == "cargo-targets/feed-me-t_e6fd0ac8" for c in cleaned)
    assert not done_with_inc.exists()


def test_clean_shared_cargo_targets_ignores_gitea_runner_and_sheds_debug_build_before_eviction(
    tmp_path: Path,
) -> None:
    now = 2_000_000_000.0
    ct_root = tmp_path / "cargo-targets"

    # Canonical shared ferro target with large debug/build and preserved release binary.
    ferro = ct_root / "ferro"
    (ferro / "debug" / "build" / "crate").mkdir(parents=True)
    (ferro / "debug" / "build" / "crate" / "out.rlib").write_bytes(b"b" * 32_768)
    (ferro / "release").mkdir(parents=True)
    (ferro / "release" / "ferro").write_bytes(b"r" * 100)
    os.utime(ferro / "debug", (now - 120.0, now - 120.0))
    os.utime(ferro, (now - 120.0, now - 120.0))

    # Rogue per-SHA target dir created by a worker; newer than ferro but should evict first.
    rogue = ct_root / "ferro-de56819"
    (rogue / "debug" / "build").mkdir(parents=True)
    (rogue / "debug" / "build" / "blob").write_bytes(b"x" * 32_768)
    (rogue / "debug" / "app").write_bytes(b"a" * 100)
    os.utime(rogue / "debug", (now - 30.0, now - 30.0))
    os.utime(rogue, (now - 30.0, now - 30.0))

    # Gitea runner cargo/rustc and rustc targeting feed-me must NOT block ferro cleanup.
    ps_blob = "\n".join(
        [
            "/private/var/lib/gitea-runner/.rustup/toolchains/stable/bin/cargo test",
            "/private/var/lib/gitea-runner/.rustup/toolchains/stable/bin/rustc --out-dir /private/var/lib/gitea-runner/work/x/target/debug/build/foo",
            f"/Users/hermes/.rustup/bin/rustc --out-dir {ct_root}/feed-me/debug/build/bar",
        ]
    )

    cleaned = disk_watch.clean_shared_cargo_targets(
        ct_root,
        active_rex_blob="",
        active_ps_blob=ps_blob,
        auto_clean_days=1.0,
        shared_stale_days=2.0,
        min_prune_hours=2.0,
        max_total_gib=20_000.0 / disk_watch.GIB,
        now_ts=now,
    )
    names = [c["worktree"] for c in cleaned]
    assert names == [
        "cargo-targets/ferro-de56819/debug/build",
        "cargo-targets/ferro/debug/build",
    ]
    assert not (ferro / "debug" / "build").exists()
    assert (ferro / "release" / "ferro").is_file()
    assert not (rogue / "debug" / "build").exists()

    # Tighter cap evicts newer rogue per-SHA dir before older canonical shared ferro dir.
    ferro_sz = disk_watch.dir_size_bytes(ferro)
    cleaned2 = disk_watch.clean_shared_cargo_targets(
        ct_root,
        active_rex_blob="",
        active_ps_blob=ps_blob,
        auto_clean_days=1.0,
        shared_stale_days=2.0,
        min_prune_hours=2.0,
        max_total_gib=ferro_sz / disk_watch.GIB,
        now_ts=now,
    )
    assert [c["worktree"] for c in cleaned2] == ["cargo-targets/ferro-de56819"]
    assert not rogue.exists()
    assert (ferro / "release" / "ferro").is_file()


def test_uid_scoped_ps_allows_cleanup_while_other_user_ci_builds_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 2_000_000_000.0
    two_days_ago = now - 48 * 3600.0

    wt_root = tmp_path / ".worktrees"
    wt_root.mkdir()
    cache_dir = tmp_path / ".cache"
    repos_dir = tmp_path / "repos"
    sim_dir = tmp_path / "Devices"

    # Shared cargo target + ad-hoc top-level cache target + main repo target + bloated simulator.
    ferro_ct = cache_dir / "cargo-targets" / "ferro"
    (ferro_ct / "debug" / "build").mkdir(parents=True)
    (ferro_ct / "debug" / "build" / "blob").write_bytes(b"a" * 32_768)
    os.utime(ferro_ct / "debug", (two_days_ago, two_days_ago))
    os.utime(ferro_ct, (two_days_ago, two_days_ago))

    ad_hoc_tgt = cache_dir / "ferro-audit-target"
    (ad_hoc_tgt / "debug").mkdir(parents=True)
    (ad_hoc_tgt / "CACHEDIR.TAG").write_text("Signature", encoding="utf-8")
    os.utime(ad_hoc_tgt / "debug", (two_days_ago, two_days_ago))
    os.utime(ad_hoc_tgt, (two_days_ago, two_days_ago))

    main_repo = repos_dir / "feed-me"
    (main_repo / ".git").mkdir(parents=True)
    (main_repo / "target" / "debug").mkdir(parents=True)
    os.utime(main_repo / "target" / "debug", (two_days_ago, two_days_ago))
    os.utime(main_repo / "target", (two_days_ago, two_days_ago))

    big_sim = sim_dir / "SIM-BIG"
    big_sim.mkdir(parents=True)
    (big_sim / "poster.bin").write_bytes(b"z" * 16_384)

    # UID 399 (CI runner) is running xcodebuild + cargo + act_runner; UID 502 (hermes) is idle.
    other_user_ps = "\n".join(
        [
            "uid=399 /usr/bin/act_runner daemon",
            "uid=399 /usr/bin/xcodebuild -scheme Ferro test",
            "uid=399 /usr/bin/cargo test --workspace",
            "uid=502 /bin/zsh",
        ]
    )
    sim_calls: list[list[str]] = []

    def fake_simctl(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        sim_calls.append(cmd)
        if "list" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout='{"devices": {}}', stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(disk_watch, "active_sessions_blob", lambda _srv: "session ferro-market-baseline")
    monkeypatch.setattr(disk_watch, "_active_processes_blob", lambda: other_user_ps)
    monkeypatch.setattr(disk_watch.sys, "platform", "darwin")
    monkeypatch.setattr(
        disk_watch,
        "disk_usage_snapshot",
        lambda _p: DiskUsageSnapshot(used_pct=80.0, used_gib=720.0, avail_gib=180.0, total_gib=900.0),
    )

    rep = disk_watch.inspect_local_host(
        "pp-ms1",
        tmp_path,
        wt_root,
        {},
        repos_dir=repos_dir,
        cache_dir=cache_dir,
        current_uid=502,
        auto_clean_days=1.0,
        cargo_targets_max_gib=0.0,
        simulator_devices_dir=sim_dir,
        simulator_max_device_gib=0.000008,
        simctl_runner=fake_simctl,
        now_ts=now,
        fetch_origin=False,
    )
    cleaned_names = {c["worktree"] for c in rep["cleaned_targets"]}
    assert "cargo-targets/ferro" in cleaned_names
    assert "ferro-audit-target" in cleaned_names
    assert "repos/feed-me/target" in cleaned_names
    assert not ferro_ct.exists()
    assert not ad_hoc_tgt.exists()
    assert not (main_repo / "target").exists()
    assert [s["udid"] for s in rep["erased_simulators"]] == ["SIM-BIG"]
    # Host-wide load metrics still see UID 399 CI runner and build processes.
    assert rep["ci_jobs"] == 1
    assert rep["build_procs"] == 2


def test_shared_cargo_targets_not_locked_by_non_cargo_rex_or_agent_sessions(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    ct_root = tmp_path / "cargo-targets"

    ferro = ct_root / "ferro"
    (ferro / "debug").mkdir(parents=True)
    (ferro / "debug" / "bin").write_bytes(b"a" * 8192)
    os.utime(ferro / "debug", (now - 120.0, now - 120.0))
    os.utime(ferro, (now - 120.0, now - 120.0))

    feed_me = ct_root / "feed-me"
    (feed_me / "debug").mkdir(parents=True)
    (feed_me / "debug" / "bin").write_bytes(b"b" * 8192)
    os.utime(feed_me / "debug", (now - 60.0, now - 60.0))
    os.utime(feed_me, (now - 60.0, now - 60.0))

    active_task = ct_root / "feed-me-t_4b253aa7"
    (active_task / "debug").mkdir(parents=True)
    (active_task / "debug" / "bin").write_bytes(b"c" * 8192)
    os.utime(active_task / "debug", (now - 3600.0, now - 3600.0))
    os.utime(active_task, (now - 3600.0, now - 3600.0))

    # Non-cargo Rex/agent sessions mentioning ferro and feed-me must not lock shared repo targets,
    # while task-scoped feed-me-t_4b253aa7 stays protected.
    cleaned = disk_watch.clean_shared_cargo_targets(
        ct_root,
        active_rex_blob="session ferro-market-baseline\nsession feedme-plan-traces",
        active_ps_blob="python3 acp_bridge.py --cwd /Users/hermes/repos/feed-me/.worktrees/t_4b253aa7",
        max_total_gib=0.0,
        now_ts=now,
    )
    cleaned_names = {c["worktree"] for c in cleaned}
    assert "cargo-targets/ferro" in cleaned_names
    assert "cargo-targets/feed-me" in cleaned_names
    assert not ferro.exists()
    assert not feed_me.exists()
    assert active_task.is_dir()

    # Mirror check in standalone remote probe.
    rem_ct = tmp_path / "rem-ct"
    rem_ferro = rem_ct / "ferro"
    (rem_ferro / "debug").mkdir(parents=True)
    (rem_ferro / "debug" / "bin").write_bytes(b"a" * 8192)
    rem_res = _remote_disk_probe.run_probe(
        host_id="pp-wsl1",
        worktree_root=str(tmp_path / "empty"),
        auto_clean_days=1.0,
        active_rex_blob="session ferro-market-baseline",
        active_ps_blob="python3 worker.py",
        disk_path=str(tmp_path),
        extra_dirs={},
        cargo_targets_dir=str(rem_ct),
        cargo_targets_max_gib=0.0,
        now_ts=now,
    )
    assert any(c["worktree"] == "cargo-targets/ferro" for c in rem_res["cleaned_targets"])
    assert not rem_ferro.exists()


def test_clean_external_cache_dirs_reclaims_nested_proof_scratch_and_work_dd(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    six_hours_ago = now - 6 * 3600.0
    two_days_ago = now - 48 * 3600.0

    tmp_dir = tmp_path / "tmp"

    # 1) Done kanban-proof dir with r5-derived-data, work/target-audited, scratch build caches, xcresults.
    proof = tmp_dir / "kanban-proof-t_ff5afdaf"
    r5_dd = proof / "r5-derived-data"
    (r5_dd / "ModuleCache.noindex").mkdir(parents=True)
    work_tgt = proof / "work" / "target-audited"
    (work_tgt / "debug").mkdir(parents=True)
    scratch_cargo = proof / "final" / "scratch" / "cargo-baseline-3e31ada"
    (scratch_cargo / "release").mkdir(parents=True)
    scratch_dd = proof / "final" / "scratch" / "dd-baseline-3e31ada"
    (scratch_dd / "Build" / "Products").mkdir(parents=True)
    scratch_products = proof / "final" / "scratch" / "products-a"
    (scratch_products / "Debug-iphonesimulator").mkdir(parents=True)
    xcres = proof / "final" / "xcresults"
    xcres.mkdir(parents=True)
    (xcres / "run.xcresult").mkdir()
    shots = proof / "screenshots"
    shots.mkdir(parents=True)
    (shots / "proof.png").write_bytes(b"png")
    for p in (
        r5_dd / "ModuleCache.noindex",
        r5_dd,
        work_tgt / "debug",
        work_tgt,
        scratch_cargo / "release",
        scratch_cargo,
        scratch_dd / "Build",
        scratch_dd,
        scratch_products / "Debug-iphonesimulator",
        scratch_products,
        xcres / "run.xcresult",
        xcres,
    ):
        os.utime(p, (six_hours_ago, six_hours_ago))

    # 2) Stale /tmp/t39-work/{dd,dd-base} preserves scripts/logs while pruning DerivedData dirs.
    t39 = tmp_dir / "t39-work"
    t39_dd = t39 / "dd"
    (t39_dd / "Build" / "Products").mkdir(parents=True)
    t39_dd_base = t39 / "dd-base"
    (t39_dd_base / "ModuleCache.noindex").mkdir(parents=True)
    (t39 / "ios-build.log").write_text("ok", encoding="utf-8")
    for p in (t39_dd / "Build", t39_dd, t39_dd_base / "ModuleCache.noindex", t39_dd_base):
        os.utime(p, (two_days_ago, two_days_ago))

    targets, dds = disk_watch.clean_external_cache_dirs(
        cache_root=None,
        library_caches_dir=None,
        temp_dirs=(tmp_dir,),
        auto_clean_days=1.0,
        min_prune_hours=2.0,
        active_rex_blob="",
        active_ps_blob="",
        task_statuses={("ferro", "t_ff5afdaf"): "done"},
        now_ts=now,
    )
    tgt_names = {t["worktree"] for t in targets}
    dd_names = {d["name"] for d in dds}
    assert tgt_names == {
        "kanban-proof-t_ff5afdaf/work/target-audited",
        "kanban-proof-t_ff5afdaf/final/scratch/cargo-baseline-3e31ada",
    }
    assert dd_names == {
        "kanban-proof-t_ff5afdaf/r5-derived-data",
        "kanban-proof-t_ff5afdaf/final/scratch/dd-baseline-3e31ada",
        "kanban-proof-t_ff5afdaf/final/scratch/products-a",
        "kanban-proof-t_ff5afdaf/final/xcresults",
        "t39-work/dd",
        "t39-work/dd-base",
    }
    assert (shots / "proof.png").is_file()
    assert (t39 / "ios-build.log").is_file()


def test_clean_idle_main_repo_targets_guards_active_cargo_and_fresh_targets(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    two_days_ago = now - 48 * 3600.0
    one_hour_ago = now - 3600.0

    repos = tmp_path / "repos"
    old_repo = repos / "feed-me"
    (old_repo / ".git").mkdir(parents=True)
    (old_repo / "target" / "debug").mkdir(parents=True)
    os.utime(old_repo / "target" / "debug", (two_days_ago, two_days_ago))
    os.utime(old_repo / "target", (two_days_ago, two_days_ago))

    fresh_repo = repos / "ferro"
    (fresh_repo / ".git").mkdir(parents=True)
    (fresh_repo / "target" / "debug").mkdir(parents=True)
    os.utime(fresh_repo / "target" / "debug", (one_hour_ago, one_hour_ago))
    os.utime(fresh_repo / "target", (one_hour_ago, one_hour_ago))

    # Active cargo skips cleanup completely.
    assert disk_watch.clean_idle_main_repo_targets(repos, 1.0, "cargo test -p feed-me", now_ts=now) == []
    assert (old_repo / "target").is_dir()

    # Idle cargo reclaims stale main-repo target while keeping fresh target.
    cleaned = disk_watch.clean_idle_main_repo_targets(repos, 1.0, "zsh", now_ts=now)
    assert [c["worktree"] for c in cleaned] == ["repos/feed-me/target"]
    assert not (old_repo / "target").exists()
    assert (fresh_repo / "target").is_dir()


def test_clean_external_cache_dirs_reclaims_done_temp_build_and_compact_task_dirs(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    six_hours_ago = now - 6 * 3600.0
    two_days_ago = now - 48 * 3600.0

    tmp_dir = tmp_path / "tmp"
    user_tmp = tmp_path / "user-tmp"

    # Done scratch dirs with kanban-build-*, compact hex (gsc-t00a7 -> t_00a7e3f1), and bare TMPDIR/t_*.
    kb_build = tmp_dir / "kanban-build-t_138eb968"
    (kb_build / "cargo-target" / "debug").mkdir(parents=True)
    gsc_compact = tmp_dir / "gsc-t00a7"
    (gsc_compact / "target" / "debug").mkdir(parents=True)
    bare_done = user_tmp / "t_3a3baae2"
    (bare_done / "scratch").mkdir(parents=True)
    gsc_derived = user_tmp / "gsc-derived-t_2d850b5a"
    (gsc_derived / "Build" / "Products").mkdir(parents=True)
    # Triage direct target dir in $TMPDIR older than auto_clean_days -> cleaned when cargo is idle.
    triage_tgt = user_tmp / "gsc-target-t_041518e2"
    (triage_tgt / "debug").mkdir(parents=True)
    # Running task temp dir -> protected and untouched.
    running_dir = tmp_dir / "gsc-t8fd18f5b"
    (running_dir / "target" / "debug").mkdir(parents=True)
    # Proof dir for a done card still preserves screenshots while stripping build subdirs.
    done_proof = tmp_dir / "kanban-proof-t_138eb968"
    (done_proof / "dd" / "ModuleCache.noindex").mkdir(parents=True)
    (done_proof / "screenshots").mkdir(parents=True)
    (done_proof / "screenshots" / "ok.png").write_bytes(b"png")

    for p in (
        kb_build / "cargo-target",
        kb_build,
        gsc_compact / "target",
        gsc_compact,
        bare_done / "scratch",
        bare_done,
        gsc_derived / "Build",
        gsc_derived,
        done_proof / "dd" / "ModuleCache.noindex",
        done_proof / "dd",
        running_dir / "target",
        running_dir,
    ):
        os.utime(p, (six_hours_ago, six_hours_ago))
    for p in (triage_tgt / "debug", triage_tgt):
        os.utime(p, (two_days_ago, two_days_ago))

    statuses = {
        ("feed-me", "t_138eb968"): "done",
        ("golf-swing-coach", "t_00a7e3f1"): "done",
        ("golf-swing-coach", "t_3a3baae2"): "done",
        ("golf-swing-coach", "t_2d850b5a"): "done",
        ("golf-swing-coach", "t_041518e2"): "triage",
        ("golf-swing-coach", "t_8fd18f5b"): "running",
    }
    targets, dds = disk_watch.clean_external_cache_dirs(
        cache_root=None,
        library_caches_dir=None,
        temp_dirs=(user_tmp, tmp_dir),
        auto_clean_days=1.0,
        min_prune_hours=2.0,
        active_rex_blob="",
        active_ps_blob="",
        task_statuses=statuses,
        now_ts=now,
    )
    assert {t["worktree"] for t in targets} == {
        "kanban-build-t_138eb968",
        "gsc-t00a7",
        "t_3a3baae2",
        "gsc-target-t_041518e2",
    }
    assert {d["name"] for d in dds} == {
        "gsc-derived-t_2d850b5a",
        "kanban-proof-t_138eb968/dd",
    }
    assert not kb_build.exists()
    assert not gsc_compact.exists()
    assert not bare_done.exists()
    assert not triage_tgt.exists()
    assert not gsc_derived.exists()
    assert (done_proof / "screenshots" / "ok.png").is_file()
    assert (running_dir / "target").is_dir()


def test_shared_cargo_targets_sheds_build_caches_when_live_binary_runs_from_target(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    ct_root = tmp_path / "cargo-targets"
    ferro = ct_root / "ferro"
    (ferro / "debug" / "incremental" / "crate").mkdir(parents=True)
    (ferro / "debug" / "incremental" / "crate" / "dep.bin").write_bytes(b"i" * 8192)
    (ferro / "debug" / "build" / "crate").mkdir(parents=True)
    (ferro / "debug" / "build" / "crate" / "out.rlib").write_bytes(b"b" * 32_768)
    (ferro / "debug" / "ferro").write_bytes(b"bin")
    os.utime(ferro / "debug", (now - 120.0, now - 120.0))
    os.utime(ferro, (now - 120.0, now - 120.0))

    # An orphaned `ferro serve` binary runs from debug/ferro while no cargo/rustc is active.
    ps_blob = f"{ferro}/debug/ferro serve --addr 127.0.0.1:52897"
    cleaned = disk_watch.clean_shared_cargo_targets(
        ct_root,
        active_rex_blob="",
        active_ps_blob=ps_blob,
        max_total_gib=0.0,
        now_ts=now,
    )
    assert [c["worktree"] for c in cleaned] == [
        "cargo-targets/ferro/debug/incremental",
        "cargo-targets/ferro/debug/build",
    ]
    assert not (ferro / "debug" / "incremental").exists()
    assert not (ferro / "debug" / "build").exists()
    assert (ferro / "debug" / "ferro").is_file()

    # Mirror check in standalone remote probe.
    rem_ct = tmp_path / "rem-ct"
    rem_ferro = rem_ct / "ferro"
    (rem_ferro / "debug" / "build" / "crate").mkdir(parents=True)
    (rem_ferro / "debug" / "build" / "crate" / "out.rlib").write_bytes(b"b" * 32_768)
    (rem_ferro / "debug" / "ferro").write_bytes(b"bin")
    rem_res = _remote_disk_probe.run_probe(
        host_id="pp-wsl1",
        worktree_root=str(tmp_path / "empty"),
        auto_clean_days=1.0,
        active_rex_blob="",
        active_ps_blob=f"{rem_ferro}/debug/ferro serve",
        disk_path=str(tmp_path),
        extra_dirs={},
        cargo_targets_dir=str(rem_ct),
        cargo_targets_max_gib=0.0,
        now_ts=now,
    )
    assert [c["worktree"] for c in rem_res["cleaned_targets"]] == ["cargo-targets/ferro/debug/build"]
    assert not (rem_ferro / "debug" / "build").exists()
    assert (rem_ferro / "debug" / "ferro").is_file()


def test_erase_bloated_simulators_cleans_shutdown_devices_during_targeted_xcodebuild(
    tmp_path: Path,
) -> None:
    sim_root = tmp_path / "Devices"
    booted_udid = "DBB975C2-F299-4A31-87FD-43D6D9F025E6"
    shutdown_udid = "5A063459-8793-47E0-86C4-A4864B81AAF8"
    other_booted = "A36885CA-04E5-4B4E-B3FF-24E539E8B710"
    for udid in (booted_udid, shutdown_udid, other_booted):
        d = sim_root / udid
        d.mkdir(parents=True)
        (d / "poster.bin").write_bytes(b"z" * 16_384)

    calls: list[list[str]] = []

    def fake_simctl(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "list" in cmd:
            payload = {
                "devices": {
                    "com.apple.CoreSimulator.SimRuntime.iOS-27-2": [
                        {"udid": booted_udid, "name": "iPhone Pro", "state": "Booted"},
                        {"udid": shutdown_udid, "name": "iPhone Idle", "state": "Shutdown"},
                        {"udid": other_booted, "name": "iPhone Unit", "state": "Booted"},
                    ]
                }
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    targeted_ps = f"xcodebuild test-without-building -destination platform=iOS Simulator,id={booted_udid}"
    erased = disk_watch.erase_bloated_idle_simulators(
        sim_root,
        targeted_ps,
        max_device_gib=0.000008,
        platform="darwin",
        runner=fake_simctl,
    )
    assert [e["udid"] for e in erased] == [shutdown_udid]
    assert calls == [
        ["xcrun", "simctl", "list", "devices", "-j"],
        ["xcrun", "simctl", "erase", shutdown_udid],
        ["xcrun", "simctl", "delete", "unavailable"],
    ]


def test_delete_terminal_task_simulators_and_sweep_only_and_scheduled_build_shed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    now = 2_000_000_000.0
    sim_root = tmp_path / "Devices"
    done_udid = "073B7DE0-4274-4282-8172-77C9A6A33ECE"
    compact_done = "3C236595-F5B2-4C74-8974-34C4FE9E3200"
    sched_udid = "EAA2F0B7-D25A-4C6C-B2D7-A3E9487C2A78"
    booted_done = "D8A1814A-5FEB-4373-B979-AD57D9C62540"
    std_udid = "F7D388C4-026C-43D7-9F0A-C3F9CE414B19"
    for udid in (done_udid, compact_done, sched_udid, booted_done, std_udid):
        (sim_root / udid).mkdir(parents=True)
        (sim_root / udid / "data.bin").write_bytes(b"x" * 4096)

    calls: list[list[str]] = []

    def fake_simctl(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "list" in cmd:
            payload = {
                "devices": {
                    "com.apple.CoreSimulator.SimRuntime.iOS-27-2": [
                        {"udid": done_udid, "name": "gsc-t_fc8b579f", "state": "Shutdown"},
                        {"udid": compact_done, "name": "ferro-t0093d6c4-iphone", "state": "Shutdown"},
                        {"udid": sched_udid, "name": "ferro-t41d03244-iphone", "state": "Shutdown"},
                        {"udid": booted_done, "name": "gsc-t_fc8b579f-se", "state": "Booted"},
                        {"udid": std_udid, "name": "iPhone 18 Pro", "state": "Shutdown"},
                    ]
                }
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    statuses = {
        ("golf-swing-coach", "t_fc8b579f"): "done",
        ("ferro", "t_0093d6c4"): "archived",
        ("ferro", "t_41d03244"): "scheduled",
    }
    deleted = disk_watch.delete_terminal_task_simulators(
        sim_root, "zsh", statuses, platform="darwin", runner=fake_simctl
    )
    assert [(d["udid"], d["task_id"]) for d in deleted] == [
        (done_udid, "t_fc8b579f"),
        (compact_done, "t_0093d6c4"),
    ]
    assert calls == [
        ["xcrun", "simctl", "list", "devices", "-j"],
        ["xcrun", "simctl", "delete", done_udid],
        ["xcrun", "simctl", "delete", compact_done],
    ]

    # Scheduled card sheds debug/build under pressure (shed_scheduled_build=True) while keeping root.
    ct_root = tmp_path / "cargo-targets"
    sched_ct = ct_root / "ferro-t_41d03244"
    (sched_ct / "debug" / "build" / "crate").mkdir(parents=True)
    (sched_ct / "debug" / "build" / "crate" / "out.rlib").write_bytes(b"b" * 32_768)
    (sched_ct / "debug" / "app").write_bytes(b"a" * 100)
    os.utime(sched_ct / "debug", (now - 120.0, now - 120.0))
    os.utime(sched_ct, (now - 120.0, now - 120.0))

    shed = disk_watch.clean_shared_cargo_targets(
        ct_root,
        active_rex_blob="",
        active_ps_blob="",
        max_total_gib=0.0,
        task_statuses=statuses,
        now_ts=now,
        shed_scheduled_build=True,
    )
    assert [c["worktree"] for c in shed] == ["cargo-targets/ferro-t_41d03244/debug/build"]
    assert not (sched_ct / "debug" / "build").exists()
    assert (sched_ct / "debug" / "app").is_file()

    # --sweep-only runs local cleanup without probing remotes or writing worker-disk-watch.json.
    home = tmp_path / "home"
    state_root = home / ".hermes"
    (state_root / "state").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HERMES_HOME", str(state_root))
    monkeypatch.setattr(
        disk_watch,
        "inspect_local_host",
        lambda *_a, **_kw: {
            "host": "pp-ms1",
            "used_pct": 68.0,
            "avail_gib": 290.0,
            "cleaned_targets": [{"reclaimed_gib": 5.5}],
            "deleted_simulators": [{"reclaimed_gib": 2.0}],
        },
    )
    monkeypatch.setattr(
        disk_watch,
        "discover_remote_hosts",
        lambda: (_ for _ in ()).throw(AssertionError("must not probe remotes in --sweep-only")),
    )
    assert disk_watch.main(["--sweep-only"]) == 0
    out = capsys.readouterr().out.strip()
    assert "sweep host=pp-ms1 used=68.0% avail=290.0GiB reclaimed=7.5GiB" in out
    assert "sims_deleted=1" in out
    assert not (state_root / "state" / "worker-disk-watch.json").exists()
