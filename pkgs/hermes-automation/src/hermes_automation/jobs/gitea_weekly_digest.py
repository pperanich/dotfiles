"""Collect weekly Gitea merged PRs, stale open PRs/issues, and local worktree sizes."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_csv
from hermes_automation.disk import dir_size_bytes, format_bytes_human
from hermes_automation.gitea import GiteaBrokerClient, broker_exec_json, run_broker_subcommand
from hermes_automation.timeutil import parse_timestamp, utc_now_ts

_MODULE = "hermes_automation.jobs.gitea_weekly_digest"


def fetch_repo_weekly_via_env(repo: str) -> dict[str, Any]:
    client = GiteaBrokerClient.from_env()
    closed_prs = client.get_json(
        f"/api/v1/repos/{repo}/pulls?state=closed&sort=recentupdate&limit=25", timeout=15.0
    )
    open_prs = client.get_json(f"/api/v1/repos/{repo}/pulls?state=open&limit=25", timeout=15.0)
    open_issues = client.get_json(
        f"/api/v1/repos/{repo}/issues?state=open&type=issues&limit=25", timeout=15.0
    )
    return {
        "closed_prs": closed_prs if isinstance(closed_prs, list) else [],
        "open_prs": open_prs if isinstance(open_prs, list) else [],
        "open_issues": open_issues if isinstance(open_issues, list) else [],
    }


def broker_fetch_repo(repo: str) -> dict[str, Any]:
    return broker_exec_json(
        repo=repo,
        perms="pull_requests:read,issues:read,contents:read",
        reason="weekly Gitea digest",
        module=_MODULE,
        sub_args=["--fetch-repo", repo],
    )


def summarize_weekly(
    repos: Sequence[str],
    fetcher: Callable[[str], dict[str, Any]] = broker_fetch_repo,
    worktrees_dir: Path | None = None,
    now_ts: float | None = None,
) -> str:
    now = utc_now_ts() if now_ts is None else now_ts
    week_ago = now - 7 * 86400.0
    stale_cutoff = now - 48 * 3600.0

    merged_lines: list[str] = []
    open_pr_lines: list[str] = []
    stale_issue_lines: list[str] = []
    errors: list[str] = []

    for repo in repos:
        try:
            data = fetcher(repo)
        except Exception as exc:
            errors.append(f"- **{repo}**: {exc}")
            continue

        for pr in data.get("closed_prs", []):
            if not isinstance(pr, dict) or not pr.get("merged"):
                continue
            mts = parse_timestamp(pr.get("merged_at"))
            if mts is not None and mts >= week_ago:
                num = pr.get("number")
                title = pr.get("title") or "(untitled)"
                merged_lines.append(f"- **{repo}** #{num}: {title}")

        for pr in data.get("open_prs", []):
            if not isinstance(pr, dict):
                continue
            num = pr.get("number")
            title = pr.get("title") or "(untitled)"
            uts = parse_timestamp(pr.get("updated_at"))
            age_h = round((now - uts) / 3600.0, 1) if uts is not None else 0.0
            open_pr_lines.append(f"- **{repo}** PR #{num} (updated {age_h}h ago): {title}")

        for iss in data.get("open_issues", []):
            if not isinstance(iss, dict) or iss.get("pull_request") is not None:
                continue
            uts = parse_timestamp(iss.get("updated_at") or iss.get("created_at"))
            if uts is not None and uts <= stale_cutoff:
                num = iss.get("number")
                title = iss.get("title") or "(untitled)"
                age_d = round((now - uts) / 86400.0, 1)
                stale_issue_lines.append(f"- **{repo}** #{num} ({age_d}d stale): {title}")

    lines = [
        "### Weekly Gitea & Worktree Digest",
        "",
        f"**Merged PRs (last 7d): {len(merged_lines)}**",
        *(merged_lines or ["- None"]),
        "",
        f"**Open PRs: {len(open_pr_lines)}**",
        *(open_pr_lines or ["- None"]),
        "",
        f"**Stale Open Issues (>48h): {len(stale_issue_lines)}**",
        *(stale_issue_lines or ["- None"]),
    ]

    if worktrees_dir and worktrees_dir.is_dir():
        wts = [p for p in sorted(worktrees_dir.iterdir()) if p.is_dir()]
        lines.extend(["", f"**Local worktrees on coordinator:** {len(wts)}"])
        for wt in wts[:10]:
            size = format_bytes_human(dir_size_bytes(wt, timeout=30))
            lines.append(f"- `{wt.name}` ({size})")

    if errors:
        lines.extend(["", "**Fetch errors:**", *errors])

    return "\n".join(lines).strip()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gitea-weekly-digest",
        description="Summarize weekly Gitea PR/issue activity and local worktrees.",
    )
    parser.add_argument(
        "--fetch-repo",
        metavar="OWNER/REPO",
        help="Internal broker-lease helper: fetch weekly PR/issue data using GIT_BROKER_* env vars.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.fetch_repo:
        return run_broker_subcommand(lambda: fetch_repo_weekly_via_env(args.fetch_repo))

    paths = HermesPaths.from_env()
    repos = env_csv("HERMES_GITEA_WATCH_REPOS")
    print(summarize_weekly(repos, worktrees_dir=paths.worktrees_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
