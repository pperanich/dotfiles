"""Read-only context helper for personal's Morning Briefing and Weekly Review."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_csv
from hermes_automation.gitea import (
    GiteaBrokerClient,
    GiteaBrokerError,
    broker_exec_json,
    run_broker_subcommand,
)
from hermes_automation.hermes_store import list_pending_wiki_reviews, query_waiting_kanban_cards

DEFAULT_MORNING_REPOS = ("pperanich/feed-me", "pperanich/dotfiles")
_MODULE = "hermes_automation.jobs.morning_context"


def fetch_gitea_open_via_env(repo: str) -> dict[str, Any]:
    client = GiteaBrokerClient.from_env()
    issues = client.get_json(f"/api/v1/repos/{repo}/issues?state=open&type=issues&limit=10", timeout=10.0)
    pulls = client.get_json(f"/api/v1/repos/{repo}/pulls?state=open&limit=10", timeout=10.0)
    return {
        "issues": [
            i
            for i in (issues if isinstance(issues, list) else [])
            if isinstance(i, dict) and i.get("pull_request") is None
        ],
        "pulls": pulls if isinstance(pulls, list) else [],
    }


def broker_fetch_open(repo: str) -> dict[str, Any]:
    try:
        return broker_exec_json(
            repo=repo,
            perms="issues:read,pull_requests:read,contents:read",
            reason="morning briefing context",
            module=_MODULE,
            sub_args=["--fetch-repo", repo],
            timeout=30,
        )
    except (GiteaBrokerError, ValueError):
        return {"issues": [], "pulls": []}


def build_context(
    state_root: Path,
    wiki_dir: Path,
    repos: Sequence[str],
    fetcher: Callable[[str], dict[str, Any]] = broker_fetch_open,
) -> str:
    kanban = [
        f"- [{c.board}] #{c.card_id} ({c.status}, {c.assignee}): {c.title}"
        for c in query_waiting_kanban_cards(state_root, limit_per_board=15)
    ]
    reviews = list_pending_wiki_reviews(wiki_dir)
    gitea_items: list[str] = []
    for repo in repos:
        try:
            data = fetcher(repo)
        except Exception:
            continue
        for pr in data.get("pulls", []):
            gitea_items.append(f"- {repo} PR #{pr.get('number')}: {pr.get('title')}")
        for iss in data.get("issues", []):
            gitea_items.append(f"- {repo} issue #{iss.get('number')}: {iss.get('title')}")

    lines = [
        "### Hermes Local Context (Read-Only)",
        "",
        "**Kanban cards waiting on human (`blocked`/`review`):**",
        *(kanban or ["- None"]),
        "",
        "**Pending Wiki Silver reviews (`wiki/review/`):**",
        *([f"- `{name}`" for name in reviews] or ["- None"]),
        "",
        "**Open Gitea PRs & Issues (key repos):**",
        *(gitea_items or ["- None"]),
    ]
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="morning-context",
        description="Collect read-only Kanban, wiki review, and Gitea context for daily briefings.",
    )
    parser.add_argument(
        "--fetch-repo",
        metavar="OWNER/REPO",
        help="Internal broker-lease helper: fetch open PRs and issues using GIT_BROKER_* env vars.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.fetch_repo:
        return run_broker_subcommand(lambda: fetch_gitea_open_via_env(args.fetch_repo))

    paths = HermesPaths.from_env()
    repos = env_csv("HERMES_MORNING_REPOS", DEFAULT_MORNING_REPOS)
    print(build_context(paths.state_root, paths.wiki_dir, repos))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
