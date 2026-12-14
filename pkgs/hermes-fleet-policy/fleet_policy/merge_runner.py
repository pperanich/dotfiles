"""Stdlib HTTPS runner for read-only PR inspection and guarded Gitea squash auto-merges."""

from __future__ import annotations

import argparse
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

DENIED_REPOS = frozenset({"pperanich/dotfiles"})
DEFAULT_ALLOWED_BRANCHES: tuple[str, ...] = ("main",)
DEFAULT_MAX_DIFF_CHARS = 32_000
_FAILED_CI_STATES = frozenset({"failure", "error"})
_SKIPPED_OR_FAILED = frozenset({"skipped", "failure", "error"})


def _summarize_statuses(statuses: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {"success": 0, "pending": 0, "failure": 0, "skipped": 0, "other": 0}
    for st in statuses:
        val = str(st.get("status") or "").strip().lower()
        if val == "success":
            counts["success"] += 1
        elif val in {"pending", "queued", "running", "in_progress"}:
            counts["pending"] += 1
        elif val in {"failure", "error", "warning"}:
            counts["failure"] += 1
        elif val == "skipped":
            counts["skipped"] += 1
        else:
            counts["other"] += 1
    return counts


def _fetch_commit_status(
    base_url: str,
    repo: str,
    sha: str,
    token: str,
    ctx: ssl.SSLContext,
) -> tuple[str, list[dict[str, Any]]]:
    if not sha:
        return "unknown", []
    try:
        raw_status = _get_json(f"{base_url}/api/v1/repos/{repo}/commits/{sha}/status", token, ctx)
    except Exception:
        return "unknown", []
    if not isinstance(raw_status, dict):
        return "unknown", []
    ci_state = str(raw_status.get("state") or "unknown").strip().lower() or "unknown"
    statuses_out: list[dict[str, Any]] = []
    for st in (raw_status.get("statuses") or [])[:50]:
        if isinstance(st, dict):
            statuses_out.append(
                {
                    "context": st.get("context"),
                    "status": st.get("status"),
                    "description": st.get("description"),
                }
            )
    return ci_state, statuses_out


def _fetch_branch_head_sha(
    base_url: str,
    repo: str,
    branch: str,
    token: str,
    ctx: ssl.SSLContext,
) -> str:
    if not branch:
        return ""
    encoded = urllib.parse.quote(branch, safe="")
    try:
        data = _get_json(f"{base_url}/api/v1/repos/{repo}/branches/{encoded}", token, ctx)
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    commit = data.get("commit") if isinstance(data.get("commit"), dict) else {}
    return str(commit.get("id") or "").strip()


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


def _headers(token: str, *, accept: str = "application/json", content_type: str | None = None) -> dict[str, str]:
    headers = {
        "Authorization": f"token {token}",
        "Accept": accept,
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _get_json(url: str, token: str, ctx: ssl.SSLContext, *, timeout: int = 20, max_bytes: int = 262_144) -> Any:
    req = urllib.request.Request(url, headers=_headers(token))
    with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
        return json.loads(resp.read(max_bytes).decode("utf-8", errors="replace"))


def _get_text(
    url: str,
    token: str,
    ctx: ssl.SSLContext,
    *,
    accept: str = "text/plain",
    timeout: int = 20,
    max_bytes: int = 131_072,
) -> str:
    req = urllib.request.Request(url, headers=_headers(token, accept=accept))
    with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
        return resp.read(max_bytes).decode("utf-8", errors="replace")


def inspect_pr(
    repo: str,
    pr_number: int,
    *,
    max_diff_chars: int = DEFAULT_MAX_DIFF_CHARS,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Fetch read-only Gitea PR metadata, changed files, bounded diff, and CI status."""
    source = os.environ if env is None else env
    base_url = source.get("HERMES_GITEA_URL", "").strip().rstrip("/")
    token = _load_token(source)
    if not base_url or not token:
        return {
            "ok": False,
            "status": "error",
            "error": "HERMES_GITEA_URL or HERMES_GITEA_TOKEN_FILE/HERMES_GITEA_TOKEN missing",
        }

    ctx = ssl.create_default_context()
    pr_url = f"{base_url}/api/v1/repos/{repo}/pulls/{pr_number}"
    try:
        pr_data = _get_json(pr_url, token, ctx)
    except urllib.error.HTTPError as exc:
        err_body = exc.read(8192).decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "status": "rejected",
            "http_status": int(exc.code),
            "repo": repo,
            "pr_number": pr_number,
            "error": f"PR lookup failed: {err_body[:400] or f'HTTP {exc.code}'}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "pr_number": pr_number,
            "error": f"PR lookup failed: {str(exc)[:400]}",
        }

    if not isinstance(pr_data, dict):
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "pr_number": pr_number,
            "error": "PR lookup returned unexpected payload",
        }

    head_info = pr_data.get("head") if isinstance(pr_data.get("head"), dict) else {}
    base_info = pr_data.get("base") if isinstance(pr_data.get("base"), dict) else {}
    user_info = pr_data.get("user") if isinstance(pr_data.get("user"), dict) else {}
    head_sha = str(head_info.get("sha") or "").strip()
    base_branch = str(base_info.get("ref") or "").strip()
    base_sha = str(base_info.get("sha") or "").strip()
    base_head_sha = _fetch_branch_head_sha(base_url, repo, base_branch, token, ctx)
    behind_base = bool(base_sha and base_head_sha and base_sha.lower() != base_head_sha.lower())

    files_out: list[dict[str, Any]] = []
    try:
        raw_files = _get_json(f"{pr_url}/files", token, ctx)
        if isinstance(raw_files, list):
            for entry in raw_files[:100]:
                if isinstance(entry, dict):
                    files_out.append(
                        {
                            "filename": entry.get("filename"),
                            "status": entry.get("status"),
                            "additions": entry.get("additions"),
                            "deletions": entry.get("deletions"),
                        }
                    )
    except Exception:
        files_out = []

    diff_text = ""
    diff_truncated = False
    try:
        raw_diff = _get_text(f"{pr_url}.diff", token, ctx, max_bytes=max(max_diff_chars * 2, 65_536))
        if len(raw_diff) > max_diff_chars:
            diff_text = raw_diff[:max_diff_chars] + f"\n... [diff truncated at {max_diff_chars} chars]"
            diff_truncated = True
        else:
            diff_text = raw_diff
    except Exception:
        diff_text = ""

    ci_state, statuses_out = _fetch_commit_status(base_url, repo, head_sha, token, ctx)
    status_counts = _summarize_statuses(statuses_out)

    return {
        "ok": True,
        "repo": repo,
        "pr_number": pr_number,
        "html_url": pr_data.get("html_url"),
        "title": pr_data.get("title"),
        "state": pr_data.get("state"),
        "draft": bool(pr_data.get("draft")),
        "merged": bool(pr_data.get("merged")),
        "mergeable": pr_data.get("mergeable"),
        "author": user_info.get("login"),
        "base_branch": base_branch,
        "base_sha": base_sha,
        "base_head_sha": base_head_sha,
        "behind_base": behind_base,
        "head_branch": str(head_info.get("ref") or "").strip(),
        "head_sha": head_sha,
        "body": str(pr_data.get("body") or "")[:4000],
        "ci_state": ci_state,
        "status_counts": status_counts,
        "statuses": statuses_out,
        "files": files_out,
        "diff": diff_text,
        "diff_truncated": diff_truncated,
    }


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
    required_status_contexts: Sequence[str] = (),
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

    if repo.strip().lower() in DENIED_REPOS:
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": f"repo {repo!r} is permanently excluded from automated merge",
        }

    effective_allowed = {b.strip() for b in allowed_branches if isinstance(b, str) and b.strip()}
    if not effective_allowed:
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": "no allowed merge target branches configured",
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
    if base_ref not in effective_allowed:
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "error": f"target branch {base_ref!r} is not an allowed merge target",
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

    if pr_data.get("mergeable") is False:
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": actual_head_sha,
            "error": f"PR #{pr_number} is not mergeable (merge conflict or branch state)",
        }

    ci_state, statuses = _fetch_commit_status(base_url, repo, actual_head_sha, token, ctx)
    status_counts = _summarize_statuses(statuses)
    if ci_state in _FAILED_CI_STATES:
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": actual_head_sha,
            "ci_state": ci_state,
            "status_counts": status_counts,
            "error": f"PR #{pr_number} commit status is {ci_state!r}; fix CI before queuing merge",
        }
    if statuses and status_counts["success"] == 0 and status_counts["pending"] == 0 and status_counts["skipped"] > 0:
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": actual_head_sha,
            "ci_state": ci_state,
            "status_counts": status_counts,
            "error": f"PR #{pr_number} had all completed CI checks skipped ({status_counts['skipped']} skipped, 0 passed)",
        }
    required_set = {c.strip() for c in required_status_contexts if isinstance(c, str) and c.strip()}
    if required_set:
        bad_required = [
            f"{st.get('context')}={st.get('status')}"
            for st in statuses
            if str(st.get("context") or "").strip() in required_set
            and str(st.get("status") or "").strip().lower() in _SKIPPED_OR_FAILED
        ]
        if bad_required:
            return {
                "ok": False,
                "status": "rejected",
                "repo": repo,
                "pr_number": pr_number,
                "head_sha": actual_head_sha,
                "ci_state": ci_state,
                "status_counts": status_counts,
                "error": f"PR #{pr_number} required check(s) did not pass: {', '.join(bad_required)}",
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
            out: dict[str, Any] = {
                "ok": True,
                "status": status,
                "http_status": code,
                "repo": repo,
                "pr_number": pr_number,
                "head_sha": actual_head_sha,
                "base_branch": base_ref,
                "ci_state": ci_state,
                "status_counts": status_counts,
                "detail": raw[:400],
            }
            if status == "queued_for_ci":
                marker = f"<!-- hermes-queued-merge: repo={repo} pr={pr_number} sha={actual_head_sha} -->"
                out["kanban_marker"] = marker
                out["next_action"] = (
                    "Do NOT call kanban_complete yet. Call kanban_block with kind='transient' and include "
                    f"kanban_marker ({marker}) so gitea-ci-watch completes on merge or reopens on CI failure."
                )
            return out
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
        help="Allowed merge target branch (repeatable; defaults to main; dotfiles always rejected).",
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
