"""Zero-token Gitea CI failure and open PR delta watcher using git-broker read leases."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_csv, env_flag
from hermes_automation.gitea import GiteaBrokerClient, broker_exec_json, run_broker_subcommand
from hermes_automation.state import load_json_state, save_json_state

BAD_STATUSES = frozenset({"failure", "cancelled", "timed_out"})
_MODULE = "hermes_automation.jobs.gitea_ci_watch"


def fetch_repo_via_env(repo: str) -> dict[str, Any]:
    """Fetch recent workflow runs and open PRs using active GIT_BROKER_* env vars."""
    client = GiteaBrokerClient.from_env()
    runs_raw = client.get_json(f"/api/v1/repos/{repo}/actions/runs?limit=5", timeout=15.0)
    pulls_raw = client.get_json(f"/api/v1/repos/{repo}/pulls?state=open&limit=10", timeout=15.0)
    runs = runs_raw.get("workflow_runs", []) if isinstance(runs_raw, dict) else runs_raw
    pulls = pulls_raw if isinstance(pulls_raw, list) else []
    return {"runs": runs, "pulls": pulls}


def broker_fetch_repo(repo: str) -> dict[str, Any]:
    """Run ``--fetch-repo`` inside a short-lived read-only git-broker lease."""
    return broker_exec_json(
        repo=repo,
        perms="actions:read,pull_requests:read,statuses:read,contents:read",
        reason="cron CI/PR watch",
        module=_MODULE,
        sub_args=["--fetch-repo", repo],
    )


def diff_repo_state(
    data: dict[str, Any],
    prev_repo_state: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Compare current failed runs and open PRs against stored per-repo state."""
    prev_failed = {str(x) for x in prev_repo_state.get("failed_run_ids", [])}
    prev_pulls: dict[str, str] = {str(k): str(v) for k, v in prev_repo_state.get("open_pulls", {}).items()}

    current_failed: list[str] = []
    new_failures: list[dict[str, Any]] = []
    for run in data.get("runs", []):
        if not isinstance(run, dict):
            continue
        run_id = str(run.get("id", ""))
        status = str(run.get("status") or run.get("conclusion") or "").lower()
        if status in BAD_STATUSES and run_id:
            current_failed.append(run_id)
            if run_id not in prev_failed:
                new_failures.append(run)

    current_pulls: dict[str, str] = {}
    changed_pulls: list[dict[str, Any]] = []
    for pr in data.get("pulls", []):
        if not isinstance(pr, dict):
            continue
        num = str(pr.get("number") or pr.get("id") or "")
        updated = str(pr.get("updated_at") or "")
        if not num:
            continue
        current_pulls[num] = updated
        if prev_pulls.get(num) != updated:
            changed_pulls.append(pr)

    # Retain seen failure IDs while pruning unbounded growth.
    merged_failed = sorted(prev_failed.union(current_failed))[-100:]
    next_state = {"failed_run_ids": merged_failed, "open_pulls": current_pulls}
    return next_state, new_failures, changed_pulls


def format_report(
    failures_by_repo: dict[str, list[dict[str, Any]]],
    pulls_by_repo: dict[str, list[dict[str, Any]]],
    errors_by_repo: dict[str, str],
) -> str:
    lines: list[str] = []
    if failures_by_repo:
        lines.append("### New Gitea CI Failures")
        for repo, runs in sorted(failures_by_repo.items()):
            for run in runs:
                rid = run.get("id", "?")
                status = run.get("status") or run.get("conclusion") or "failed"
                title = run.get("display_title") or run.get("title") or "(untitled)"
                branch = run.get("head_branch") or "?"
                sha = str(run.get("head_sha") or "")[:7]
                url = run.get("html_url") or ""
                lines.append(
                    f"- **{repo}** run #{rid} (`{status}` on `{branch}` @ `{sha}`): {title}"
                    + (f" ({url})" if url else "")
                )
    if pulls_by_repo:
        if lines:
            lines.append("")
        lines.append("### New or Updated Open PRs")
        for repo, prs in sorted(pulls_by_repo.items()):
            for pr in prs:
                num = pr.get("number") or pr.get("id") or "?"
                title = pr.get("title") or "(untitled)"
                user = (pr.get("user") or {}).get("login") or "?"
                url = pr.get("html_url") or ""
                lines.append(f"- **{repo}** PR #{num} by `{user}`: {title}" + (f" ({url})" if url else ""))
    if errors_by_repo:
        if lines:
            lines.append("")
        lines.append("### Gitea Watch Errors")
        for repo, err in sorted(errors_by_repo.items()):
            lines.append(f"- **{repo}**: {err}")
    return "\n".join(lines).strip()


def run_watch(
    repos: Sequence[str],
    state_path: Path,
    fetcher: Callable[[str], dict[str, Any]] = broker_fetch_repo,
    report_initial: bool = False,
) -> str:
    if not repos:
        return ""

    loaded, ok = load_json_state(state_path)
    first_run = not (ok and loaded is not None and isinstance(loaded.get("repos"), dict))
    next_repos: dict[str, Any] = dict(loaded["repos"]) if not first_run and loaded else {}
    failures_by_repo: dict[str, list[dict[str, Any]]] = {}
    pulls_by_repo: dict[str, list[dict[str, Any]]] = {}
    errors_by_repo: dict[str, str] = {}

    for repo in repos:
        try:
            data = fetcher(repo)
        except Exception as exc:
            errors_by_repo[repo] = str(exc)
            continue
        prev = next_repos.get(repo, {})
        updated_state, new_failures, changed_pulls = diff_repo_state(data, prev)
        next_repos[repo] = updated_state
        if new_failures:
            failures_by_repo[repo] = new_failures
        if changed_pulls:
            pulls_by_repo[repo] = changed_pulls

    save_json_state(state_path, {"repos": next_repos})

    if first_run and not report_initial and not errors_by_repo:
        return ""
    return format_report(failures_by_repo, pulls_by_repo, errors_by_repo)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gitea-ci-watch",
        description="Watch Gitea Actions failures and open PR updates via git-broker.",
    )
    parser.add_argument(
        "--fetch-repo",
        metavar="OWNER/REPO",
        help="Internal broker-lease helper: fetch runs and PRs using GIT_BROKER_* env vars.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.fetch_repo:
        return run_broker_subcommand(lambda: fetch_repo_via_env(args.fetch_repo))

    paths = HermesPaths.from_env()
    repos = env_csv("HERMES_GITEA_WATCH_REPOS")
    out = run_watch(
        repos=repos,
        state_path=paths.state_file("gitea-ci-watch.json"),
        report_initial=env_flag("HERMES_CI_WATCH_REPORT_INITIAL"),
    )
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
