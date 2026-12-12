"""Unit tests for personal morning context and wiki gardener pre-filter jobs."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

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
