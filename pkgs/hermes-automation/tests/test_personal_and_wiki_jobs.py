"""Unit tests for personal morning context and wiki gardener pre-filter jobs."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from hermes_automation import approvals_digest
from hermes_automation.jobs import dot_context as dot
from hermes_automation.jobs import morning_context as morning
from hermes_automation.jobs import wiki_garden_check as garden
from hermes_automation.sync import cli as sync_cli


def test_wiki_garden_check_quiet_vs_digest_without_personal_leak(tmp_path: Path) -> None:
    wiki_dir = tmp_path / "wiki"
    (wiki_dir / "review").mkdir(parents=True)
    state_root = tmp_path / "hermes"
    state_path = state_root / "profiles" / "gardener" / "state" / "wiki-garden.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"last_check_ts": 1000.0}), encoding="utf-8")

    assert garden.run_check(wiki_dir, state_root, state_path, now_ts=1500.0) == "wakeAgent=false"

    # Populate Silver review, completed Kanban task, engineering cron output, personal cron output, and pending memory.
    (wiki_dir / "review" / "candidate.md").write_text("# Draft Proposal\n", encoding="utf-8")
    kdb = state_root / "kanban.db"
    conn = sqlite3.connect(kdb)
    try:
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, result TEXT, completed_at REAL)"
        )
        conn.execute(
            "INSERT INTO tasks VALUES ('t_done1', 'Ship watchdog fix', 'done', 'ops', 'All green', 1700.0)"
        )
        conn.commit()
    finally:
        conn.close()

    ops_cron_out = state_root / "profiles" / "ops" / "cron" / "output" / "job-ci"
    ops_cron_out.mkdir(parents=True)
    (state_root / "profiles" / "ops" / "cron" / "jobs.json").write_text(
        json.dumps({"jobs": [{"id": "job-ci", "name": "gitea-ci-watch"}]}),
        encoding="utf-8",
    )
    ops_md = ops_cron_out / "run.md"
    ops_md.write_text("# Cron\n\n## Response\n\nCI failure triaged on ferro.\n", encoding="utf-8")
    os.utime(ops_md, (1800.0, 1800.0))

    per_cron_out = state_root / "profiles" / "personal" / "cron" / "output" / "job-mail"
    per_cron_out.mkdir(parents=True)
    per_md = per_cron_out / "run.md"
    per_md.write_text("# Cron\n\n## Response\n\nPrivate dentist appointment.\n", encoding="utf-8")
    os.utime(per_md, (1800.0, 1800.0))

    ops_mem = state_root / "profiles" / "ops" / "pending" / "memory"
    ops_mem.mkdir(parents=True)
    (ops_mem / "m1.json").write_text(
        json.dumps({"id": "m1", "summary": "Avoid bare cargo test without lock", "created_at": 1750.0}),
        encoding="utf-8",
    )
    per_mem = state_root / "profiles" / "personal" / "pending" / "memory"
    per_mem.mkdir(parents=True)
    (per_mem / "p1.json").write_text(
        json.dumps({"id": "p1", "summary": "Private personal secret note", "created_at": 1750.0}),
        encoding="utf-8",
    )

    out = garden.run_check(wiki_dir, state_root, state_path, now_ts=2000.0)
    assert "candidate.md" in out
    assert "Draft Proposal" in out
    assert "Ship watchdog fix" in out
    assert "CI failure triaged on ferro." in out
    assert "Avoid bare cargo test without lock" in out
    assert "Private dentist appointment" not in out
    assert "Private personal secret note" not in out
    assert "Profiles with new active sessions since last check" not in out
    assert "Do not call session_search on other profiles" in out


def test_approvals_digest_cli_and_silent_empty(tmp_path: Path, capsys: object) -> None:
    empty_root = tmp_path / "empty"
    empty_root.mkdir()
    assert approvals_digest.main(["--state-root", str(empty_root), "--no-wiki"]) == 0
    assert capsys.readouterr().out == ""  # type: ignore[union-attr]

    ops_sk = tmp_path / "profiles" / "ops" / "pending" / "skills"
    ops_sk.mkdir(parents=True)
    for idx in (1, 2):
        (ops_sk / f"s{idx}.json").write_text(
            json.dumps(
                {
                    "id": f"s{idx}",
                    "subsystem": "skills",
                    "summary": "Improve sdlc-review checklist",
                    "created_at": 1000 + idx,
                    "payload": {"operations": [{"name": "sdlc-review", "action": "patch"}]},
                }
            ),
            encoding="utf-8",
        )
    assert (
        sync_cli.main(
            ["approvals-digest", "--state-root", str(tmp_path), "--no-wiki"],
        )
        == 0
    )
    md_out = capsys.readouterr().out  # type: ignore[union-attr]
    assert "sdlc-review" in md_out
    assert "2 file(s)" in md_out
    assert "\u2014" not in md_out

    assert (
        sync_cli.main(
            ["approvals-digest", "--state-root", str(tmp_path), "--no-wiki", "--json"],
        )
        == 0
    )
    parsed = json.loads(capsys.readouterr().out)  # type: ignore[union-attr]
    assert parsed["raw_skills"] == 2
    assert parsed["group_count"] == 1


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
