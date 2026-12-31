"""Unit tests for Gitea-backed Hermes automation jobs."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from hermes_automation.jobs import gitea_ci_watch as ci
from hermes_automation.jobs import gitea_pr_critic as critic
from hermes_automation.jobs import gitea_weekly_digest as weekly


def test_gitea_ci_watch_bootstrap_quiet_and_delta(tmp_path: Path) -> None:
    state_path = tmp_path / "state" / "gitea-ci-watch.json"
    sample: dict[str, Any] = {
        "runs": [
            {
                "id": 10,
                "status": "failure",
                "display_title": "CI",
                "head_branch": "main",
                "head_sha": "abcdef1234",
                "html_url": "https://gitea.example/runs/10",
            }
        ],
        "pulls": [
            {
                "number": 3,
                "title": "Existing PR",
                "updated_at": "2026-12-09T10:00:00Z",
                "user": {"login": "hermes-bot"},
                "html_url": "https://gitea.example/pulls/3",
            }
        ],
    }

    assert ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=lambda _r: sample) == ""
    assert state_path.is_file()
    assert ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=lambda _r: sample) == ""

    updated: dict[str, Any] = {
        "runs": [
            {
                "id": 11,
                "status": "failure",
                "display_title": "Lint",
                "head_branch": "feat/x",
                "head_sha": "1234567890",
                "html_url": "https://gitea.example/runs/11",
            },
            sample["runs"][0],
        ],
        "pulls": [
            {
                "number": 3,
                "title": "Existing PR",
                "updated_at": "2026-12-09T11:00:00Z",
                "user": {"login": "hermes-bot"},
                "html_url": "https://gitea.example/pulls/3",
            }
        ],
    }
    out = ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=lambda _r: updated)
    assert "run #11" in out
    assert "run #10" not in out
    # Routine open-PR updates are omitted unless explicitly enabled.
    assert "PR #3" not in out

    # Explicit opt-in still reports updated open PRs.
    updated_pr_only: dict[str, Any] = {
        "runs": updated["runs"],
        "pulls": [
            {
                "number": 3,
                "title": "Existing PR",
                "updated_at": "2026-12-09T12:00:00Z",
                "user": {"login": "hermes-bot"},
                "html_url": "https://gitea.example/pulls/3",
            }
        ],
    }
    assert ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=lambda _r: updated_pr_only) == ""
    updated_pr_opt_in = {
        "runs": updated["runs"],
        "pulls": [
            {
                "number": 3,
                "title": "Existing PR",
                "updated_at": "2026-12-09T13:00:00Z",
                "user": {"login": "hermes-bot"},
                "html_url": "https://gitea.example/pulls/3",
            }
        ],
    }
    out_opt_in = ci.run_watch(
        ["pperanich/dotfiles"], state_path, fetcher=lambda _r: updated_pr_opt_in, report_open_prs=True
    )
    assert "PR #3" in out_opt_in


def test_gitea_ci_watch_surfaces_fetcher_error(tmp_path: Path) -> None:
    state_path = tmp_path / "gitea-ci-watch.json"

    def boom(_repo: str) -> dict[str, Any]:
        raise RuntimeError("gitea unreachable")

    out = ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=boom)
    assert "Gitea Watch Errors" in out
    assert "gitea unreachable" in out


def test_gitea_ci_watch_detects_completed_failure_conclusion(tmp_path: Path) -> None:
    state_path = tmp_path / "gitea-ci-watch.json"
    initial = {"runs": [], "pulls": []}
    assert ci.run_watch(["pperanich/passage"], state_path, fetcher=lambda _r: initial) == ""

    failed = {
        "runs": [
            {
                "id": 1444,
                "status": "completed",
                "conclusion": "failure",
                "display_title": "CI",
                "head_branch": "main",
                "head_sha": "8377211c5370",
                "html_url": "https://gitea.example/runs/1444",
            }
        ],
        "pulls": [],
    }
    out = ci.run_watch(["pperanich/passage"], state_path, fetcher=lambda _r: failed)
    assert "run #1444" in out
    assert "`failure`" in out

    # Superseded cancelled runs (from cancel-in-progress) must not alert as failures.
    cancelled = {
        "runs": [
            {
                "id": 1502,
                "status": "completed",
                "conclusion": "cancelled",
                "display_title": "Docs",
                "head_branch": "main",
                "head_sha": "9f4a2c8",
            }
        ],
        "pulls": [],
    }
    assert ci.run_watch(["pperanich/passage"], state_path, fetcher=lambda _r: cancelled) == ""


def test_fetch_repo_prefers_main_commit_status_over_cancelled_run() -> None:
    class FakeClient:
        def get_json(self, path: str, timeout: float = 15.0) -> Any:
            if path.endswith("/branches/main"):
                return {"commit": {"id": "e7a254f0"}}
            if path.endswith("/commits/e7a254f0/status"):
                return {
                    "state": "pending",
                    "statuses": [{"context": "CI / Rust", "status": "pending"}],
                }
            if "/actions/runs" in path:
                return {
                    "workflow_runs": [
                        {
                            "id": 1502,
                            "status": "completed",
                            "conclusion": "cancelled",
                            "event": "push",
                            "head_sha": "9f4a2c8",
                        }
                    ]
                }
            return []

    data = ci.fetch_repo("pperanich/fuji-recipe-lab", client=FakeClient())  # type: ignore[arg-type]
    assert data["main_health"]["state"] == "pending"
    assert data["main_health"]["sha"] == "e7a254f0"


def _init_board_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE tasks (id TEXT, title TEXT, body TEXT, result TEXT, status TEXT, assignee TEXT, created_at REAL)"
    )
    conn.execute("CREATE TABLE task_comments (task_id TEXT, body TEXT)")
    conn.execute("CREATE TABLE task_events (task_id TEXT, event_type TEXT, payload TEXT)")
    conn.commit()
    return conn


def test_gitea_ci_watch_reconciles_queued_merges(tmp_path: Path) -> None:
    state_root = tmp_path / "hermes"
    db = state_root / "kanban" / "boards" / "passage" / "kanban.db"
    conn = _init_board_db(db)
    try:
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("t_merged", "Merged PR", "", "", "scheduled", "critic", 100.0),
        )
        conn.execute(
            "INSERT INTO task_comments VALUES (?, ?)",
            ("t_merged", "Waiting <!-- hermes-queued-merge: repo=pperanich/passage pr=1 sha=aaaa1111 -->"),
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("t_failed", "Failed PR", "", "", "scheduled", "critic", 100.0),
        )
        conn.execute(
            "INSERT INTO task_comments VALUES (?, ?)",
            ("t_failed", "Waiting <!-- hermes-queued-merge: repo=pperanich/passage pr=2 sha=bbbb2222 -->"),
        )
        conn.execute(
            "INSERT INTO task_events VALUES (?, ?, ?)",
            ("t_failed", "review_requested", json.dumps({"previous_assignee": "passage"})),
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("t_pending", "Pending PR", "", "", "blocked", "critic", 100.0),
        )
        conn.execute(
            "INSERT INTO task_comments VALUES (?, ?)",
            ("t_pending", "Queued <!-- hermes-queued-merge: repo=pperanich/passage pr=3 sha=cccc3333 -->"),
        )
        conn.commit()
    finally:
        conn.close()

    pr_map = {
        ("pperanich/passage", 1): {
            "state": "closed",
            "merged": True,
            "mergeable": True,
            "head_sha": "aaaa1111deadbeef",
            "ci_state": "success",
            "failed_contexts": [],
        },
        ("pperanich/passage", 2): {
            "state": "open",
            "merged": False,
            "mergeable": True,
            "head_sha": "bbbb2222deadbeef",
            "ci_state": "failure",
            "failed_contexts": ["CI / Tests (server) (pull_request)"],
        },
        ("pperanich/passage", 3): {
            "state": "open",
            "merged": False,
            "mergeable": True,
            "head_sha": "cccc3333deadbeef",
            "ci_state": "pending",
            "failed_contexts": [],
        },
    }
    calls: list[tuple[str, list[str]]] = []

    def fake_runner(board: str, args: list[str] | tuple[str, ...]) -> tuple[bool, str]:
        calls.append((board, list(args)))
        return True, "ok"

    actions = ci.reconcile_queued_merges(
        state_root,
        pr_fetcher=lambda r, n: pr_map[(r, n)],
        kanban_runner=fake_runner,
    )
    assert any("Completed `[passage]` #t_merged" in a for a in actions)
    assert any("Reopened `[passage]` #t_failed -> `passage`" in a for a in actions)
    assert any("Parked `[passage]` #t_pending in `scheduled`" in a for a in actions)

    assert ("passage", ["unblock", "t_merged", "--reason", "Merged pperanich/passage#1"]) in calls
    assert (
        "passage",
        [
            "complete",
            "--force",
            "t_merged",
            "--metadata",
            json.dumps(
                {
                    "merged_sha": "aaaa1111deadbeef",
                    "published_pr": "https://gitea.prestonperanich.com/pperanich/passage/pulls/1",
                },
                sort_keys=True,
            ),
            "--result",
            "Merged PR #1 (aaaa111) on pperanich/passage",
        ],
    ) in calls
    assert ("passage", ["assign", "t_failed", "passage"]) in calls
    assert any(b == "passage" and a[:2] == ["unblock", "t_failed"] for b, a in calls)
    assert any(b == "passage" and a[:2] == ["schedule", "t_pending"] for b, a in calls)


def test_gitea_ci_watch_red_main_circuit_breaker_and_serialized_recovery(tmp_path: Path) -> None:
    state_root = tmp_path / "hermes"
    state_path = tmp_path / "gitea-ci-watch.json"
    health_path = state_root / "state" / "gitea-main-health.json"
    db = state_root / "kanban" / "boards" / "passage" / "kanban.db"
    conn = _init_board_db(db)
    try:
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("t_feat", "feat: add desk streaming", "", "", "todo", "passage", 100.0),
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("t_ci", "fix(ci): increase docker /dev/shm size", "", "", "todo", "passage", 100.0),
        )
        conn.commit()
    finally:
        conn.close()

    calls: list[tuple[str, list[str]]] = []

    def fake_runner(board: str, args: list[str] | tuple[str, ...]) -> tuple[bool, str]:
        calls.append((board, list(args)))
        return True, "ok"

    red_data = {
        "runs": [
            {
                "id": 1444,
                "status": "completed",
                "conclusion": "failure",
                "event": "push",
                "head_branch": "main",
                "head_sha": "8377211",
                "html_url": "https://gitea.example/runs/1444",
            }
        ],
        "pulls": [],
        "main_health": {
            "state": "red",
            "sha": "8377211c5370",
            "run_id": 1444,
            "run_url": "https://gitea.example/runs/1444",
        },
    }
    out_red = ci.run_watch(
        ["pperanich/passage"],
        state_path,
        fetcher=lambda _r: red_data,
        state_root=state_root,
        health_path=health_path,
        kanban_runner=fake_runner,
        board_repos={"pperanich/passage": "passage"},
        now_ts=1_700_000_000.0,
    )
    assert "Red-`main` circuit breaker paused 1 feature card(s)" in out_red
    # Feature card paused; CI fix card spared.
    assert any(b == "passage" and a[:2] == ["schedule", "t_feat"] for b, a in calls)
    assert not any(b == "passage" and len(a) >= 2 and a[1] == "t_ci" for b, a in calls)
    persisted = json.loads(health_path.read_text(encoding="utf-8"))
    assert persisted["repos"]["pperanich/passage"]["state"] == "red"

    # Simulate t_feat now being scheduled with red-main marker, then main turning green with 2 stale PRs.
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE tasks SET status = 'scheduled' WHERE id = 't_feat'")
        conn.execute(
            "INSERT INTO task_comments VALUES (?, ?)",
            ("t_feat", "Paused <!-- hermes-red-main-pause: repo=pperanich/passage sha=8377211c5370 -->"),
        )
        conn.commit()
    finally:
        conn.close()

    calls.clear()
    green_data = {
        "runs": [],
        "pulls": [
            {
                "number": 2,
                "draft": False,
                "title": "Second PR",
                "base": {"sha": "8377211c5370"},
                "updated_at": "2026-12-13T20:00:00Z",
            },
            {
                "number": 1,
                "draft": False,
                "title": "Oldest PR",
                "base": {"sha": "8377211c5370"},
                "updated_at": "2026-12-13T19:00:00Z",
            },
        ],
        "main_health": {
            "state": "green",
            "sha": "9999999aaaaa",
            "run_id": 1466,
            "run_url": "https://gitea.example/runs/1466",
        },
    }
    out_green = ci.run_watch(
        ["pperanich/passage"],
        state_path,
        fetcher=lambda _r: green_data,
        state_root=state_root,
        health_path=health_path,
        kanban_runner=fake_runner,
        board_repos={"pperanich/passage": "passage"},
        now_ts=1_700_001_000.0,
    )
    assert "Green-`main` recovery unblocked 1 paused card(s)" in out_green
    assert "[POST-RECOVERY DRAIN]" in out_green
    assert "PR #1 first" in out_green
    assert "PR #2 first" not in out_green
    assert any(b == "passage" and a[:2] == ["unblock", "t_feat"] for b, a in calls)


def test_gitea_weekly_digest_filters_merged_and_stale(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    wt_dir = tmp_path / "worktrees"
    (wt_dir / "feat-a").mkdir(parents=True)
    (wt_dir / "feat-a" / "README.md").write_text("hello", encoding="utf-8")

    digest = weekly.summarize_weekly(
        ["pperanich/dotfiles"],
        fetcher=lambda _r: {
            "closed_prs": [
                {"number": 9, "merged": True, "merged_at": "2027-01-14T00:00:00Z", "title": "Ship it"},
                {"number": 8, "merged": True, "merged_at": "2025-01-01T00:00:00Z", "title": "Too old"},
                {"number": 7, "merged": False, "merged_at": "2027-01-14T00:00:00Z", "title": "Closed"},
            ],
            "open_prs": [
                {"number": 12, "title": "WIP PR", "updated_at": "2027-01-14T12:00:00Z"},
            ],
            "open_issues": [
                {"number": 40, "title": "Old issue", "updated_at": "2027-01-01T00:00:00Z"},
                {"number": 41, "title": "Is a PR", "updated_at": "2027-01-01T00:00:00Z", "pull_request": {}},
            ],
        },
        worktrees_dir=wt_dir,
        now_ts=now,
    )
    assert "Weekly Gitea & Worktree Digest" in digest
    assert "#9: Ship it" in digest
    assert "Too old" not in digest
    assert "PR #12" in digest
    assert "#40" in digest
    assert "Is a PR" not in digest
    assert "`feat-a`" in digest


def test_gitea_pr_critic_skips_draft_and_marker_and_posts_once(tmp_path: Path) -> None:
    state_path = tmp_path / "pr-reviews.json"
    posted: list[tuple[str, int, dict[str, Any]]] = []
    prs = [
        {"number": 1, "title": "WIP: draft", "draft": True, "head": {"sha": "aaa"}, "_review_bodies": []},
        {
            "number": 2,
            "title": "Already reviewed",
            "draft": False,
            "head": {"sha": "bbb"},
            "_review_bodies": ["LGTM\n\n<!-- hermes-critic-sha:bbb -->"],
        },
        {
            "number": 3,
            "title": "Fix race",
            "draft": False,
            "head": {"sha": "ccc1234567"},
            "html_url": "https://gitea.example/pulls/3",
            "_review_bodies": [],
        },
    ]

    out = critic.run_critic_sweep(
        ["pperanich/feed-me"],
        state_path,
        tmp_path,
        list_prs=lambda _r: prs,
        fetch_bundle=lambda _r, n, _s: {
            "pr": {
                "number": n,
                "title": "Fix race",
                "head": {"ref": "fix", "sha": "ccc1234567"},
                "base": {"ref": "main"},
            },
            "files": [{"filename": "a.rs", "status": "modified", "additions": 3, "deletions": 1}],
            "diff": "+let x = 1;",
            "status": {"state": "success"},
        },
        reviewer=lambda _p: "Found race condition in a.rs.\n\nVERDICT: REQUEST_CHANGES",
        post_review=lambda r, n, payload: posted.append((r, n, payload)) or {},
    )
    assert len(posted) == 1
    assert posted[0][1] == 3
    assert posted[0][2]["event"] == "REQUEST_CHANGES"
    assert "<!-- hermes-critic-sha:ccc1234567 -->" in posted[0][2]["body"]
    assert "PR #3" in out

    # Second sweep with identical SHA stays completely silent.
    out2 = critic.run_critic_sweep(
        ["pperanich/feed-me"],
        state_path,
        tmp_path,
        list_prs=lambda _r: prs,
        fetch_bundle=lambda *_a: pytest.fail("should not refetch"),
        reviewer=lambda *_a: pytest.fail("should not review again"),
        post_review=lambda *_a: pytest.fail("should not repost"),
    )
    assert out2 == ""


def test_gitea_pr_critic_reply_extraction_and_never_auto_approve() -> None:
    raw = "Query: hi\n────\n☤ Hermes\nLooks clean.\n\nVERDICT: APPROVE\n────────\nResume this session with:"
    reply = critic.extract_hermes_reply(raw)
    assert reply == "Looks clean.\n\nVERDICT: APPROVE"
    assert critic.parse_verdict(reply) == "COMMENT"
    assert critic.is_draft_pr({"title": "[WIP] Experiment", "draft": False}) is True


def test_gitea_pr_critic_skips_bot_prs_and_throttles_repeat_errors(tmp_path: Path) -> None:
    state_path = tmp_path / "pr-reviews.json"
    calls: list[int] = []
    prs = [
        {
            "number": 10,
            "title": "refactor: bot pr",
            "draft": False,
            "user": {"login": "hermes-bot"},
            "head": {"sha": "bot1111111"},
            "_review_bodies": [],
        },
        {
            "number": 11,
            "title": "fix: human pr",
            "draft": False,
            "user": {"login": "pperanich"},
            "head": {"sha": "hum1111111"},
            "_review_bodies": [],
        },
    ]

    def failing_reviewer(_prompt: str) -> str:
        calls.append(1)
        raise RuntimeError("critic exit 1: max turns reached")

    bundle = lambda _r, n, s: {  # noqa: E731
        "pr": {
            "number": n,
            "title": "fix: human pr",
            "head": {"ref": "fix/x", "sha": s},
            "base": {"ref": "main"},
        },
        "files": [],
        "diff": "+x",
        "status": {"state": "success"},
    }

    # First run skips hermes-bot PR #10 and records failure attempt 1/2 on human PR #11.
    out1 = critic.run_critic_sweep(
        ["pperanich/feed-me"],
        state_path,
        tmp_path,
        list_prs=lambda _r: prs,
        fetch_bundle=bundle,
        reviewer=failing_reviewer,
        post_review=lambda *_a: pytest.fail("should not post on failure"),
        now_ts=1000.0,
    )
    assert len(calls) == 1
    assert "PR #11" in out1
    assert "PR #10" not in out1

    # Immediate rerun within cooldown is completely silent and makes zero critic calls.
    out2 = critic.run_critic_sweep(
        ["pperanich/feed-me"],
        state_path,
        tmp_path,
        list_prs=lambda _r: prs,
        fetch_bundle=bundle,
        reviewer=failing_reviewer,
        post_review=lambda *_a: pytest.fail("should not post"),
        now_ts=1300.0,
    )
    assert out2 == ""
    assert len(calls) == 1

    # After cooldown, attempt 2/2 runs; subsequent runs for same SHA stay silent.
    out3 = critic.run_critic_sweep(
        ["pperanich/feed-me"],
        state_path,
        tmp_path,
        list_prs=lambda _r: prs,
        fetch_bundle=bundle,
        reviewer=failing_reviewer,
        post_review=lambda *_a: pytest.fail("should not post"),
        now_ts=5000.0,
    )
    assert len(calls) == 2
    assert "attempt 2/2" in out3

    out4 = critic.run_critic_sweep(
        ["pperanich/feed-me"],
        state_path,
        tmp_path,
        list_prs=lambda _r: prs,
        fetch_bundle=bundle,
        reviewer=failing_reviewer,
        post_review=lambda *_a: pytest.fail("should not post"),
        now_ts=10000.0,
    )
    assert out4 == ""
    assert len(calls) == 2

    # Pushing a new SHA resets the failure counter and posts cleanly.
    prs[1]["head"] = {"sha": "hum2222222"}
    posted: list[int] = []
    out5 = critic.run_critic_sweep(
        ["pperanich/feed-me"],
        state_path,
        tmp_path,
        list_prs=lambda _r: prs,
        fetch_bundle=bundle,
        reviewer=lambda _p: "Clean.\n\nVERDICT: COMMENT",
        post_review=lambda _r, n, _p: posted.append(n) or {},
        now_ts=10010.0,
    )
    assert posted == [11]
    assert "Reviewed **pperanich/feed-me** PR #11" in out5


def test_gitea_pr_critic_error_detail_uses_tail_over_prompt_echo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    long_prompt_echo = (
        "Query: Perform a fresh-context review\n" + ("x" * 600) + "\nError: max_iterations_reached(3/3)"
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(["hermes"], 1, stdout=long_prompt_echo, stderr=""),
    )
    with pytest.raises(RuntimeError, match=r"max_iterations_reached\(3/3\)") as exc_info:
        critic.invoke_critic("review PR", tmp_path)
    assert "Query:" not in str(exc_info.value)

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(
            ["hermes"], 1, stdout=long_prompt_echo, stderr="fatal: auth expired\n"
        ),
    )
    with pytest.raises(RuntimeError, match="fatal: auth expired"):
        critic.invoke_critic("review PR", tmp_path)


def test_gitea_pr_critic_lockfile_strip_and_green_ci_gate(tmp_path: Path) -> None:
    raw_diff = (
        "diff --git a/flake.lock b/flake.lock\n"
        "+huge lockfile change\n"
        "diff --git a/src/lib.rs b/src/lib.rs\n"
        "+pub fn ok() {}\n"
    )
    filtered, omitted = critic.filter_lockfile_diffs(raw_diff)
    assert omitted == ["flake.lock"]
    assert "flake.lock" not in filtered
    assert "src/lib.rs" in filtered

    prompt = critic.build_critic_prompt(
        "pperanich/ferro",
        {
            "pr": {
                "number": 5,
                "title": "feat: x",
                "head": {"ref": "feat/x", "sha": "abc1234"},
                "base": {"ref": "main"},
            },
            "files": [
                {"filename": "flake.lock", "status": "modified", "additions": 100, "deletions": 50},
                {"filename": "src/lib.rs", "status": "modified", "additions": 1, "deletions": 0},
            ],
            "omitted_lockfiles": omitted,
            "diff": filtered,
            "status": {"state": "success"},
        },
    )
    assert "**Omitted Lockfile Diffs:** `flake.lock`" in prompt
    assert "- `flake.lock` (modified, +100/-50)" in prompt

    assert critic.is_ci_green_for_review({"state": "pending", "statuses": []}) is False
    assert critic.is_ci_green_for_review({"state": "failure", "statuses": []}) is False
    assert (
        critic.is_ci_green_for_review(
            {"state": "success", "statuses": [{"context": "CI / test", "status": "skipped"}]}
        )
        is False
    )
    assert (
        critic.is_ci_green_for_review(
            {
                "state": "success",
                "statuses": [
                    {"context": "CI / lint", "status": "success"},
                    {"context": "CI / Presubmit", "status": "skipped"},
                ],
            },
            required_contexts=("CI / Presubmit",),
        )
        is False
    )
    assert (
        critic.is_ci_green_for_review(
            {"state": "success", "statuses": [{"context": "CI / Presubmit", "status": "success"}]},
            required_contexts=("CI / Presubmit",),
        )
        is True
    )

    state_path = tmp_path / "pr-reviews.json"
    prs = [
        {
            "number": 20,
            "title": "feat: pending",
            "draft": False,
            "head": {"sha": "pend111"},
            "_review_bodies": [],
        },
        {
            "number": 21,
            "title": "feat: green",
            "draft": False,
            "head": {"sha": "grn1111"},
            "_review_bodies": [],
        },
    ]
    posted: list[int] = []
    critic.run_critic_sweep(
        ["pperanich/ferro"],
        state_path,
        tmp_path,
        list_prs=lambda _r: prs,
        fetch_bundle=lambda _r, n, s: {
            "pr": {"number": n, "title": "t", "head": {"ref": "b", "sha": s}, "base": {"ref": "main"}},
            "files": [],
            "diff": "+ok",
            "status": {
                "state": "pending" if n == 20 else "success",
                "statuses": [{"context": "CI / check", "status": "pending" if n == 20 else "success"}],
            },
        },
        reviewer=lambda _p: "Clean.\n\nVERDICT: COMMENT",
        post_review=lambda _r, n, _p: posted.append(n) or {},
        require_green_ci=True,
        required_status_contexts={"pperanich/ferro": ["CI / check"]},
    )
    assert posted == [21]


def test_gitea_ci_watch_metadata_and_contract_fail_closed(tmp_path: Path) -> None:
    db_path = tmp_path / "kanban" / "boards" / "ferro" / "kanban.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, body TEXT, result TEXT, completion_contract TEXT)"
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, '', ?)",
            (
                "t_aa11bb22",
                "Queued PR task",
                "blocked",
                "ferro",
                "<!-- hermes-queued-merge: repo=pperanich/ferro pr=14 sha=b08b293aaa7bc1873607cc48e3a67aa59c26dbe0 -->",
                "pr_merged",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    calls: list[tuple[str, list[str]]] = []

    def rejecting_runner(board: str, args: list[str]) -> tuple[bool, str]:
        calls.append((board, list(args)))
        if args[0] == "complete":
            return False, "PR acceptance missing: unsupported host"
        return True, "ok"

    state_path = tmp_path / "state" / "gitea-ci-watch.json"
    out1 = ci.run_watch(
        repos=["pperanich/ferro"],
        state_path=state_path,
        fetcher=lambda _r: {"runs": [], "pulls": [], "main_health": {}, "main_commits": []},
        state_root=tmp_path,
        pr_status_fetcher=lambda _r, _n: {
            "merged": True,
            "state": "closed",
            "head_sha": "b08b293aaa7bc1873607cc48e3a67aa59c26dbe0",
            "merge_commit_sha": "a635ff9f2d6b240dda339446ae438b66d97a4282",
        },
        kanban_runner=rejecting_runner,
        gitea_base_url="https://gitea.prestonperanich.com",
        now_ts=1000.0,
    )
    assert "Contract-blocked" in out1
    complete_call = next(args for _b, args in calls if args[0] == "complete")
    assert "--metadata" in complete_call
    meta_idx = complete_call.index("--metadata") + 1
    meta = json.loads(complete_call[meta_idx])
    assert meta["published_pr"] == "https://gitea.prestonperanich.com/pperanich/ferro/pulls/14"
    assert meta["merged_sha"] == "a635ff9f2d6b240dda339446ae438b66d97a4282"
    comment_calls = [args for _b, args in calls if args[0] == "comment"]
    assert len(comment_calls) == 1
    assert "t_89c4140d" in comment_calls[0][2]

    # Second run stays silent and skips both complete and comment to avoid duplicate DB events.
    calls.clear()
    out2 = ci.run_watch(
        repos=["pperanich/ferro"],
        state_path=state_path,
        fetcher=lambda _r: {"runs": [], "pulls": [], "main_health": {}, "main_commits": []},
        state_root=tmp_path,
        pr_status_fetcher=lambda _r, _n: {
            "merged": True,
            "state": "closed",
            "head_sha": "b08b293aaa7bc1873607cc48e3a67aa59c26dbe0",
            "merge_commit_sha": "a635ff9f2d6b240dda339446ae438b66d97a4282",
        },
        kanban_runner=rejecting_runner,
        gitea_base_url="https://gitea.prestonperanich.com",
        now_ts=2000.0,
    )
    assert out2 == ""
    assert calls == []

    # A new head SHA retries completion once instead of staying stuck on the old block key.
    calls.clear()
    out3 = ci.run_watch(
        repos=["pperanich/ferro"],
        state_path=state_path,
        fetcher=lambda _r: {"runs": [], "pulls": [], "main_health": {}, "main_commits": []},
        state_root=tmp_path,
        pr_status_fetcher=lambda _r, _n: {
            "merged": True,
            "state": "closed",
            "head_sha": "c19c394bbb8cd2984718dd59f4b78bb60d37ecf1",
            "merge_commit_sha": "d746gg0g3e7c351eeb440557bf549c77e08b5393",
        },
        kanban_runner=rejecting_runner,
        gitea_base_url="https://gitea.prestonperanich.com",
        now_ts=3000.0,
    )
    assert "Contract-blocked" in out3
    assert any(args[0] == "complete" for _b, args in calls)


def test_gitea_ci_watch_reconciles_tracks_urls_and_commits_without_title_false_positives(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "kanban" / "boards" / "ferro" / "kanban.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, body TEXT, result TEXT, completion_contract TEXT)"
        )
        conn.executemany(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, '', 'local-only')",
            [
                (
                    "t_11111111",
                    "Tracked PR flag only",
                    "blocked",
                    "ferro",
                    "<!-- hermes-tracks: repo=pperanich/ferro pr=10 -->",
                ),
                (
                    "t_22222222",
                    "Tracked PR auto close",
                    "blocked",
                    "ferro",
                    "<!-- hermes-tracks: repo=pperanich/ferro pr=11 auto_complete=true -->",
                ),
                (
                    "t_33333333",
                    "Passive URL reference",
                    "blocked",
                    "ferro",
                    "Waiting on https://gitea.prestonperanich.com/pperanich/ferro/pulls/12",
                ),
                (
                    "t_44444444",
                    "Verify merged PR #13 on main",
                    "blocked",
                    "ferro",
                    "Post-merge check only, bare #13 must not trigger PR lookup.",
                ),
                (
                    "t_55555555",
                    "Antigravity commit card",
                    "blocked",
                    "ferro",
                    "Landed externally via Antigravity.",
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    calls: list[tuple[str, list[str]]] = []
    fetched_prs: list[tuple[str, int]] = []

    def fake_pr(repo: str, num: int) -> dict[str, object]:
        fetched_prs.append((repo, num))
        return {
            "merged": True,
            "state": "closed",
            "head_sha": f"deadbe{num}",
            "merge_commit_sha": f"abc123{num}",
        }

    def ok_runner(board: str, args: list[str]) -> tuple[bool, str]:
        calls.append((board, list(args)))
        return True, "ok"

    state_path = tmp_path / "state" / "gitea-ci-watch.json"
    out = ci.run_watch(
        repos=["pperanich/ferro"],
        state_path=state_path,
        fetcher=lambda _r: {
            "runs": [],
            "pulls": [],
            "main_health": {},
            "main_commits": [
                {"sha": "f00dbabe123456", "message": "fix: resolve t_55555555 cleanly"},
            ],
        },
        state_root=tmp_path,
        pr_status_fetcher=fake_pr,
        kanban_runner=ok_runner,
        gitea_base_url="https://gitea.prestonperanich.com",
        now_ts=1000.0,
    )
    assert ("pperanich/ferro", 13) not in fetched_prs
    assert "Reconcile `[ferro]` #t_11111111" in out
    assert "Completed `[ferro]` #t_22222222" in out
    assert "Reconcile `[ferro]` #t_33333333" in out
    assert "t_44444444" not in out
    assert "Reconcile `[ferro]` #t_55555555" in out

    # Repeat run deduplicates already-posted notices.
    calls.clear()
    out2 = ci.run_watch(
        repos=["pperanich/ferro"],
        state_path=state_path,
        fetcher=lambda _r: {
            "runs": [],
            "pulls": [],
            "main_health": {},
            "main_commits": [
                {"sha": "f00dbabe123456", "message": "fix: resolve t_55555555 cleanly"},
            ],
        },
        state_root=tmp_path,
        pr_status_fetcher=fake_pr,
        kanban_runner=ok_runner,
        gitea_base_url="https://gitea.prestonperanich.com",
        now_ts=2000.0,
    )
    assert "t_11111111" not in out2
    assert "t_33333333" not in out2
    assert "t_55555555" not in out2


def test_redteam_audit_watch_bootstrap_5pr_and_loc_triggers(tmp_path: Path) -> None:
    from hermes_automation.jobs import redteam_audit_watch as redteam

    assert redteam.DEFAULT_PR_THRESHOLD == 5
    assert redteam.DEFAULT_LOC_THRESHOLD == 5000

    state_path = tmp_path / "state" / "redteam-audit-watch.json"
    calls: list[tuple[str, list[str]]] = []

    def fake_runner(board: str, args: list[str]) -> tuple[bool, str]:
        calls.append((board, list(args)))
        return True, "ok"

    base_prs = [
        {"number": 1, "title": "Init", "merged_at": 100.0, "additions": 100, "deletions": 20},
    ]
    # Bootstrap run records watermark silently.
    out0 = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: base_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1000.0,
    )
    assert out0 == ""
    assert calls == []

    # 4 small merged PRs stay below default 5-PR / 5000-LOC thresholds.
    four_prs = [
        *base_prs,
        {
            "number": 2,
            "title": "feat: parser seam",
            "merged_at": 1100.0,
            "additions": 100,
            "deletions": 10,
            "base": {"sha": "1111111aaaaabbbb"},
            "merge_commit_sha": "2222222ccccdddd",
        },
        {
            "number": 3,
            "title": "fix: cache eviction",
            "merged_at": 1200.0,
            "additions": 50,
            "deletions": 5,
            "merge_commit_sha": "3333333eeeeffff",
        },
        {
            "number": 4,
            "title": "feat: streaming decoder",
            "merged_at": 1300.0,
            "additions": 80,
            "deletions": 15,
            "merge_commit_sha": "444444411112222",
        },
        {
            "number": 5,
            "title": "fix: timeout budget",
            "merged_at": 1400.0,
            "additions": 40,
            "deletions": 10,
            "merge_commit_sha": "555555533334444",
        },
    ]
    out1 = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: four_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1450.0,
    )
    assert out1 == ""
    assert calls == []

    # 5th merged PR triggers dry-run without mutating state or creating a card.
    five_prs = [
        *four_prs,
        {
            "number": 6,
            "title": "feat: worker backoff",
            "merged_at": 1500.0,
            "additions": 60,
            "deletions": 20,
            "merge_commit_sha": "666666655556666",
        },
    ]
    out_dry = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        dry_run=True,
        fetcher=lambda _r: five_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1550.0,
    )
    assert "dry-run" in out_dry
    assert "ready" in out_dry
    assert calls == []

    # Real run opens a `ready` card directly (no --triage), assigned to project profile.
    out_fire = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: five_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1600.0,
    )
    assert "opened in `[ferro]` ready" in out_fire
    assert len(calls) == 1
    board, cmd = calls[0]
    assert board == "ferro"
    assert cmd[0] == "create"
    assert "--triage" not in cmd
    assert "--initial-status" not in cmd
    assert "--parent" not in cmd
    assert cmd[cmd.index("--assignee") + 1] == "ferro"
    assert cmd[cmd.index("--idempotency-key") + 1] == "arch-review-pperanich-ferro-6"

    body = cmd[cmd.index("--body") + 1]
    assert "Commit range: `1111111aaaaa..666666655556`" in body
    assert "#2: feat: parser seam (`2222222`, +100/-10)" in body
    assert "#6: feat: worker backoff (`6666666`, +60/-20)" in body
    assert "rex-cockpit" in body
    assert "gemini-pro-orchestrator-neon" in body
    assert "Gemini Neon (XHigh)" in body
    assert "claude" in body
    assert "opus" in body
    assert "effort=xhigh" in body
    assert "chore(arch-review):" in body
    assert "mise run verify:agent" in body
    assert "Critic + CI" in body
    assert "never force-merge or bypass Critic/CI" in body
    assert "--triage" in body
    assert "wiki/learnings/" in body
    assert "<!-- hermes-arch-review: repo=pperanich/ferro max_pr=6 -->" in body

    # Repeat run stays silent because watermark advanced.
    calls.clear()
    out_after = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: five_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1700.0,
    )
    assert out_after == ""
    assert calls == []

    # Fewer than 5 PRs still trigger when combined LOC >= 5000.
    big_loc_prs = [
        *five_prs,
        {
            "number": 7,
            "title": "refactor: rewrite storage engine",
            "merged_at": 1800.0,
            "additions": 3800,
            "deletions": 1400,
            "merge_commit_sha": "777777788889999",
        },
    ]
    out_loc = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: big_loc_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1900.0,
    )
    assert "opened in `[ferro]` ready" in out_loc
    assert len(calls) == 1
    loc_body = calls[0][1][calls[0][1].index("--body") + 1]
    assert "Commit range: `777777788889~1..777777788889`" in loc_body


def test_redteam_audit_watch_skips_arch_review_prs_and_parses_gitea_payload(tmp_path: Path) -> None:
    from hermes_automation.jobs import redteam_audit_watch as redteam

    class FakeClient:
        def get_json(self, path: str, timeout: float = 15.0) -> Any:
            return [
                {
                    "number": 10,
                    "title": "chore(arch-review): simplify retry loop",
                    "merged": True,
                    "merged_at": "2026-12-20T12:00:00Z",
                    "additions": 40,
                    "deletions": 60,
                    "labels": [{"name": "arch-review"}],
                    "merge_commit_sha": "aaaa1111bbbb2222",
                    "base": {"sha": "0000111122223333"},
                },
                {
                    "number": 11,
                    "title": "Closed unmerged",
                    "merged": False,
                    "merged_at": None,
                },
            ]

    fetched = redteam.fetch_merged_prs_since("pperanich/feed-me", client=FakeClient())  # type: ignore[arg-type]
    assert len(fetched) == 1
    assert fetched[0]["labels"] == ["arch-review"]
    assert fetched[0]["merge_commit_sha"] == "aaaa1111bbbb2222"
    assert fetched[0]["base_sha"] == "0000111122223333"
    assert redteam.is_arch_review_pr(fetched[0]) is True

    state_path = tmp_path / "state" / "redteam-audit-watch.json"
    calls: list[tuple[str, list[str]]] = []

    def fake_runner(board: str, args: list[str]) -> tuple[bool, str]:
        calls.append((board, list(args)))
        return True, "ok"

    base = [{"number": 1, "title": "Init", "merged_at": 100.0, "additions": 10, "deletions": 0}]
    redteam.run_redteam_check(
        repos=["pperanich/fuji-recipe-lab"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: base,
        board_repos={"pperanich/fuji-recipe-lab": "brightframe"},
        kanban_runner=fake_runner,
        now_ts=1000.0,
    )

    # 4 feature PRs + 3 arch-review cleanup PRs (including >5000 LOC) must NOT trigger.
    mixed_prs = [
        *base,
        {"number": 2, "title": "feat: one", "merged_at": 1100.0, "additions": 20, "deletions": 5},
        {"number": 3, "title": "feat: two", "merged_at": 1200.0, "additions": 20, "deletions": 5},
        {"number": 4, "title": "feat: three", "merged_at": 1300.0, "additions": 20, "deletions": 5},
        {"number": 5, "title": "feat: four", "merged_at": 1400.0, "additions": 20, "deletions": 5},
        {
            "number": 6,
            "title": "chore(arch-review): tighten seam types",
            "merged_at": 1410.0,
            "additions": 3000,
            "deletions": 2500,
        },
        {
            "number": 7,
            "title": "refactor: dedupe codec [arch-review]",
            "merged_at": 1420.0,
            "additions": 150,
            "deletions": 100,
        },
        {
            "number": 8,
            "title": "fix: drop dead fallback",
            "merged_at": 1430.0,
            "additions": 50,
            "deletions": 80,
            "labels": [{"name": "arch-review"}],
        },
    ]
    out_skip = redteam.run_redteam_check(
        repos=["pperanich/fuji-recipe-lab"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: mixed_prs,
        board_repos={"pperanich/fuji-recipe-lab": "brightframe"},
        kanban_runner=fake_runner,
        now_ts=1500.0,
    )
    assert out_skip == ""
    assert calls == []

    # 5th real PR triggers and lists only the 5 non-review PRs, assigned to brightframe.
    mixed_prs.append(
        {"number": 9, "title": "feat: five", "merged_at": 1600.0, "additions": 30, "deletions": 10}
    )
    out_fire = redteam.run_redteam_check(
        repos=["pperanich/fuji-recipe-lab"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: mixed_prs,
        board_repos={"pperanich/fuji-recipe-lab": "brightframe"},
        kanban_runner=fake_runner,
        now_ts=1700.0,
    )
    assert "5 merged PR(s)" in out_fire
    assert len(calls) == 1
    board, cmd = calls[0]
    assert board == "brightframe"
    assert cmd[cmd.index("--assignee") + 1] == "brightframe"
    body = cmd[cmd.index("--body") + 1]
    for n in (2, 3, 4, 5, 9):
        assert f"#{n}:" in body
    for skipped in (6, 7, 8):
        assert f"#{skipped}:" not in body


def test_redteam_audit_watch_enforces_max_one_active_card_and_preserves_watermark(tmp_path: Path) -> None:
    from hermes_automation.jobs import redteam_audit_watch as redteam

    state_root = tmp_path / "hermes"
    state_path = state_root / "state" / "redteam-audit-watch.json"
    db_path = state_root / "kanban" / "boards" / "passage" / "kanban.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, body TEXT, result TEXT, status TEXT, "
            "assignee TEXT, idempotency_key TEXT)"
        )
        # Unrelated triage refactor card and another repo's review card must NOT block passage.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, '', ?, ?, ?)",
            (
                "t_refact",
                "refactor: split sync state machine",
                "Identified during arch-review. See src/sync.rs:42.",
                "triage",
                "passage",
                "",
            ),
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, '', ?, ?, ?)",
            (
                "t_other",
                "Deep Architectural Review (pperanich/ferro, 5 PRs / 500 LOC)",
                "<!-- hermes-arch-review: repo=pperanich/ferro max_pr=10 -->",
                "ready",
                "ferro",
                "arch-review-pperanich-ferro-10",
            ),
        )
        # Existing open review card for pperanich/passage holds the lock.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, '', ?, ?, ?)",
            (
                "t_open",
                "Deep Architectural Review (pperanich/passage, 5 PRs / 800 LOC)",
                "<!-- hermes-arch-review: repo=pperanich/passage max_pr=1 -->",
                "running",
                "passage",
                "arch-review-pperanich-passage-1",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    calls: list[tuple[str, list[str]]] = []

    def fake_runner(board: str, args: list[str]) -> tuple[bool, str]:
        calls.append((board, list(args)))
        return True, "ok"

    base = [{"number": 1, "title": "Init", "merged_at": 100.0, "additions": 10, "deletions": 0}]
    redteam.run_redteam_check(
        repos=["pperanich/passage"],
        state_path=state_path,
        state_root=state_root,
        fetcher=lambda _r: base,
        board_repos={"pperanich/passage": "passage"},
        kanban_runner=fake_runner,
        now_ts=1000.0,
    )

    five_new = [
        *base,
        {"number": 2, "title": "feat: a", "merged_at": 1100.0, "additions": 10, "deletions": 0},
        {"number": 3, "title": "feat: b", "merged_at": 1200.0, "additions": 10, "deletions": 0},
        {"number": 4, "title": "feat: c", "merged_at": 1300.0, "additions": 10, "deletions": 0},
        {"number": 5, "title": "feat: d", "merged_at": 1400.0, "additions": 10, "deletions": 0},
        {"number": 6, "title": "feat: e", "merged_at": 1500.0, "additions": 10, "deletions": 0},
    ]

    # Every open status blocks duplicate creation and preserves the watermark.
    for status in ("ready", "running", "todo", "scheduled", "blocked", "triage"):
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("UPDATE tasks SET status = ? WHERE id = 't_open'", (status,))
            conn.commit()
        finally:
            conn.close()

        out_live = redteam.run_redteam_check(
            repos=["pperanich/passage"],
            state_path=state_path,
            state_root=state_root,
            fetcher=lambda _r: five_new,
            board_repos={"pperanich/passage": "passage"},
            kanban_runner=fake_runner,
            now_ts=1600.0,
        )
        assert out_live == ""
        assert calls == []

        out_dry = redteam.run_redteam_check(
            repos=["pperanich/passage"],
            state_path=state_path,
            state_root=state_root,
            dry_run=True,
            fetcher=lambda _r: five_new,
            board_repos={"pperanich/passage": "passage"},
            kanban_runner=fake_runner,
            now_ts=1600.0,
        )
        assert f"skipped (open review card #t_open ({status})" in out_dry

    # Watermark was never advanced while locked.
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["repos"]["pperanich/passage"]["seen_pr_numbers"] == [1]

    # Legacy red-team card (title only, no arch-review marker) also holds the lock.
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = 't_open'")
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, '', '', 'triage', 'passage', '')",
            ("t_legacy", "Read-only Red-Team & Crate-Seam Audit (pperanich/passage, 6 PRs / 5200 LOC)"),
        )
        conn.commit()
    finally:
        conn.close()
    out_legacy = redteam.run_redteam_check(
        repos=["pperanich/passage"],
        state_path=state_path,
        state_root=state_root,
        dry_run=True,
        fetcher=lambda _r: five_new,
        board_repos={"pperanich/passage": "passage"},
        kanban_runner=fake_runner,
        now_ts=1650.0,
    )
    assert "skipped (open review card #t_legacy (triage)" in out_legacy

    # Another PR merges, then t_legacy finishes (`done`) -> next run opens 1 card with all 6 unreviewed PRs.
    six_new = [
        *five_new,
        {"number": 7, "title": "feat: f", "merged_at": 1700.0, "additions": 10, "deletions": 0},
    ]
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = 't_legacy'")
        conn.commit()
    finally:
        conn.close()

    # Injectable checker can also override DB inspection in unit tests.
    out_injected = redteam.run_redteam_check(
        repos=["pperanich/passage"],
        state_path=state_path,
        state_root=state_root,
        fetcher=lambda _r: six_new,
        board_repos={"pperanich/passage": "passage"},
        kanban_runner=fake_runner,
        open_review_checker=lambda _b, _r: "#t_injected (blocked)",
        now_ts=1750.0,
    )
    assert out_injected == ""
    assert calls == []

    # Without the lock, the DB sees t_open is `done` and opens the queued 6-PR review card.
    out_open = redteam.run_redteam_check(
        repos=["pperanich/passage"],
        state_path=state_path,
        state_root=state_root,
        fetcher=lambda _r: six_new,
        board_repos={"pperanich/passage": "passage"},
        kanban_runner=fake_runner,
        now_ts=1800.0,
    )
    assert "6 merged PR(s)" in out_open
    assert "opened in `[passage]` ready" in out_open
    assert len(calls) == 1
    body = calls[0][1][calls[0][1].index("--body") + 1]
    for n in range(2, 8):
        assert f"#{n}:" in body
    saved_after = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved_after["repos"]["pperanich/passage"]["last_triggered_pr"] == 7


def test_redteam_audit_watch_failed_create_does_not_advance_watermark(tmp_path: Path) -> None:
    from hermes_automation.jobs import redteam_audit_watch as redteam

    state_path = tmp_path / "state" / "redteam-audit-watch.json"
    base = [{"number": 1, "title": "Init", "merged_at": 100.0, "additions": 10, "deletions": 0}]
    redteam.run_redteam_check(
        repos=["pperanich/feed-me"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: base,
        board_repos={"pperanich/feed-me": "feedme"},
        kanban_runner=lambda _b, _a: (True, "ok"),
        now_ts=1000.0,
    )
    prs = [
        *base,
        {"number": 2, "title": "Big change", "merged_at": 1200.0, "additions": 5200, "deletions": 0},
    ]
    out = redteam.run_redteam_check(
        repos=["pperanich/feed-me"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: prs,
        board_repos={"pperanich/feed-me": "feedme"},
        kanban_runner=lambda _b, _a: (False, "db busy"),
        now_ts=1300.0,
    )
    assert "card create failed (db busy)" in out
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["repos"]["pperanich/feed-me"]["seen_pr_numbers"] == [1]


def test_redteam_audit_watch_enriches_missing_loc_for_unseen_prs_only(tmp_path: Path) -> None:
    from hermes_automation.jobs import redteam_audit_watch as redteam

    class FakeClient:
        def get_json(self, path: str, timeout: float = 15.0) -> Any:
            if path.endswith("/pulls/2"):
                return {"number": 2, "additions": 3800, "deletions": 1400}
            return [
                {
                    "number": 1,
                    "title": "Seen baseline PR",
                    "merged": True,
                    "merged_at": "2026-12-19T00:00:00Z",
                },
                {
                    "number": 2,
                    "title": "Big PR without list LOC",
                    "merged": True,
                    "merged_at": "2026-12-20T12:00:00Z",
                    "merge_commit_sha": "abcdef1234567890",
                },
            ]

    client = FakeClient()
    fetched = redteam.fetch_merged_prs_since("pperanich/ferro", client=client)  # type: ignore[arg-type]
    assert fetched[0]["loc_known"] is False
    assert fetched[1]["loc_known"] is False
    assert redteam.fetch_pr_loc("pperanich/ferro", 2, client=client) == (3800, 1400)  # type: ignore[arg-type]

    state_path = tmp_path / "state" / "redteam-audit-watch.json"
    loc_calls: list[tuple[str, int]] = []
    kanban_calls: list[tuple[str, list[str]]] = []

    def fake_loc(repo: str, num: int) -> tuple[int, int]:
        loc_calls.append((repo, num))
        return (3800, 1400) if num == 2 else (10, 5)

    # Bootstrap records PR #1 without fetching per-PR LOC.
    assert (
        redteam.run_redteam_check(
            repos=["pperanich/ferro"],
            state_path=state_path,
            state_root=tmp_path,
            fetcher=lambda _r: [fetched[0]],
            loc_fetcher=fake_loc,
            board_repos={"pperanich/ferro": "ferro"},
            kanban_runner=lambda b, a: kanban_calls.append((b, list(a))) or (True, "ok"),
            now_ts=1766150000.0,
        )
        == ""
    )
    assert loc_calls == []

    # Unseen PR #2 has loc_known=False -> enriches only PR #2 and triggers the 5000-LOC gate.
    out = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        fetcher=lambda _r: fetched,
        loc_fetcher=fake_loc,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=lambda b, a: kanban_calls.append((b, list(a))) or (True, "ok"),
        now_ts=1766300000.0,
    )
    assert loc_calls == [("pperanich/ferro", 2)]
    assert "5200 LOC" in out
    assert len(kanban_calls) == 1
    body = kanban_calls[0][1][kanban_calls[0][1].index("--body") + 1]
    assert "+3800/-1400" in body


def test_reconcile_queued_merges_auto_refreshes_outdated_green_pr(tmp_path: Path) -> None:
    db_path = tmp_path / "kanban" / "boards" / "feed-me" / "kanban.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT,
            status TEXT,
            assignee TEXT,
            body TEXT,
            result TEXT,
            completion_contract TEXT
        );
        CREATE TABLE task_comments (task_id TEXT, body TEXT);
        INSERT INTO tasks VALUES (
            't_200',
            'Fix GCP spend forecast',
            'scheduled',
            'critic',
            '',
            '',
            ''
        );
        INSERT INTO task_comments VALUES (
            't_200',
            'Queued auto-merge <!-- hermes-queued-merge: repo=pperanich/feed-me pr=200 sha=111111111111 implementer=feedme -->'
        );
        """
    )
    conn.commit()
    conn.close()

    kanban_calls: list[tuple[str, list[str]]] = []
    refresh_calls: list[tuple[str, int, str | None]] = []
    refresh_counts: dict[str, int] = {}

    def fake_pr(_repo: str, _num: int) -> dict[str, object]:
        return {
            "state": "open",
            "merged": False,
            "mergeable": True,
            "head_sha": "111111111111aaaa",
            "base_sha": "bbbbbbbbbbbb9999",
            "merge_base": "aaaaaaaaaaaa0000",
            "title": "fix(monitoring): forecast GCP spend",
            "ci_state": "success",
            "failed_contexts": [],
        }

    def fake_refresh(repo: str, pr_num: int, *, title: str | None = None) -> dict[str, object]:
        refresh_calls.append((repo, pr_num, title))
        return {"ok": True, "head_sha": "222222222222bbbb"}

    actions = ci.reconcile_queued_merges(
        tmp_path,
        pr_fetcher=fake_pr,
        kanban_runner=lambda b, a: kanban_calls.append((b, list(a))) or (True, "ok"),
        main_shas_by_repo={"pperanich/feed-me": "bbbbbbbbbbbb9999"},
        branch_refresher=fake_refresh,
        refresh_counts_state=refresh_counts,
        max_outdated_refreshes=2,
        now_ts=1000.0,
    )
    assert refresh_calls == [("pperanich/feed-me", 200, "fix(monitoring): forecast GCP spend")]
    assert refresh_counts["pperanich/feed-me#200"] == 1
    assert any("Refreshed outdated queued PR" in a and "2222222" in a for a in actions)
    assert any(cmd[0] == "comment" and "sha=222222222222bbbb" in cmd[2] for _b, cmd in kanban_calls)

    # Exceeding max_outdated_refreshes reopens the card to the implementer.
    refresh_counts["pperanich/feed-me#200"] = 2
    kanban_calls.clear()
    actions2 = ci.reconcile_queued_merges(
        tmp_path,
        pr_fetcher=fake_pr,
        kanban_runner=lambda b, a: kanban_calls.append((b, list(a))) or (True, "ok"),
        main_shas_by_repo={"pperanich/feed-me": "bbbbbbbbbbbb9999"},
        branch_refresher=fake_refresh,
        refresh_counts_state=refresh_counts,
        max_outdated_refreshes=2,
        now_ts=1100.0,
    )
    assert any("exceeded 2 outdated-branch refreshes" in a for a in actions2)
    assert ("feed-me", ["assign", "t_200", "feedme"]) in kanban_calls
    assert any(cmd[0] == "unblock" for _b, cmd in kanban_calls)


