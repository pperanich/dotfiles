#!/usr/bin/env python3
"""Collect weekly Gitea merged PRs, stale open PRs/issues, and local worktree stats."""

from __future__ import annotations

import datetime
import json
import os
import ssl
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any


def build_mtls_context(
    cafile: str | None = None,
    certfile: str | None = None,
    keyfile: str | None = None,
) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=cafile)
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    if certfile and keyfile:
        ctx.load_cert_chain(certfile=certfile, keyfile=keyfile)
    return ctx


def _fetch_json(url: str, token: str, ctx: ssl.SSLContext) -> Any:
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"token {token}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_repo_weekly_via_env(repo: str) -> dict[str, Any]:
    proxy_url = os.environ["GIT_BROKER_GITEA_PROXY_URL"].rstrip("/")
    token = os.environ["GIT_BROKER_TOKEN"]
    ctx = build_mtls_context(
        cafile=os.environ["GIT_BROKER_TLS_CA"],
        certfile=os.environ["GIT_BROKER_TLS_CERT"],
        keyfile=os.environ["GIT_BROKER_TLS_KEY"],
    )
    closed_prs = _fetch_json(
        f"{proxy_url}/api/v1/repos/{repo}/pulls?state=closed&sort=recentupdate&limit=25", token, ctx
    )
    open_prs = _fetch_json(f"{proxy_url}/api/v1/repos/{repo}/pulls?state=open&limit=25", token, ctx)
    open_issues = _fetch_json(
        f"{proxy_url}/api/v1/repos/{repo}/issues?state=open&type=issues&limit=25", token, ctx
    )
    return {
        "closed_prs": closed_prs if isinstance(closed_prs, list) else [],
        "open_prs": open_prs if isinstance(open_prs, list) else [],
        "open_issues": open_issues if isinstance(open_issues, list) else [],
    }


def broker_fetch_repo(repo: str) -> dict[str, Any]:
    cmd = [
        "git-broker",
        "exec",
        "--forge",
        "gitea",
        "--repo",
        repo,
        "--perm",
        "pull_requests:read,issues:read,contents:read",
        "--ttl",
        "2m",
        "--reason",
        "weekly Gitea digest",
        "--",
        sys.executable,
        os.path.abspath(__file__),
        "--fetch-repo",
        repo,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"git-broker exit {proc.returncode}: {(proc.stderr or proc.stdout).strip()}")
    return json.loads(proc.stdout)


def _parse_ts(raw: Any) -> float | None:
    if not raw:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def summarize_weekly(
    repos: list[str],
    fetcher=broker_fetch_repo,
    worktrees_dir: Path | None = None,
    now_ts: float | None = None,
) -> str:
    now = datetime.datetime.now(datetime.timezone.utc).timestamp() if now_ts is None else now_ts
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
            mts = _parse_ts(pr.get("merged_at"))
            if mts is not None and mts >= week_ago:
                num = pr.get("number")
                title = pr.get("title") or "(untitled)"
                merged_lines.append(f"- **{repo}** #{num}: {title}")
        for pr in data.get("open_prs", []):
            if not isinstance(pr, dict):
                continue
            num = pr.get("number")
            title = pr.get("title") or "(untitled)"
            uts = _parse_ts(pr.get("updated_at"))
            age_h = round((now - uts) / 3600.0, 1) if uts else 0.0
            open_pr_lines.append(f"- **{repo}** PR #{num} (updated {age_h}h ago): {title}")
        for iss in data.get("open_issues", []):
            if not isinstance(iss, dict) or iss.get("pull_request"):
                continue
            uts = _parse_ts(iss.get("updated_at") or iss.get("created_at"))
            if uts is not None and uts <= stale_cutoff:
                num = iss.get("number")
                title = iss.get("title") or "(untitled)"
                age_d = round((now - uts) / 86400.0, 1)
                stale_issue_lines.append(f"- **{repo}** #{num} ({age_d}d stale): {title}")

    lines = ["### Weekly Gitea & Worktree Digest", ""]
    lines.append(f"**Merged PRs (last 7d): {len(merged_lines)}**")
    lines.extend(merged_lines or ["- None"])
    lines.append("")
    lines.append(f"**Open PRs: {len(open_pr_lines)}**")
    lines.extend(open_pr_lines or ["- None"])
    lines.append("")
    lines.append(f"**Stale Open Issues (>48h): {len(stale_issue_lines)}**")
    lines.extend(stale_issue_lines or ["- None"])
    if worktrees_dir and worktrees_dir.is_dir():
        wts = [p for p in sorted(worktrees_dir.iterdir()) if p.is_dir()]
        lines.append("")
        lines.append(f"**Local worktrees on coordinator:** {len(wts)}")
        for wt in wts[:10]:
            proc = subprocess.run(["du", "-sh", str(wt)], capture_output=True, text=True, timeout=30)
            sz = proc.stdout.split()[0] if proc.returncode == 0 and proc.stdout.strip() else "?"
            lines.append(f"- `{wt.name}` ({sz})")
    if errors:
        lines.append("")
        lines.append("**Fetch errors:**")
        lines.extend(errors)
    return "\n".join(lines).strip()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 2 and args[0] == "--fetch-repo":
        print(json.dumps(fetch_repo_weekly_via_env(args[1])))
        return 0
    repos = [
        r.strip()
        for r in os.environ.get("HERMES_GITEA_WATCH_REPOS", "").split(",")
        if r.strip()
    ]
    user_home = Path(os.environ.get("HOME", "/Users/hermes"))
    print(summarize_weekly(repos, worktrees_dir=user_home / "repos" / ".worktrees"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
