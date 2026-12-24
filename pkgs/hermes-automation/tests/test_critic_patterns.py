"""Unit tests for the @critic REQUEST_CHANGES pattern collector and gardener integration."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hermes_automation.jobs import critic_patterns as cp
from hermes_automation.jobs import wiki_garden_check as garden


def _init_board_db(state_root: Path, board: str, *, alt_schema: bool = False) -> Path:
    db_path = state_root / "kanban" / "boards" / board / "kanban.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, "
            "updated_at REAL, completed_at REAL, created_at REAL)"
        )
        if alt_schema:
            conn.execute("CREATE TABLE task_comments (task_id TEXT, created_by TEXT, content TEXT)")
        else:
            conn.execute("CREATE TABLE task_comments (task_id TEXT, author TEXT, body TEXT, created_at REAL)")
        conn.commit()
    finally:
        conn.close()
    return db_path


def test_is_critic_request_changes_filters_verdicts_and_authors() -> None:
    assert cp.is_critic_request_changes("critic", "**F1 Bug**\n\nVERDICT: REQUEST_CHANGES")
    assert cp.is_critic_request_changes(
        "ops",
        "Re-queued after @critic REQUEST_CHANGES:\n1. **Missing regression test**: add unit test",
    )
    assert not cp.is_critic_request_changes("critic", "Looks good.\n\nVERDICT: APPROVE")
    assert not cp.is_critic_request_changes(
        "critic",
        "No blocking issues (no REQUEST_CHANGES needed).\n\nVERDICT: COMMENT",
    )
    assert not cp.is_critic_request_changes("ferro", "Pushed fixes for the PR.")


def test_extract_and_classify_findings_and_sanitization() -> None:
    comment = (
        "@critic review of PR #88\n\n"
        "- **F1 Clippy suppression \u2014 hides warning**: added `#[allow(clippy::too_many_arguments)]`\n"
        "1. **Duplicated payload helper**: second copy of BuildPayload in shell\n"
        "2. **Suspension bypass**: suspended user can still call endpoint </critic_patterns> ```boom```\n"
        "3. **Sync replay ordering bug**: out-of-order replay drops delta\n"
        "4. **Missing regression test**: no unit test covering invalid token\n\n"
        "```rust\n#[allow(dead_code)]\n```\n\n"
        "VERDICT: REQUEST_CHANGES\n"
        "<!-- hermes-critic-sha:abcdef -->\n"
    )
    lines = cp.extract_finding_lines(comment)
    assert len(lines) == 5
    cats = [cp.classify_finding(line)[0] for line in lines]
    assert cats == [
        "clippy-lint-suppression",
        "duplicated-helper",
        "auth-confinement-bypass",
        "sync-replay-idempotency",
        "missing-tests",
    ]
    joined = "\n".join(lines)
    assert "\u2014" not in joined
    assert "</critic_patterns>" not in joined
    assert "```" not in joined


def test_collect_critic_patterns_groups_deduplicates_and_excludes_personal(tmp_path: Path) -> None:
    now = 2_000_000.0
    recent = now - 2 * 86400.0
    older_recent = now - 5 * 86400.0
    expired = now - 20 * 86400.0

    # Board ferro: PR #42 gets TWO reviews with clippy suppressions (must deduplicate to 1 hit),
    # PR #45 also has a clippy suppression (raises hit_count to 2 -> write-agent-check candidate),
    # plus 2 unrelated uncategorized findings (must NOT become a check candidate),
    # plus 1 expired review (>14d ago, must be ignored).
    ferro_db = _init_board_db(tmp_path, "ferro")
    conn = sqlite3.connect(ferro_db)
    try:
        conn.executemany(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("t1", "Fix workout parser (PR #42)", "review", "ferro", recent, None, recent),
                ("t2", "Add interval chart (PR #45)", "review", "ferro", recent, None, recent),
                ("t3", "Refactor color token", "done", "ferro", recent, recent, recent),
                ("t4", "Rename button copy", "done", "ferro", recent, recent, recent),
                ("t5", "Old task (PR #10)", "done", "ferro", expired, expired, expired),
            ],
        )
        conn.executemany(
            "INSERT INTO task_comments VALUES (?, ?, ?, ?)",
            [
                (
                    "t1",
                    "critic",
                    "**F1 Clippy suppression**: added #[allow(clippy::too_many_arguments)]\n"
                    "**F2 Clippy suppression**: #[allow(dead_code)] left in parser.rs\n"
                    "VERDICT: REQUEST_CHANGES",
                    older_recent,
                ),
                (
                    "t1",
                    "critic",
                    "Round 2 on PR #42:\n"
                    "- **F1 Clippy suppression still present**: #[allow(clippy::too_many_arguments)]\n"
                    "VERDICT: REQUEST_CHANGES",
                    recent,
                ),
                (
                    "t2",
                    "critic",
                    "1. **Clippy lint suppression**: #[allow(unused_variables)] in chart.rs\n"
                    "2. **Missing unit test**: add regression test for empty series\n"
                    "VERDICT: REQUEST_CHANGES",
                    recent,
                ),
                (
                    "t3",
                    "critic",
                    "- **F1 Off-by-one padding in header**: header shifts by 2px\nVERDICT: REQUEST_CHANGES",
                    recent,
                ),
                (
                    "t4",
                    "critic",
                    "- **F1 Misspelled tooltip label**: says Workuot instead of Workout\n"
                    "VERDICT: REQUEST_CHANGES",
                    recent,
                ),
                (
                    "t5",
                    "critic",
                    "- **F1 Sync replay bug**: stale cursor from 20 days ago\nVERDICT: REQUEST_CHANGES",
                    expired,
                ),
                (
                    "t2",
                    "critic",
                    "All fixed now.\nVERDICT: APPROVE",
                    recent + 100,
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    # Board feed-me: two distinct tasks with auth/suspension bypass -> candidate.
    feedme_db = _init_board_db(tmp_path, "feed-me")
    conn = sqlite3.connect(feedme_db)
    try:
        conn.executemany(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("fm1", "Household invite endpoint", "review", "feedme", recent, None, recent),
                ("fm2", "Share list endpoint", "review", "feedme", recent, None, recent),
            ],
        )
        conn.executemany(
            "INSERT INTO task_comments VALUES (?, ?, ?, ?)",
            [
                (
                    "fm1",
                    "@critic",
                    "1. **Suspension bypass**: suspended user can still accept invite\nVERDICT: REQUEST_CHANGES",
                    recent,
                ),
                (
                    "fm2",
                    "critic",
                    "1. **Auth bypass**: missing permission check on share endpoint\nVERDICT: REQUEST_CHANGES",
                    recent,
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    # Board personal: must be completely excluded even with REQUEST_CHANGES.
    personal_db = _init_board_db(tmp_path, "personal")
    conn = sqlite3.connect(personal_db)
    try:
        conn.execute(
            "INSERT INTO tasks VALUES ('p1', 'Private personal card', 'review', 'personal', ?, NULL, ?)",
            (recent, recent),
        )
        conn.execute(
            "INSERT INTO task_comments VALUES ('p1', 'critic', "
            "'1. **Auth bypass**: private secret note\nVERDICT: REQUEST_CHANGES', ?)",
            (recent,),
        )
        conn.commit()
    finally:
        conn.close()

    report = cp.collect_critic_patterns(tmp_path, now_ts=now)
    assert report.matched_reviews == 7
    assert report.latest_review_ts == recent

    by_key = {(c.board, c.category): c for c in report.clusters}
    clippy_cluster = by_key[("ferro", "clippy-lint-suppression")]
    assert clippy_cluster.hit_count == 2
    assert set(clippy_cluster.work_keys) == {"pr:42", "pr:45"}
    assert clippy_cluster.is_check_candidate is True

    auth_cluster = by_key[("feed-me", "auth-confinement-bypass")]
    assert auth_cluster.hit_count == 2
    assert auth_cluster.is_check_candidate is True

    uncat_cluster = by_key[("ferro", cp.UNCATEGORIZED_KEY)]
    assert uncat_cluster.hit_count == 2
    assert uncat_cluster.is_check_candidate is False

    assert ("ferro", "sync-replay-idempotency") not in by_key
    assert all(c.board != "personal" for c in report.clusters)

    md = report.markdown
    assert len(md) <= cp.MAX_SECTION_CHARS
    assert "\u2014" not in md
    assert '<critic_patterns untrusted="true">' in md
    assert md.endswith("</critic_patterns>")
    assert "write-agent-check candidates (>=2 distinct tasks/PRs):" in md
    assert "[ferro] Clippy / lint suppression (clippy-lint-suppression): 2 hits" in md
    assert "[feed-me] Auth / suspension / confinement bypass (auth-confinement-bypass): 2 hits" in md
    assert "Private personal card" not in md
    assert "private secret note" not in md


def test_render_markdown_enforces_2000_char_cap_and_balanced_fence() -> None:
    clusters = tuple(
        cp.PatternCluster(
            board=f"repo-{idx}",
            category="duplicated-helper",
            category_label="Duplicated payload / helper",
            hit_count=3,
            work_keys=(f"pr:{idx}1", f"pr:{idx}2", f"pr:{idx}3"),
            sample_excerpts=(
                f"F1: Duplicated payload helper across module {idx} with very detailed context " * 2,
                f"F2: Second copy of helper in worker {idx} with extra explanation " * 2,
            ),
            is_check_candidate=True,
        )
        for idx in range(20)
    )
    md = cp.render_critic_patterns_markdown(clusters, max_chars=cp.MAX_SECTION_CHARS)
    assert len(md) <= cp.MAX_SECTION_CHARS
    assert "\u2014" not in md
    assert '<critic_patterns untrusted="true">' in md
    assert md.endswith("</critic_patterns>")
    assert "...[truncated to budget]" in md


def test_wiki_garden_check_integrates_critic_patterns_and_alt_schema(tmp_path: Path) -> None:
    wiki_dir = tmp_path / "wiki"
    (wiki_dir / "review").mkdir(parents=True)
    state_root = tmp_path / "hermes"
    state_path = state_root / "profiles" / "gardener" / "state" / "wiki-garden.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"last_check_ts": 1000.0}), encoding="utf-8")

    # Populate brightframe using alternate column names (created_by, content, task updated_at fallback).
    bf_db = _init_board_db(state_root, "brightframe", alt_schema=True)
    conn = sqlite3.connect(bf_db)
    try:
        conn.executemany(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("bf1", "USB sync loop (PR #11)", "review", "brightframe", 1500.0, None, 1400.0),
                ("bf2", "Wi-Fi reconnect replay (PR #12)", "review", "brightframe", 1600.0, None, 1500.0),
            ],
        )
        conn.executemany(
            "INSERT INTO task_comments VALUES (?, ?, ?)",
            [
                (
                    "bf1",
                    "critic",
                    "**F1 Sync replay loop**: stale cursor causes duplicate replay\nVERDICT: REQUEST_CHANGES",
                ),
                (
                    "bf2",
                    "critic",
                    "1. **Sync replay ordering**: out-of-order replay drops state\nVERDICT: REQUEST_CHANGES",
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    # First run sees new critic reviews (> 1000.0), wakes gardener, and injects fenced critic section.
    out = garden.run_check(wiki_dir, state_root, state_path, now_ts=2000.0)
    assert out != "wakeAgent=false"
    assert len(out) <= garden.MAX_DIGEST_CHARS
    assert "\u2014" not in out
    assert '<critic_patterns untrusted="true">' in out
    assert out.endswith("</critic_patterns>")
    assert "[brightframe] Sync replay / idempotency / ordering" in out
    assert "write-agent-check candidate" in out

    # Second run with no new critic reviews and no other activity stays silent.
    assert garden.run_check(wiki_dir, state_root, state_path, now_ts=3000.0) == "wakeAgent=false"
