"""Read-only context helper for personal's Morning Briefing and Weekly Review."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_csv
from hermes_automation.gitea import GiteaClient, GiteaError
from hermes_automation.hermes_store import list_pending_wiki_reviews, query_waiting_kanban_cards

DEFAULT_MORNING_REPOS = ("pperanich/feed-me", "pperanich/dotfiles")


def fetch_gitea_open(repo: str, client: GiteaClient | None = None) -> dict[str, Any]:
    try:
        api = client or GiteaClient.from_env()
        issues = api.get_json(f"/api/v1/repos/{repo}/issues?state=open&type=issues&limit=10", timeout=10.0)
        pulls = api.get_json(f"/api/v1/repos/{repo}/pulls?state=open&limit=10", timeout=10.0)
    except (GiteaError, ValueError, OSError):
        return {"issues": [], "pulls": []}
    return {
        "issues": [
            i
            for i in (issues if isinstance(issues, list) else [])
            if isinstance(i, dict) and i.get("pull_request") is None
        ],
        "pulls": pulls if isinstance(pulls, list) else [],
    }


def build_context(
    state_root: Path,
    wiki_dir: Path,
    repos: Sequence[str],
    fetcher: Callable[[str], dict[str, Any]] = fetch_gitea_open,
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
    return argparse.ArgumentParser(
        prog="morning-context",
        description="Collect read-only Kanban, wiki review, and Gitea context for daily briefings.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    repos = env_csv("HERMES_MORNING_REPOS", DEFAULT_MORNING_REPOS)
    print(build_context(paths.state_root, paths.wiki_dir, repos))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
