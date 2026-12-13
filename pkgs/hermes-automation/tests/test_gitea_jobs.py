"""Unit tests for Gitea-backed Hermes automation jobs."""

from __future__ import annotations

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
        "status": {"state": "pending"},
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
