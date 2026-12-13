"""Unit tests for personal morning context and wiki gardener pre-filter jobs."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from hermes_automation.jobs import dot_context as dot
from hermes_automation.jobs import morning_context as morning
from hermes_automation.jobs import wiki_garden_check as garden


def _create_sessions_db(path: Path, started_at: float, message_count: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                started_at REAL NOT NULL,
                last_activity_at REAL,
                hidden INTEGER DEFAULT 0,
                message_count INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            "INSERT INTO sessions (id, started_at, last_activity_at, hidden, message_count) "
            "VALUES (?, ?, ?, 0, ?)",
            ("s1", started_at, started_at, message_count),
        )
        conn.commit()
    finally:
        conn.close()


def test_wiki_garden_check_quiet_vs_actionable(tmp_path: Path) -> None:
    wiki_dir = tmp_path / "wiki"
    (wiki_dir / "review").mkdir(parents=True)
    state_root = tmp_path / "hermes"
    state_path = state_root / "profiles" / "gardener" / "state" / "wiki-garden.json"
    _create_sessions_db(state_root / "state.db", started_at=500.0)

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"last_check_ts": 1000.0}), encoding="utf-8")

    assert garden.run_check(wiki_dir, state_root, state_path, now_ts=1500.0) == "wakeAgent=false"

    (wiki_dir / "review" / "candidate.md").write_text("# Draft\n", encoding="utf-8")
    _create_sessions_db(state_root / "profiles" / "ops" / "state.db", started_at=1600.0)
    out = garden.run_check(wiki_dir, state_root, state_path, now_ts=2000.0)
    assert "candidate.md" in out
    assert "ops=1" in out


def test_morning_context_collects_kanban_wiki_and_gitea(tmp_path: Path) -> None:
    (tmp_path / "wiki" / "review").mkdir(parents=True)
    (tmp_path / "wiki" / "review" / "proposal.md").write_text("# P", encoding="utf-8")

    conn = sqlite3.connect(tmp_path / "kanban.db")
    try:
        conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, updated_at REAL)")
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
            ("k1", "Approve migration", "review", "personal", 1_700_000_000.0),
        )
        conn.commit()
    finally:
        conn.close()

    ctx = morning.build_context(
        tmp_path,
        tmp_path / "wiki",
        ["pperanich/feed-me"],
        fetcher=lambda _r: {
            "issues": [{"number": 40, "title": "Prod hold"}],
            "pulls": [{"number": 77, "title": "Add metrics"}],
        },
    )
    assert "Approve migration" in ctx
    assert "proposal.md" in ctx
    assert "PR #77" in ctx
    assert "issue #40" in ctx


def test_dot_context_filters_silent_and_old_notices(tmp_path: Path) -> None:
    now = 1_797_170_400.0  # 2026-12-13 09:00 EST
    prof_cron = tmp_path / "profiles" / "personal" / "cron"
    out_dir = prof_cron / "output" / "job-dot"
    out_dir.mkdir(parents=True)
    (prof_cron / "jobs.json").write_text(
        json.dumps({"jobs": [{"id": "job-dot", "name": "dot-proactive-scan"}]}),
        encoding="utf-8",
    )

    # Silent run should be excluded.
    silent_file = out_dir / "2026-12-13_08-00-00.md"
    silent_file.write_text("# Cron\n\n## Response\n\n[SILENT]\n", encoding="utf-8")
    os.utime(silent_file, (now - 3600, now - 3600))

    # Recent non-silent run should appear.
    recent_file = out_dir / "2026-12-12_10-25-00.md"
    recent_file.write_text(
        "# Cron\n\n## Response\n\nThree holiday flights on Syd + Presto look an hour early.\n",
        encoding="utf-8",
    )
    os.utime(recent_file, (now - 86400, now - 86400))

    # Older than 7d should be excluded.
    old_file = out_dir / "2026-12-01_10-00-00.md"
    old_file.write_text("# Cron\n\n## Response\n\nOld notice outside lookback window.\n", encoding="utf-8")
    os.utime(old_file, (now - 10 * 86400, now - 10 * 86400))

    ctx = dot.build_dot_context(tmp_path, tmp_path / "wiki", now_ts=now)
    assert "dot-proactive-scan" in ctx
    assert "Three holiday flights on Syd + Presto look an hour early." in ctx
    assert "Old notice outside lookback window" not in ctx
    assert "[SILENT]" not in ctx
    assert "2026-12-13T00:00:00-05:00" in ctx
    assert "2027-01-03T23:59:59-05:00" in ctx
    assert "\u2014" not in ctx
