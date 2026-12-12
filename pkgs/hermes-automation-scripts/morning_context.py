#!/usr/bin/env python3
"""Read-only context helper for personal's Morning Briefing and Weekly Review."""

from __future__ import annotations

import json
import os
import sqlite3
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


def collect_waiting_kanban(state_root: Path) -> list[str]:
    dbs: list[tuple[str, Path]] = []
    if (state_root / "kanban.db").is_file():
        dbs.append(("default", state_root / "kanban.db"))
    boards_dir = state_root / "kanban" / "boards"
    if boards_dir.is_dir():
        for b in sorted(boards_dir.iterdir()):
            if (b / "kanban.db").is_file():
                dbs.append((b.name, b / "kanban.db"))
    items: list[str] = []
    for board, db_path in dbs:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
                if "status" not in cols:
                    continue
                assignee_expr = "assignee" if "assignee" in cols else "''"
                rows = conn.execute(
                    f"SELECT id, status, {assignee_expr}, title FROM tasks "
                    "WHERE status IN ('blocked', 'review') ORDER BY id DESC LIMIT 15"
                ).fetchall()
            finally:
                conn.close()
        except Exception:
            continue
        for tid, status, assignee, title in rows:
            items.append(f"- [{board}] #{tid} ({status}, {assignee or 'unassigned'}): {title}")
    return items


def collect_pending_wiki_reviews(wiki_dir: Path) -> list[str]:
    rev = wiki_dir / "review"
    if not rev.is_dir():
        return []
    return [p.name for p in sorted(rev.glob("*.md")) if p.name != "README.md"]


def fetch_gitea_open_via_env(repo: str) -> dict[str, Any]:
    proxy_url = os.environ["GIT_BROKER_GITEA_PROXY_URL"].rstrip("/")
    token = os.environ["GIT_BROKER_TOKEN"]
    ctx = build_mtls_context(
        cafile=os.environ["GIT_BROKER_TLS_CA"],
        certfile=os.environ["GIT_BROKER_TLS_CERT"],
        keyfile=os.environ["GIT_BROKER_TLS_KEY"],
    )
    headers = {"Authorization": f"token {token}", "Accept": "application/json"}
    req_i = urllib.request.Request(
        f"{proxy_url}/api/v1/repos/{repo}/issues?state=open&type=issues&limit=10", headers=headers
    )
    req_p = urllib.request.Request(
        f"{proxy_url}/api/v1/repos/{repo}/pulls?state=open&limit=10", headers=headers
    )
    with urllib.request.urlopen(req_i, context=ctx, timeout=10) as r:
        issues = json.loads(r.read().decode("utf-8"))
    with urllib.request.urlopen(req_p, context=ctx, timeout=10) as r:
        pulls = json.loads(r.read().decode("utf-8"))
    return {
        "issues": [i for i in (issues if isinstance(issues, list) else []) if not i.get("pull_request")],
        "pulls": pulls if isinstance(pulls, list) else [],
    }


def broker_fetch_open(repo: str) -> dict[str, Any]:
    cmd = [
        "git-broker",
        "exec",
        "--forge",
        "gitea",
        "--repo",
        repo,
        "--perm",
        "issues:read,pull_requests:read,contents:read",
        "--ttl",
        "2m",
        "--reason",
        "morning briefing context",
        "--",
        sys.executable,
        os.path.abspath(__file__),
        "--fetch-repo",
        repo,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        return {"issues": [], "pulls": []}
    return json.loads(proc.stdout)


def build_context(
    state_root: Path,
    wiki_dir: Path,
    repos: list[str],
    fetcher=broker_fetch_open,
) -> str:
    kanban = collect_waiting_kanban(state_root)
    reviews = collect_pending_wiki_reviews(wiki_dir)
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

    lines = ["### Hermes Local Context (Read-Only)", ""]
    lines.append("**Kanban cards waiting on human (`blocked`/`review`):**")
    lines.extend(kanban or ["- None"])
    lines.append("")
    lines.append("**Pending Wiki Silver reviews (`wiki/review/`):**")
    lines.extend([f"- `{name}`" for name in reviews] or ["- None"])
    lines.append("")
    lines.append("**Open Gitea PRs & Issues (key repos):**")
    lines.extend(gitea_items or ["- None"])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 2 and args[0] == "--fetch-repo":
        print(json.dumps(fetch_gitea_open_via_env(args[1])))
        return 0
    hermes_home = Path(os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")))
    default_root = hermes_home.parent.parent if hermes_home.parent.name == "profiles" else hermes_home
    state_root = Path(os.environ.get("HERMES_STATE_ROOT", str(default_root)))
    wiki_dir = Path(os.environ.get("HERMES_WIKI_DIR", "/Users/hermes/wiki"))
    repos = [
        r.strip()
        for r in os.environ.get("HERMES_MORNING_REPOS", "pperanich/feed-me,pperanich/dotfiles").split(",")
        if r.strip()
    ]
    print(build_context(state_root, wiki_dir, repos))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
