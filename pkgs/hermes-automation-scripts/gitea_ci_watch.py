#!/usr/bin/env python3
"""Zero-token Gitea CI failure and open PR watcher using git-broker read leases."""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BAD_STATUSES = frozenset({"failure", "cancelled", "timed_out"})


def _fetch_json(url: str, token: str, ctx: ssl.SSLContext) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"token {token}",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def build_mtls_context(
    cafile: str | None = None,
    certfile: str | None = None,
    keyfile: str | None = None,
) -> ssl.SSLContext:
    """Create an mTLS SSLContext tolerating custom CAs without Authority Key Identifier."""
    ctx = ssl.create_default_context(cafile=cafile)
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    if certfile and keyfile:
        ctx.load_cert_chain(certfile=certfile, keyfile=keyfile)
    return ctx


def fetch_repo_via_env(repo: str) -> dict[str, Any]:
    """Fetch recent workflow runs and open PRs using GIT_BROKER_* env vars."""
    proxy_url = os.environ["GIT_BROKER_GITEA_PROXY_URL"].rstrip("/")
    token = os.environ["GIT_BROKER_TOKEN"]
    ctx = build_mtls_context(
        cafile=os.environ["GIT_BROKER_TLS_CA"],
        certfile=os.environ["GIT_BROKER_TLS_CERT"],
        keyfile=os.environ["GIT_BROKER_TLS_KEY"],
    )
    runs_raw = _fetch_json(f"{proxy_url}/api/v1/repos/{repo}/actions/runs?limit=5", token, ctx)
    pulls_raw = _fetch_json(f"{proxy_url}/api/v1/repos/{repo}/pulls?state=open&limit=10", token, ctx)
    runs = runs_raw.get("workflow_runs", []) if isinstance(runs_raw, dict) else runs_raw
    pulls = pulls_raw if isinstance(pulls_raw, list) else []
    return {"runs": runs, "pulls": pulls}


def broker_fetch_repo(repo: str) -> dict[str, Any]:
    """Run --fetch-repo inside a short-lived read-only git-broker lease."""
    cmd = [
        "git-broker",
        "exec",
        "--forge",
        "gitea",
        "--repo",
        repo,
        "--perm",
        "actions:read,pull_requests:read,statuses:read,contents:read",
        "--ttl",
        "2m",
        "--reason",
        "cron CI/PR watch",
        "--",
        sys.executable,
        os.path.abspath(__file__),
        "--fetch-repo",
        repo,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"git-broker exit {proc.returncode}: {detail}")
    return json.loads(proc.stdout)


def diff_repo_state(
    repo: str,
    data: dict[str, Any],
    prev_repo_state: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Compare current failed runs and open PRs against stored per-repo state."""
    prev_failed = set(str(x) for x in prev_repo_state.get("failed_run_ids", []))
    prev_pulls: dict[str, str] = {
        str(k): str(v) for k, v in prev_repo_state.get("open_pulls", {}).items()
    }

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
    merged_failed = sorted(set(prev_failed).union(current_failed))[-100:]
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
                lines.append(
                    f"- **{repo}** PR #{num} by `{user}`: {title}"
                    + (f" ({url})" if url else "")
                )
    if errors_by_repo:
        if lines:
            lines.append("")
        lines.append("### Gitea Watch Errors")
        for repo, err in sorted(errors_by_repo.items()):
            lines.append(f"- **{repo}**: {err}")
    return "\n".join(lines).strip()


def run_watch(
    repos: list[str],
    state_path: Path,
    fetcher=broker_fetch_repo,
    report_initial: bool = False,
) -> str:
    if not repos:
        return ""

    first_run = not state_path.exists()
    state: dict[str, Any] = {"repos": {}}
    if not first_run:
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("repos"), dict):
                state = loaded
            else:
                first_run = True
        except Exception:
            first_run = True

    next_repos: dict[str, Any] = dict(state.get("repos", {}))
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
        updated_state, new_failures, changed_pulls = diff_repo_state(repo, data, prev)
        next_repos[repo] = updated_state
        if new_failures:
            failures_by_repo[repo] = new_failures
        if changed_pulls:
            pulls_by_repo[repo] = changed_pulls

    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"repos": next_repos}, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, state_path)

    if first_run and not report_initial and not errors_by_repo:
        return ""
    return format_report(failures_by_repo, pulls_by_repo, errors_by_repo)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) == 2 and args[0] == "--fetch-repo":
        try:
            print(json.dumps(fetch_repo_via_env(args[1])))
            return 0
        except (KeyError, OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            sys.stderr.write(f"{exc}\n")
            return 1

    raw_repos = os.environ.get("HERMES_GITEA_WATCH_REPOS", "")
    repos = [r.strip() for r in raw_repos.split(",") if r.strip()]
    hermes_home = Path(os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")))
    state_path = hermes_home / "state" / "gitea-ci-watch.json"
    report_initial = os.environ.get("HERMES_CI_WATCH_REPORT_INITIAL") == "1"
    out = run_watch(repos, state_path, report_initial=report_initial)
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
