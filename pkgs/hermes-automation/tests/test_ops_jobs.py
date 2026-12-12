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