def test_reconcile_queued_merges_reopens_failed_in_flight_ci_to_golfcoach(tmp_path: Path) -> None:
    db_path = tmp_path / "kanban" / "boards" / "golf-swing-coach" / "kanban.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, assignee TEXT, completion_contract TEXT);
        CREATE TABLE task_comments (task_id TEXT, author TEXT, body TEXT, created_at INTEGER);
        INSERT INTO tasks VALUES ('t_golf1', 'Add permission pre-primer', 'blocked', 'critic', 'local-only');
        INSERT INTO task_comments VALUES (
            't_golf1',
            'critic',
            'Approved while CI pending <!-- hermes-queued-merge: repo=pperanich/golf-swing-coach pr=7 sha=333333333333 -->',
            100
        );
        """
    )
    conn.commit()
    conn.close()

    kanban_calls: list[tuple[str, list[str]]] = []

    def fake_pr(repo: str, pr_num: int) -> dict[str, object]:
        return {
            "state": "open",
            "merged": False,
            "mergeable": True,
            "head_sha": "333333333333",
            "ci_state": "failure",
            "failed_contexts": ["CI / Presubmit (pull_request)"],
            "title": "feat(onboarding): explain capture permissions",
        }

    actions = ci.reconcile_queued_merges(
        tmp_path,
        pr_fetcher=fake_pr,
        kanban_runner=lambda b, a: kanban_calls.append((b, list(a))) or (True, "ok"),
        now_ts=1200.0,
    )
    assert any("Reopened `[golf-swing-coach]` #t_golf1 -> `golfcoach`" in a for a in actions)
    assert ("golf-swing-coach", ["assign", "t_golf1", "golfcoach"]) in kanban_calls
    assert any(cmd[0] == "promote" and "CI / Presubmit" in cmd[-1] for _b, cmd in kanban_calls)


def test_green_main_ignores_stale_red_main_markers_and_preserves_queued_merge_waits(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "hermes"
    state_path = tmp_path / "state" / "gitea-ci-watch.json"
    health_path = state_root / "state" / "gitea-main-health.json"
    db_path = state_root / "kanban" / "boards" / "ferro" / "kanban.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT,
            status TEXT,
            assignee TEXT,
            body TEXT,
            result TEXT,
            completion_contract TEXT,
            scheduled_until TEXT
        );
        CREATE TABLE task_comments (task_id TEXT, author TEXT, body TEXT);
        CREATE TABLE task_events (task_id TEXT, kind TEXT, payload TEXT);

        -- 1. Live circuit-breaker pause (same SHA passed on retry): MUST unblock.
        INSERT INTO tasks VALUES ('t_live', 'Live red pause', 'scheduled', 'ferro', '', '', 'local-only', NULL);
        INSERT INTO task_events VALUES (
            't_live', 'scheduled',
            '{"reason": "Paused by red-main circuit breaker on pperanich/ferro (8160d3d) <!-- hermes-red-main-pause: repo=pperanich/ferro sha=8160d3d -->"}'
        );

        -- 2. Historical red-main pause superseded by an unmarked PR CI wait with deadline: MUST NOT unblock.
        INSERT INTO tasks VALUES ('t_pr_wait', 'Unrelated PR wait', 'scheduled', 'ferro', '', '', 'local-only', '1798504810');
        INSERT INTO task_comments VALUES (
            't_pr_wait', 'default',
            'SCHEDULED: Paused by red-main circuit breaker <!-- hermes-red-main-pause: repo=pperanich/ferro sha=7502f16 -->'
        );
        INSERT INTO task_events VALUES (
            't_pr_wait', 'scheduled',
            '{"reason": "Paused by red-main circuit breaker <!-- hermes-red-main-pause: repo=pperanich/ferro sha=7502f16 -->"}'
        );
        INSERT INTO task_events VALUES ('t_pr_wait', 'unblocked', '{"status": "ready"}');
        INSERT INTO task_events VALUES ('t_pr_wait', 'changes_requested', '{"reason": "F1"}');
        INSERT INTO task_events VALUES (
            't_pr_wait', 'scheduled',
            '{"reason": "Await PR #199 CI #4805 until 1798504810", "scheduled_until": 1798504810}'
        );

        -- 3. Historical red-main pause on a card now blocked on queued_for_ci: single pass parks it
        --    into scheduled and green-main recovery MUST NOT immediately unblock it!
        INSERT INTO tasks VALUES ('t_queued', 'Queued PR #80', 'blocked', 'critic', '', '', 'local-only', NULL);
        INSERT INTO task_comments VALUES (
            't_queued', 'default',
            'SCHEDULED: Paused by red-main circuit breaker <!-- hermes-red-main-pause: repo=pperanich/ferro sha=8160d3d -->'
        );
        INSERT INTO task_events VALUES (
            't_queued', 'scheduled',
            '{"reason": "Paused by red-main circuit breaker <!-- hermes-red-main-pause: repo=pperanich/ferro sha=8160d3d -->"}'
        );
        INSERT INTO task_events VALUES ('t_queued', 'unblocked', '{"status": "ready"}');
        INSERT INTO task_comments VALUES (
            't_queued', 'critic',
            'Approved <!-- hermes-queued-merge: repo=pperanich/ferro pr=80 sha=1a19db8d6641 -->'
        );

        -- 4. Live red-main pause for a mismatched repo: MUST NOT unblock.
        INSERT INTO tasks VALUES ('t_other_repo', 'Other repo pause', 'scheduled', 'ferro', '', '', 'local-only', NULL);
        INSERT INTO task_events VALUES (
            't_other_repo', 'scheduled',
            '{"reason": "Paused <!-- hermes-red-main-pause: repo=pperanich/feed-me sha=1111111 -->"}'
        );
        """
    )
    conn.commit()
    conn.close()

    calls: list[tuple[str, list[str]]] = []

    def mutating_runner(board: str, args: list[str] | tuple[str, ...]) -> tuple[bool, str]:
        argv = list(args)
        calls.append((board, argv))
        # Mirror live Hermes DB mutations so green-main runs immediately after queued-merge parking.
        c = sqlite3.connect(db_path)
        try:
            if argv[0] == "schedule":
                tid, reason = argv[1], argv[2]
                c.execute(
                    "UPDATE tasks SET status = 'scheduled', scheduled_until = NULL WHERE id = ?", (tid,)
                )
                c.execute("INSERT INTO task_comments VALUES (?, 'default', ?)", (tid, f"SCHEDULED: {reason}"))
                c.execute(
                    "INSERT INTO task_events VALUES (?, 'scheduled', ?)",
                    (tid, json.dumps({"reason": reason})),
                )
            elif argv[0] == "unblock":
                tid = argv[1]
                c.execute("UPDATE tasks SET status = 'ready', scheduled_until = NULL WHERE id = ?", (tid,))
                c.execute("INSERT INTO task_events VALUES (?, 'unblocked', '{}')", (tid,))
            c.commit()
        finally:
            c.close()
        return True, "ok"

    green_fetch = lambda _r: {  # noqa: E731
        "runs": [],
        "pulls": [],
        "main_health": {"state": "green", "sha": "8160d3d00000", "run_id": 5125, "run_url": ""},
        "main_commits": [],
    }
    pr_pending = lambda _r, _n: {  # noqa: E731
        "state": "open",
        "merged": False,
        "mergeable": True,
        "head_sha": "1a19db8d6641",
        "base_sha": "8160d3d00000",
        "merge_base": "8160d3d00000",
        "ci_state": "pending",
        "failed_contexts": [],
    }

    out1 = ci.run_watch(
        ["pperanich/ferro"],
        state_path,
        fetcher=green_fetch,
        state_root=state_root,
        health_path=health_path,
        pr_status_fetcher=pr_pending,
        kanban_runner=mutating_runner,
        board_repos={"pperanich/ferro": "ferro"},
        now_ts=1000.0,
    )
    assert "Parked `[ferro]` #t_queued in `scheduled`" in out1
    assert "unblocked 1 paused card(s) on `[ferro]` (#t_live)" in out1
    unblocked_ids = [argv[1] for _b, argv in calls if argv[0] == "unblock"]
    assert unblocked_ids == ["t_live"]

    # Repeated green poll does not touch t_pr_wait, t_queued, or t_other_repo.
    calls.clear()
    out2 = ci.run_watch(
        ["pperanich/ferro"],
        state_path,
        fetcher=green_fetch,
        state_root=state_root,
        health_path=health_path,
        pr_status_fetcher=pr_pending,
        kanban_runner=mutating_runner,
        board_repos={"pperanich/ferro": "ferro"},
        now_ts=1300.0,
    )
    assert out2 == ""
    assert calls == []

    # A later genuine red-main pause on t_pr_wait IS released when main turns green again.
    c = sqlite3.connect(db_path)
    try:
        c.execute("UPDATE tasks SET status = 'scheduled', scheduled_until = NULL WHERE id = 't_pr_wait'")
        c.execute(
            "INSERT INTO task_events VALUES (?, 'scheduled', ?)",
            (
                "t_pr_wait",
                json.dumps(
                    {
                        "reason": "Paused by red-main circuit breaker <!-- hermes-red-main-pause: repo=pperanich/ferro sha=9999999 -->"
                    }
                ),
            ),
        )
        c.commit()
    finally:
        c.close()

    out3 = ci.run_watch(
        ["pperanich/ferro"],
        state_path,
        fetcher=green_fetch,
        state_root=state_root,
        health_path=health_path,
        pr_status_fetcher=pr_pending,
        kanban_runner=mutating_runner,
        board_repos={"pperanich/ferro": "ferro"},
        now_ts=1600.0,
    )
    assert "unblocked 1 paused card(s) on `[ferro]` (#t_pr_wait)" in out3
    assert [argv[1] for _b, argv in calls if argv[0] == "unblock"] == ["t_pr_wait"]


