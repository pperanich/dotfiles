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
        raise RuntimeError("broker unreachable")

    out = ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=boom)
    assert "Gitea Watch Errors" in out
    assert "broker unreachable" in out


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
