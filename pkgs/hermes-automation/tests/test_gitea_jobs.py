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
    assert "PR #3" in out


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

    # Second run stays silent and does not spam another comment.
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
    assert not any(args[0] == "comment" for _b, args in calls)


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


def test_redteam_audit_watch_bootstrap_pr_and_loc_triggers(tmp_path: Path) -> None:
    from hermes_automation.jobs import redteam_audit_watch as redteam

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

    # 2 small merged PRs below threshold stay quiet.
    small_prs = [
        *base_prs,
        {"number": 2, "title": "A", "merged_at": 1100.0, "additions": 100, "deletions": 10},
        {"number": 3, "title": "B", "merged_at": 1200.0, "additions": 50, "deletions": 5},
    ]
    out1 = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        pr_threshold=6,
        loc_threshold=5000,
        fetcher=lambda _r: small_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1300.0,
    )
    assert out1 == ""
    assert calls == []

    # Large LOC PR triggers dry-run without mutating state or opening card.
    big_prs = [
        *small_prs,
        {"number": 4, "title": "Big refactor", "merged_at": 1400.0, "additions": 4000, "deletions": 1200},
    ]
    out_dry = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        pr_threshold=6,
        loc_threshold=5000,
        dry_run=True,
        fetcher=lambda _r: big_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1500.0,
    )
    assert "dry-run" in out_dry
    assert calls == []

    # Real run opens a triage card with idempotency key and advances watermark.
    out_fire = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        pr_threshold=6,
        loc_threshold=5000,
        fetcher=lambda _r: big_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1600.0,
    )
    assert "opened in `[ferro]` triage" in out_fire
    assert len(calls) == 1
    board, cmd = calls[0]
    assert board == "ferro"
    assert "--triage" in cmd
    assert "redteam-pperanich-ferro-4" in cmd

    # Repeat run stays silent (watermark advanced).
    calls.clear()
    out_after = redteam.run_redteam_check(
        repos=["pperanich/ferro"],
        state_path=state_path,
        state_root=tmp_path,
        pr_threshold=6,
        loc_threshold=5000,
        fetcher=lambda _r: big_prs,
        board_repos={"pperanich/ferro": "ferro"},
        kanban_runner=fake_runner,
        now_ts=1700.0,
    )
    assert out_after == ""
    assert calls == []