def test_refresh_outdated_queued_pr_polls_transient_mergeable_false() -> None:
    class FakeClient:
        def __init__(self, states: list[bool | None]) -> None:
            self.states = list(states)
            self.posts: list[str] = []

        def delete(self, _path: str, **_kw: Any) -> None:
            return None

        def post_empty(self, path: str, **_kw: Any) -> None:
            self.posts.append(path)

        def get_json(self, _path: str, **_kw: Any) -> dict[str, Any]:
            mergeable = self.states.pop(0) if self.states else True
            return {
                "mergeable": mergeable,
                "head": {"sha": "69e65e844216f981"},
                "title": "feat(practice): recover capture",
            }

        def post_json(self, path: str, payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            self.posts.append(f"{path}:{payload.get('head_commit_id')}")
            return {"queued": True}

    sleeps: list[float] = []
    client_ok = FakeClient([False, False, True])
    res_ok = ci.refresh_outdated_queued_pr(
        "pperanich/golf-swing-coach",
        5,
        client=client_ok,  # type: ignore[arg-type]
        sleep_fn=sleeps.append,
        mergeable_poll_attempts=4,
        mergeable_poll_delay=0.5,
    )
    assert res_ok == {"ok": True, "head_sha": "69e65e844216f981"}
    assert sleeps == [0.5, 0.5]
    assert any("/pulls/5/merge:69e65e844216f981" in p for p in client_ok.posts)

    # Still pending after all polls must NOT declare conflict=True after a 200 OK update.
    client_pending = FakeClient([False, False, False])
    res_pending = ci.refresh_outdated_queued_pr(
        "pperanich/golf-swing-coach",
        5,
        client=client_pending,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
        mergeable_poll_attempts=3,
        mergeable_poll_delay=0.1,
    )
    assert res_pending["ok"] is False
    assert res_pending["conflict"] is False
    assert "still pending" in str(res_pending["error"])


def test_reconcile_queued_merges_alerts_once_for_merged_triage_card(tmp_path: Path) -> None:
    db_path = tmp_path / "kanban" / "boards" / "ferro" / "kanban.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, status TEXT, assignee TEXT, completion_contract TEXT);
        CREATE TABLE task_comments (task_id TEXT, author TEXT, body TEXT);
        INSERT INTO tasks VALUES ('t_tri1', 'Fix coach readiness', 'triage', 'critic', 'local-only');
        INSERT INTO task_comments VALUES (
            't_tri1',
            'critic',
            'Queued <!-- hermes-queued-merge: repo=pperanich/ferro pr=79 sha=aaaa1111bbbb -->'
        );
        """
    )
    conn.commit()
    conn.close()

    calls: list[tuple[str, list[str]]] = []
    noticed: dict[str, Any] = {}
    pr_merged = lambda _r, _n: {  # noqa: E731
        "state": "closed",
        "merged": True,
        "head_sha": "aaaa1111bbbb",
        "merge_commit_sha": "cccc2222dddd",
    }

    actions1 = ci.reconcile_queued_merges(
        tmp_path,
        pr_fetcher=pr_merged,
        kanban_runner=lambda b, a: calls.append((b, list(a))) or (True, "ok"),
        noticed_state=noticed,
        now_ts=1000.0,
    )
    assert any(
        "Alert `[ferro]` #t_tri1 (`triage`): queued `pperanich/ferro` PR #79 merged" in a for a in actions1
    )
    assert len(calls) == 1 and calls[0][1][0] == "comment"

    # Second run stays quiet (deduped via noticed_state).
    calls.clear()
    actions2 = ci.reconcile_queued_merges(
        tmp_path,
        pr_fetcher=pr_merged,
        kanban_runner=lambda b, a: calls.append((b, list(a))) or (True, "ok"),
        noticed_state=noticed,
        now_ts=1300.0,
    )
    assert actions2 == []
    assert calls == []


def test_reconcile_open_pr_priorities_and_persisted_open_prs(tmp_path: Path) -> None:
    db_path = tmp_path / "kanban" / "boards" / "ferro" / "kanban.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT,
            status TEXT,
            assignee TEXT,
            priority INTEGER,
            branch_name TEXT,
            body TEXT,
            result TEXT,
            metadata TEXT
        );
        CREATE TABLE task_comments (task_id TEXT, author TEXT, body TEXT);
        CREATE TABLE task_events (task_id TEXT, kind TEXT, payload TEXT);

        -- Matched by branch_name (PR #78, pri 76 -> boost to 150)
        INSERT INTO tasks VALUES ('t_br', 'Coach bugs', 'ready', 'ferro', 76, 'fix/coach', '', '', NULL);
        -- Matched by review_requested event metadata (PR #91, pri 0 -> boost to 150)
        INSERT INTO tasks VALUES ('t_ev', 'Sim retry CI', 'ready', 'ferro', 0, 'wt/t_ev', '', '', NULL);
        INSERT INTO task_events VALUES ('t_ev', 'review_requested', '{"metadata": {"repo": "pperanich/ferro", "pr_number": 91}}');
        -- Matched by critic comment canonical URL (PR #89, pri 54 -> boost to 150)
        INSERT INTO tasks VALUES ('t_cmt', 'Web workbench', 'ready', 'ferro', 54, NULL, '', '', NULL);
        INSERT INTO task_comments VALUES ('t_cmt', 'critic', 'Changes requested on https://gitea.prestonperanich.com/pperanich/ferro/pulls/89');
        -- Already >= 150 -> skip
        INSERT INTO tasks VALUES ('t_high', 'Already boosted', 'ready', 'ferro', 150, 'fix/coach', '', '', NULL);
        -- Draft PR #99 -> skip
        INSERT INTO tasks VALUES ('t_draft', 'Draft work', 'ready', 'ferro', 40, 'feat/draft-work', '', '', NULL);
        -- Unrelated new card mentioning PR #78 in body only -> MUST NOT boost
        INSERT INTO tasks VALUES ('t_new', 'New card mentioning #78', 'ready', 'ferro', 35, NULL, 'See https://gitea.prestonperanich.com/pperanich/ferro/pulls/78', '', NULL);
        -- Non-ready card (running) -> skip
        INSERT INTO tasks VALUES ('t_run', 'Running PR', 'running', 'ferro', 60, 'fix/coach', '', '', NULL);
        """
    )
    conn.commit()
    conn.close()

    pulls = {
        "pperanich/ferro": [
            {"number": 78, "title": "fix(coach): parity", "draft": False, "head": {"ref": "fix/coach"}},
            {"number": 89, "title": "feat(web): workbench", "draft": False, "head": {"ref": "feat/web"}},
            {"number": 91, "title": "ci: sim retry", "draft": False, "head": {"ref": "ci/sim-retry"}},
            {"number": 99, "title": "WIP: draft work", "draft": True, "head": {"ref": "feat/draft-work"}},
        ]
    }
    calls: list[tuple[str, list[str]]] = []
    actions = ci.reconcile_open_pr_priorities(
        tmp_path,
        pulls,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=lambda b, a: calls.append((b, list(a))) or (True, "ok"),
    )
    boosted_ids = [args[1] for _b, args in calls if args[0] == "edit" and args[2:] == ["--priority", "150"]]
    assert sorted(boosted_ids) == ["t_br", "t_cmt", "t_ev"]
    assert len(actions) == 3

    # Circuit breaker persists open non-draft PRs (excluding drafts) to gitea-main-health.json.
    health_path = tmp_path / "state" / "gitea-main-health.json"
    ci.reconcile_main_circuit_breaker(
        tmp_path,
        health_path,
        {"pperanich/ferro": {"state": "green", "sha": "abc1234"}},
        {"pperanich/ferro": "green"},
        pulls,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=lambda _b, _a: (True, "ok"),
        now_ts=2000.0,
    )
    saved = json.loads(health_path.read_text(encoding="utf-8"))
    ferro_health = saved["repos"]["pperanich/ferro"]
    assert ferro_health["open_non_draft_pr_count"] == 3
    assert [p["number"] for p in ferro_health["open_non_draft_prs"]] == [78, 89, 91]
