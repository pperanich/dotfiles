"""Stdlib HTTPS runner queuing a guarded Gitea integration branch squash-merge."""

from __future__ import annotations

import argparse
import json
import os
import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

FORBIDDEN_TARGET_BRANCHES = frozenset({"main", "master"})
DEFAULT_ALLOWED_BRANCHES: tuple[str, ...] = ("dev",)


def _load_token(env: Mapping[str, str]) -> str:
    token_file = env.get("HERMES_GITEA_TOKEN_FILE", "").strip()
    if token_file:
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
        if token:
            return token
    return env.get("HERMES_GITEA_TOKEN", "").strip()


def _headers(token: str, *, content_type: str | None = None) -> dict[str, str]:
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/json",
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _sha_matches(actual_sha: str, expected_sha: str) -> bool:
    actual = actual_sha.strip().lower()
    expected = expected_sha.strip().lower()
    if not actual or not expected:
        return False
    if actual == expected:
        return True
    return len(expected) >= 7 and actual.startswith(expected)


def run_merge(
    repo: str,
    pr_number: int,
    head_sha: str,
    title: str | None = None,
    message: str | None = None,
    *,
    allowed_branches: Sequence[str] = DEFAULT_ALLOWED_BRANCHES,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    source = os.environ if env is None else env
    base_url = source.get("HERMES_GITEA_URL", "").strip().rstrip("/")
    token = _load_token(source)
    if not base_url or not token:
        return {
            "ok": False,
            "status": "error",
            "error": "HERMES_GITEA_URL or HERMES_GITEA_TOKEN_FILE/HERMES_GITEA_TOKEN missing",
        }

    effective_allowed = {
        b.strip() for b in allowed_branches if isinstance(b, str) and b.strip()
    } - FORBIDDEN_TARGET_BRANCHES
    if not effective_allowed:
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": "no allowed non-main integration branches configured",
        }

    ctx = ssl.create_default_context()
    pr_url = f"{base_url}/api/v1/repos/{repo}/pulls/{pr_number}"
    pr_req = urllib.request.Request(pr_url, headers=_headers(token))
    try:
        with urllib.request.urlopen(pr_req, context=ctx, timeout=20) as resp:
            pr_data = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read(8192).decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "status": "rejected",
            "http_status": int(exc.code),
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": f"PR lookup failed: {err_body[:400] or f'HTTP {exc.code}'}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": f"PR lookup failed: {str(exc)[:400]}",
        }

    if not isinstance(pr_data, dict):
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": "PR lookup returned unexpected payload",
        }

    pr_state = str(pr_data.get("state") or "").strip().lower()
    if pr_state != "open":
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": f"PR #{pr_number} is not open (state={pr_state!r})",
        }

    if pr_data.get("draft"):
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": f"PR #{pr_number} is a draft",
        }

    base_ref = str((pr_data.get("base") or {}).get("ref") or "").strip()
    if base_ref in FORBIDDEN_TARGET_BRANCHES or base_ref not in effective_allowed:
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": f"target branch {base_ref!r} is not an allowed integration branch",
        }

    actual_head_sha = str((pr_data.get("head") or {}).get("sha") or "").strip()
    if not _sha_matches(actual_head_sha, head_sha):
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": f"PR head SHA {actual_head_sha!r} does not match reviewed head_sha {head_sha!r}",
        }

    merge_url = f"{base_url}/api/v1/repos/{repo}/pulls/{pr_number}/merge"
    payload: dict[str, object] = {
        "Do": "squash",
        "head_commit_id": actual_head_sha,
        "merge_when_checks_succeed": True,
        "delete_branch_after_merge": True,
        "force_merge": False,
    }
    if title:
        payload["MergeTitleField"] = title.strip()
    if message:
        payload["MergeMessageField"] = message.strip()

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        merge_url,
        data=body,
        method="POST",
        headers=_headers(token, content_type="application/json"),
    )
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
            code = int(resp.status)
            raw = resp.read(8192).decode("utf-8", errors="replace").strip()
            status = "merged" if code == 200 else "queued_for_ci" if code == 201 else "accepted"
            return {
                "ok": True,
                "status": status,
                "http_status": code,
                "repo": repo,
                "pr_number": pr_number,
                "head_sha": actual_head_sha,
                "base_branch": base_ref,
                "detail": raw[:400],
            }
    except urllib.error.HTTPError as exc:
        err_body = exc.read(8192).decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "status": "rejected",
            "http_status": int(exc.code),
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": actual_head_sha,
            "error": err_body[:500] or f"HTTP {exc.code}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": actual_head_sha,
            "error": str(exc)[:500],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Queue a guarded Gitea integration branch merge.")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--title", default=None)
    parser.add_argument("--message", default=None)
    parser.add_argument(
        "--allowed-branch",
        action="append",
        dest="allowed_branches",
        default=None,
        help="Allowed integration base branch (repeatable; defaults to dev; main/master always rejected).",
    )
    args = parser.parse_args(argv)
    branches = tuple(args.allowed_branches) if args.allowed_branches else DEFAULT_ALLOWED_BRANCHES
    result = run_merge(
        args.repo,
        args.pr,
        args.head_sha,
        title=args.title,
        message=args.message,
        allowed_branches=branches,
    )
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
