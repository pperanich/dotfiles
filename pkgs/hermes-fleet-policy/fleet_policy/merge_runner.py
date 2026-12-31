"""Stdlib HTTPS runner for read-only PR inspection and guarded Gitea squash auto-merges."""

from __future__ import annotations

import argparse
import json
import os
import re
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
DEFAULT_MAX_COMPARE_COMMITS = 15
_FAILED_CI_STATES = frozenset({"failure", "error"})
_SKIPPED_OR_FAILED = frozenset({"skipped", "failure", "error"})
LOCKFILE_BASENAMES = frozenset(
    {
        "Cargo.lock",
        "flake.lock",
        "bun.lock",
        "bun.lockb",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "uv.lock",
        "poetry.lock",
        "Pipfile.lock",
        "Package.resolved",
        "Podfile.lock",
        "Gemfile.lock",
        "go.sum",
    }
)
_SECRET_PATH_BASENAMES = frozenset({"keys.txt", ".env"})
_SECRET_PATH_SUFFIXES = (".key", ".pem")
_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
_SHA_PREFIX_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_AUTH_SECRET_RE = re.compile(r"(?i)(Authorization\s*:\s*\S+\s+|Bearer\s+|token\s+)[^\s\"']+")
_KNOWN_TOKEN_RE = re.compile(r"\b(?:gh[pousr]_|glpat-|sk-)[A-Za-z0-9_-]{8,}\b")


def _validate_relative_path(path: str) -> str | None:
    if not isinstance(path, str):
        return None
    cleaned = path.strip()
    if not cleaned or len(cleaned) > 512:
        return None
    if "\\" in cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    if cleaned.startswith("/"):
        return None
    parts = cleaned.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    return "/".join(parts)


def _validate_git_ref(ref: str) -> str | None:
    if not isinstance(ref, str):
        return None
    cleaned = ref.strip()
    if not _GIT_REF_RE.fullmatch(cleaned):
        return None
    if cleaned.startswith(("-", "/")) or cleaned.endswith(("/", ".lock")):
        return None
    if ".." in cleaned or "//" in cleaned:
        return None
    return cleaned


def _is_secret_path(path: str) -> bool:
    for part in path.split("/"):
        low = part.lower()
        if low in _SECRET_PATH_BASENAMES or low.startswith(".env."):
            return True
        if low.startswith("id_"):
            return True
        if any(low.endswith(sfx) for sfx in _SECRET_PATH_SUFFIXES):
            return True
    return False


def _sanitize_error(text: str, token: str, *, max_chars: int = 400) -> str:
    cleaned = text or ""
    if token:
        cleaned = cleaned.replace(token, "[REDACTED]")
    cleaned = _AUTH_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _KNOWN_TOKEN_RE.sub("[REDACTED]", cleaned)
    return cleaned.strip()[:max_chars]


def _redact_log_text(text: str, token: str) -> str:
    cleaned = _ANSI_ESCAPE_RE.sub("", text or "")
    if token:
        cleaned = cleaned.replace(token, "[REDACTED]")
    cleaned = _AUTH_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _KNOWN_TOKEN_RE.sub("[REDACTED]", cleaned)
    return cleaned


def _extract_diff_filename(header_line: str) -> str:
    rest = header_line[len("diff --git ") :].strip() if header_line.startswith("diff --git ") else header_line
    # Prefer the trailing b/<path> token, handling quoted paths.
    marker = " b/"
    if marker in rest:
        cand = rest.rsplit(marker, 1)[1].strip()
        if cand.startswith('"') and cand.endswith('"'):
            cand = cand[1:-1]
        return cand
    parts = rest.split()
    if len(parts) >= 2:
        cand = parts[-1].strip('"')
        return cand[2:] if cand.startswith("b/") else cand
    return ""


def _split_unified_diff_by_file(raw_diff: str) -> list[tuple[str, str]]:
    if not raw_diff:
        return []
    text = raw_diff.lstrip("\r\n")
    chunks: list[str] = []
    if text.startswith("diff --git "):
        parts = text.split("\ndiff --git ")
        chunks.append(parts[0])
        chunks.extend("diff --git " + p for p in parts[1:])
    elif "\ndiff --git " in text:
        parts = text.split("\ndiff --git ")
        chunks.extend("diff --git " + p for p in parts[1:])
    else:
        return []
    result: list[tuple[str, str]] = []
    for chunk in chunks:
        first_line = chunk.split("\n", 1)[0]
        fname = _extract_diff_filename(first_line)
        result.append((fname, chunk))
    return result


def filter_lockfile_diffs(raw_diff: str) -> tuple[str, list[str]]:
    """Strip lockfile hunks from a unified diff, returning ``(filtered_diff, omitted_files)``."""
    entries = _split_unified_diff_by_file(raw_diff)
    if not entries:
        return raw_diff, []
    kept: list[str] = []
    omitted: list[str] = []
    for fname, chunk in entries:
        if fname and Path(fname).name in LOCKFILE_BASENAMES:
            omitted.append(fname)
        else:
            kept.append(chunk)
    return "\n".join(kept), omitted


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


def _headers(
    token: str, *, accept: str = "application/json", content_type: str | None = None
) -> dict[str, str]:
    headers = {
        "Authorization": f"token {token}",
        "Accept": accept,
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _get_json(
    url: str, token: str, ctx: ssl.SSLContext, *, timeout: int = 20, max_bytes: int = 262_144
) -> Any:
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
            "error": f"PR lookup failed: {_sanitize_error(err_body, token) or f'HTTP {exc.code}'}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "pr_number": pr_number,
            "error": f"PR lookup failed: {_sanitize_error(str(exc), token)}",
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
        for page in range(1, 6):
            raw_files = _get_json(f"{pr_url}/files?limit=50&page={page}", token, ctx)
            if not isinstance(raw_files, list) or not raw_files:
                break
            for entry in raw_files:
                if isinstance(entry, dict):
                    files_out.append(
                        {
                            "filename": entry.get("filename"),
                            "status": entry.get("status"),
                            "additions": entry.get("additions"),
                            "deletions": entry.get("deletions"),
                        }
                    )
            if len(raw_files) < 50:
                break
    except Exception:
        files_out = []

    diff_text = ""
    diff_truncated = False
    omitted_lockfiles: list[str] = []
    try:
        raw_diff = _get_text(f"{pr_url}.diff", token, ctx, max_bytes=max(max_diff_chars * 4, 262_144))
        filtered_diff, omitted_lockfiles = filter_lockfile_diffs(raw_diff)
        if len(filtered_diff) > max_diff_chars:
            diff_text = filtered_diff[:max_diff_chars] + f"\n... [diff truncated at {max_diff_chars} chars]"
            diff_truncated = True
        else:
            diff_text = filtered_diff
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
        "files_total": len(files_out),
        "omitted_lockfiles": omitted_lockfiles,
        "diff": diff_text,
        "diff_truncated": diff_truncated,
    }


def _get_bytes(
    url: str,
    token: str,
    ctx: ssl.SSLContext,
    *,
    timeout: int = 20,
    max_bytes: int = 524_288,
) -> tuple[bytes, bool]:
    req = urllib.request.Request(url, headers=_headers(token, accept="*/*"))
    with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        return data[:max_bytes], True
    return data, False


def get_pr_file_diff(
    repo: str,
    pr_number: int,
    filename: str,
    *,
    offset: int = 0,
    limit: int = 16_000,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Fetch a bounded, paginated unified diff for a single file in a Gitea PR."""
    source = os.environ if env is None else env
    base_url = source.get("HERMES_GITEA_URL", "").strip().rstrip("/")
    token = _load_token(source)
    if not base_url or not token:
        return {
            "ok": False,
            "status": "error",
            "error": "HERMES_GITEA_URL or HERMES_GITEA_TOKEN_FILE/HERMES_GITEA_TOKEN missing",
        }
    clean_file = _validate_relative_path(filename)
    if clean_file is None:
        return {"ok": False, "status": "rejected", "error": f"invalid filename {filename!r}"}
    safe_offset = max(0, int(offset))
    safe_limit = max(256, min(32_000, int(limit)))

    ctx = ssl.create_default_context()
    pr_url = f"{base_url}/api/v1/repos/{repo}/pulls/{pr_number}"
    try:
        raw_diff = _get_text(f"{pr_url}.diff", token, ctx, max_bytes=2_097_152)
    except urllib.error.HTTPError as exc:
        err_body = exc.read(8192).decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "status": "rejected",
            "http_status": int(exc.code),
            "repo": repo,
            "pr_number": pr_number,
            "filename": clean_file,
            "error": f"PR diff lookup failed: {_sanitize_error(err_body, token) or f'HTTP {exc.code}'}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "pr_number": pr_number,
            "filename": clean_file,
            "error": f"PR diff lookup failed: {_sanitize_error(str(exc), token)}",
        }

    entries = _split_unified_diff_by_file(raw_diff)
    full_patch = next((chunk for fname, chunk in entries if fname == clean_file), None)
    if full_patch is None:
        return {
            "ok": False,
            "status": "not_found",
            "repo": repo,
            "pr_number": pr_number,
            "filename": clean_file,
            "error": f"file {clean_file!r} not found in PR #{pr_number} diff",
        }
    total_chars = len(full_patch)
    patch_slice = full_patch[safe_offset : safe_offset + safe_limit]
    end_pos = safe_offset + len(patch_slice)
    truncated = end_pos < total_chars
    return {
        "ok": True,
        "repo": repo,
        "pr_number": pr_number,
        "filename": clean_file,
        "total_chars": total_chars,
        "offset": safe_offset,
        "limit": safe_limit,
        "next_offset": end_pos if truncated else None,
        "truncated": truncated,
        "patch": patch_slice,
    }


def _commit_parent_shas(entry: Mapping[str, Any]) -> list[str]:
    parents = entry.get("parents")
    if not isinstance(parents, list):
        return []
    out: list[str] = []
    for item in parents:
        if isinstance(item, dict):
            sha = str(item.get("sha") or "").strip()
            if sha:
                out.append(sha)
    return out


def compare_commits(
    repo: str,
    base_sha: str,
    head_sha: str,
    *,
    max_diff_chars: int = DEFAULT_MAX_DIFF_CHARS,
    max_commits: int = DEFAULT_MAX_COMPARE_COMMITS,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Fetch an incremental commit-range diff between base_sha and head_sha for follow-up reviews."""
    source = os.environ if env is None else env
    base_url = source.get("HERMES_GITEA_URL", "").strip().rstrip("/")
    token = _load_token(source)
    if not base_url or not token:
        return {
            "ok": False,
            "status": "error",
            "error": "HERMES_GITEA_URL or HERMES_GITEA_TOKEN_FILE/HERMES_GITEA_TOKEN missing",
        }
    clean_base = str(base_sha or "").strip()
    clean_head = str(head_sha or "").strip()
    if not _SHA_PREFIX_RE.fullmatch(clean_base) or not _SHA_PREFIX_RE.fullmatch(clean_head):
        return {
            "ok": False,
            "status": "rejected",
            "error": "base_sha and head_sha must be 7-40 char hex commit SHAs",
        }
    safe_max_chars = max(1000, min(45_000, int(max_diff_chars)))
    safe_max_commits = max(1, min(30, int(max_commits)))

    if _sha_matches(clean_head, clean_base) or _sha_matches(clean_base, clean_head):
        return {
            "ok": True,
            "repo": repo,
            "base_sha": clean_base,
            "head_sha": clean_head,
            "no_changes": True,
            "rebased_or_diverged": False,
            "total_commits": 0,
            "commits": [],
            "files": [],
            "omitted_lockfiles": [],
            "diff": "",
            "diff_truncated": False,
            "commits_truncated": False,
        }

    ctx = ssl.create_default_context()
    q_base = urllib.parse.quote(clean_base, safe="")
    q_head = urllib.parse.quote(clean_head, safe="")
    cmp_url = f"{base_url}/api/v1/repos/{repo}/compare/{q_base}...{q_head}"
    try:
        cmp_data = _get_json(cmp_url, token, ctx, max_bytes=524_288)
    except urllib.error.HTTPError as exc:
        err_body = exc.read(8192).decode("utf-8", errors="replace").strip()
        if int(exc.code) == 404:
            return {
                "ok": True,
                "repo": repo,
                "base_sha": clean_base,
                "head_sha": clean_head,
                "no_changes": False,
                "rebased_or_diverged": True,
                "reason": "compare returned 404 (force-pushed, rebased, or missing base commit); fall back to gitea_inspect_pr",
                "total_commits": 0,
                "commits": [],
                "files": [],
                "omitted_lockfiles": [],
                "diff": "",
                "diff_truncated": False,
                "commits_truncated": False,
            }
        return {
            "ok": False,
            "status": "rejected",
            "http_status": int(exc.code),
            "repo": repo,
            "base_sha": clean_base,
            "head_sha": clean_head,
            "error": f"compare lookup failed: {_sanitize_error(err_body, token) or f'HTTP {exc.code}'}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "base_sha": clean_base,
            "head_sha": clean_head,
            "error": f"compare lookup failed: {_sanitize_error(str(exc), token)}",
        }

    if not isinstance(cmp_data, dict):
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "base_sha": clean_base,
            "head_sha": clean_head,
            "error": "compare lookup returned unexpected payload",
        }

    raw_commits = [c for c in (cmp_data.get("commits") or []) if isinstance(c, dict) and c.get("sha")]
    total_commits = int(cmp_data.get("total_commits") or len(raw_commits))
    if total_commits == 0 or not raw_commits:
        return {
            "ok": True,
            "repo": repo,
            "base_sha": clean_base,
            "head_sha": clean_head,
            "no_changes": False,
            "rebased_or_diverged": True,
            "reason": "compare returned 0 commits between distinct SHAs (base is not an ancestor of head); fall back to gitea_inspect_pr",
            "total_commits": 0,
            "commits": [],
            "files": [],
            "omitted_lockfiles": [],
            "diff": "",
            "diff_truncated": False,
            "commits_truncated": False,
        }

    # Three-dot compare still returns commits after a rebase; verify base_sha is directly in the parent chain.
    if len(raw_commits) >= total_commits:
        has_base_parent = any(
            _sha_matches(parent_sha, clean_base)
            for entry in raw_commits
            for parent_sha in _commit_parent_shas(entry)
        )
        if not has_base_parent:
            return {
                "ok": True,
                "repo": repo,
                "base_sha": clean_base,
                "head_sha": clean_head,
                "no_changes": False,
                "rebased_or_diverged": True,
                "reason": "base_sha is not a parent of the compared commit chain (branch rebased or force-pushed); fall back to gitea_inspect_pr",
                "total_commits": total_commits,
                "commits": [],
                "files": [],
                "omitted_lockfiles": [],
                "diff": "",
                "diff_truncated": False,
                "commits_truncated": False,
            }

    # Normalize newest-first API responses into chronological order (oldest fix commit first).
    ordered = list(raw_commits)
    if len(ordered) > 1 and _sha_matches(str(ordered[0].get("sha") or ""), clean_head):
        ordered.reverse()

    commits_out: list[dict[str, Any]] = []
    files_by_name: dict[str, dict[str, Any]] = {}
    for entry in ordered:
        c_sha = str(entry.get("sha") or "").strip()
        commit_obj = entry.get("commit") if isinstance(entry.get("commit"), dict) else {}
        msg = str(commit_obj.get("message") or "").strip()
        subject = msg.splitlines()[0][:160] if msg else ""
        c_files = entry.get("files") if isinstance(entry.get("files"), list) else []
        for fentry in c_files:
            if isinstance(fentry, dict) and fentry.get("filename"):
                fname = str(fentry["filename"])
                files_by_name[fname] = {
                    "filename": fname,
                    "status": fentry.get("status"),
                }
        commits_out.append(
            {
                "sha": c_sha,
                "subject": subject,
                "stats": entry.get("stats") if isinstance(entry.get("stats"), dict) else None,
            }
        )

    commits_truncated = len(commits_out) > safe_max_commits
    selected_commits = commits_out[:safe_max_commits]

    diff_parts: list[str] = []
    omitted_lockfiles: list[str] = []
    seen_omitted: set[str] = set()
    used_chars = 0
    diff_truncated = False

    for cinfo in selected_commits:
        c_sha = cinfo["sha"]
        try:
            raw_cdiff = _get_text(
                f"{base_url}/api/v1/repos/{repo}/git/commits/{urllib.parse.quote(c_sha, safe='')}.diff",
                token,
                ctx,
                max_bytes=max(safe_max_chars * 4, 262_144),
            )
        except Exception:
            continue
        filtered_cdiff, c_omitted = filter_lockfile_diffs(raw_cdiff)
        for lf in c_omitted:
            if lf not in seen_omitted:
                seen_omitted.add(lf)
                omitted_lockfiles.append(lf)
        block = f"# commit {c_sha[:12]}: {cinfo['subject']}\n{filtered_cdiff.strip()}\n"
        if used_chars + len(block) > safe_max_chars:
            rem = safe_max_chars - used_chars
            if rem > 0:
                diff_parts.append(block[:rem])
            diff_parts.append(f"\n... [diff truncated at {safe_max_chars} chars]")
            diff_truncated = True
            break
        diff_parts.append(block)
        used_chars += len(block)

    return {
        "ok": True,
        "repo": repo,
        "base_sha": clean_base,
        "head_sha": clean_head,
        "no_changes": False,
        "rebased_or_diverged": False,
        "total_commits": total_commits,
        "commits": selected_commits,
        "commits_truncated": commits_truncated,
        "files": list(files_by_name.values()),
        "files_total": len(files_by_name),
        "omitted_lockfiles": omitted_lockfiles,
        "diff": "\n".join(part.rstrip("\n") for part in diff_parts if part),
        "diff_truncated": diff_truncated,
    }


def get_file_at_ref(
    repo: str,
    ref: str,
    path: str,
    *,
    start_line: int = 1,
    end_line: int = 200,
    max_chars: int = 24_000,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Read a bounded line slice of a non-secret text file at a Gitea ref."""
    source = os.environ if env is None else env
    base_url = source.get("HERMES_GITEA_URL", "").strip().rstrip("/")
    token = _load_token(source)
    if not base_url or not token:
        return {
            "ok": False,
            "status": "error",
            "error": "HERMES_GITEA_URL or HERMES_GITEA_TOKEN_FILE/HERMES_GITEA_TOKEN missing",
        }
    clean_ref = _validate_git_ref(ref)
    if clean_ref is None:
        return {"ok": False, "status": "rejected", "error": f"invalid git ref {ref!r}"}
    clean_path = _validate_relative_path(path)
    if clean_path is None:
        return {"ok": False, "status": "rejected", "error": f"invalid path {path!r}"}
    if _is_secret_path(clean_path):
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "ref": clean_ref,
            "path": clean_path,
            "error": f"path {clean_path!r} is excluded as a sensitive file",
        }
    if start_line < 1 or end_line < start_line:
        return {"ok": False, "status": "rejected", "error": "invalid line range"}
    clamped_end = min(end_line, start_line + 399)
    safe_max_chars = max(256, min(24_000, int(max_chars)))

    quoted_path = urllib.parse.quote(clean_path, safe="/")
    quoted_ref = urllib.parse.quote(clean_ref, safe="")
    raw_url = f"{base_url}/api/v1/repos/{repo}/raw/{quoted_path}?ref={quoted_ref}"
    ctx = ssl.create_default_context()
    try:
        raw_bytes, file_truncated = _get_bytes(raw_url, token, ctx, max_bytes=524_288)
    except urllib.error.HTTPError as exc:
        err_body = exc.read(8192).decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "status": "rejected",
            "http_status": int(exc.code),
            "repo": repo,
            "ref": clean_ref,
            "path": clean_path,
            "error": f"file lookup failed: {_sanitize_error(err_body, token) or f'HTTP {exc.code}'}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "ref": clean_ref,
            "path": clean_path,
            "error": f"file lookup failed: {_sanitize_error(str(exc), token)}",
        }

    if b"\x00" in raw_bytes:
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "ref": clean_ref,
            "path": clean_path,
            "error": "binary file not supported",
        }
    lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
    total_lines = len(lines)
    selected = lines[start_line - 1 : clamped_end]
    actual_end = min(clamped_end, total_lines) if total_lines else 0
    numbered = "\n".join(f"{start_line + idx}: {line}" for idx, line in enumerate(selected))
    truncated = file_truncated or clamped_end < end_line
    if len(numbered) > safe_max_chars:
        numbered = numbered[:safe_max_chars]
        truncated = True
    return {
        "ok": True,
        "repo": repo,
        "ref": clean_ref,
        "path": clean_path,
        "total_lines": total_lines,
        "start_line": start_line,
        "end_line": actual_end,
        "truncated": truncated,
        "content": numbered,
    }


def inspect_ci_jobs(
    repo: str,
    *,
    run_id: int | None = None,
    head_sha: str | None = None,
    include_failed_log_tail: bool = False,
    max_log_chars: int = 4_000,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Inspect Gitea Actions run jobs and optional redacted tail logs for failed jobs."""
    source = os.environ if env is None else env
    base_url = source.get("HERMES_GITEA_URL", "").strip().rstrip("/")
    token = _load_token(source)
    if not base_url or not token:
        return {
            "ok": False,
            "status": "error",
            "error": "HERMES_GITEA_URL or HERMES_GITEA_TOKEN_FILE/HERMES_GITEA_TOKEN missing",
        }
    if run_id is None and not head_sha:
        return {"ok": False, "status": "rejected", "error": "run_id or head_sha is required"}
    if head_sha is not None and not _SHA_PREFIX_RE.fullmatch(head_sha.strip()):
        return {"ok": False, "status": "rejected", "error": "head_sha must be a 7-40 char hex SHA"}
    safe_log_chars = max(256, min(8_000, int(max_log_chars)))
    ctx = ssl.create_default_context()

    matched_runs: list[dict[str, Any]] = []
    target_run_id = run_id
    try:
        if target_run_id is None and head_sha is not None:
            want_sha = head_sha.strip().lower()
            runs_payload = _get_json(f"{base_url}/api/v1/repos/{repo}/actions/runs?limit=20", token, ctx)
            raw_runs = runs_payload.get("workflow_runs") if isinstance(runs_payload, dict) else []
            for item in raw_runs or []:
                if not isinstance(item, dict):
                    continue
                rsha = str(item.get("head_sha") or "").strip().lower()
                if rsha and (rsha == want_sha or rsha.startswith(want_sha)):
                    matched_runs.append(
                        {
                            "id": item.get("id"),
                            "name": item.get("name") or item.get("display_title"),
                            "status": item.get("status"),
                            "conclusion": item.get("conclusion"),
                            "head_sha": item.get("head_sha"),
                            "html_url": item.get("html_url"),
                        }
                    )
            if not matched_runs:
                return {
                    "ok": True,
                    "repo": repo,
                    "head_sha": head_sha.strip(),
                    "run_id": None,
                    "runs": [],
                    "jobs": [],
                }
            target_run_id = int(matched_runs[0]["id"])

        jobs_payload = _get_json(
            f"{base_url}/api/v1/repos/{repo}/actions/runs/{target_run_id}/jobs",
            token,
            ctx,
        )
    except urllib.error.HTTPError as exc:
        err_body = exc.read(8192).decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "status": "rejected",
            "http_status": int(exc.code),
            "repo": repo,
            "run_id": target_run_id,
            "error": f"CI jobs lookup failed: {_sanitize_error(err_body, token) or f'HTTP {exc.code}'}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "run_id": target_run_id,
            "error": f"CI jobs lookup failed: {_sanitize_error(str(exc), token)}",
        }

    raw_jobs = (
        jobs_payload.get("jobs")
        if isinstance(jobs_payload, dict)
        else (jobs_payload if isinstance(jobs_payload, list) else [])
    )
    jobs_out: list[dict[str, Any]] = []
    log_fetches = 0
    for job in (raw_jobs or [])[:50]:
        if not isinstance(job, dict):
            continue
        steps_out = [
            {
                "name": st.get("name"),
                "status": st.get("status"),
                "conclusion": st.get("conclusion"),
            }
            for st in (job.get("steps") or [])[:50]
            if isinstance(st, dict)
        ]
        job_entry: dict[str, Any] = {
            "id": job.get("id"),
            "name": job.get("name"),
            "status": job.get("status"),
            "conclusion": job.get("conclusion"),
            "started_at": job.get("started_at"),
            "completed_at": job.get("completed_at"),
            "steps": steps_out,
        }
        conclusion = str(job.get("conclusion") or "").strip().lower()
        status = str(job.get("status") or "").strip().lower()
        is_failed = conclusion in {"failure", "cancelled", "timed_out"} or status == "failure"
        if include_failed_log_tail and is_failed and job.get("id") and log_fetches < 3:
            log_fetches += 1
            try:
                log_url = f"{base_url}/api/v1/repos/{repo}/actions/jobs/{job['id']}/logs"
                raw_log = _get_text(log_url, token, ctx, max_bytes=262_144)
                redacted = _redact_log_text(raw_log, token)
                job_entry["log_tail"] = redacted[-safe_log_chars:]
                job_entry["log_truncated"] = len(redacted) > safe_log_chars
            except Exception as exc:
                job_entry["log_error"] = _sanitize_error(str(exc), token)
        jobs_out.append(job_entry)

    return {
        "ok": True,
        "repo": repo,
        "run_id": target_run_id,
        "head_sha": head_sha.strip() if head_sha else None,
        "runs": matched_runs,
        "jobs": jobs_out,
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
    if (
        statuses
        and status_counts["success"] == 0
        and status_counts["pending"] == 0
        and status_counts["skipped"] > 0
    ):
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
    def _post_merge(commit_sha: str) -> tuple[int, str]:
        payload: dict[str, object] = {
            "Do": "squash",
            "head_commit_id": commit_sha,
            "merge_when_checks_succeed": True,
            "delete_branch_after_merge": True,
            "force_merge": False,
        }
        if title:
            payload["MergeTitleField"] = title.strip()
        if message:
            payload["MergeMessageField"] = message.strip()
        req = urllib.request.Request(
            merge_url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=_headers(token, content_type="application/json"),
        )
        with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
            return int(resp.status), resp.read(8192).decode("utf-8", errors="replace").strip()

    def _try_refresh_outdated_branch() -> tuple[str | None, str | None]:
        """Merge base branch into PR when Gitea holds a green PR due to block_on_outdated_branch."""
        merge_base = str(pr_data.get("merge_base") or "").strip()
        if not merge_base:
            return None, None
        try:
            br = _get_json(f"{base_url}/api/v1/repos/{repo}/branches/{urllib.parse.quote(base_ref, safe='')}", token, ctx)
        except Exception:
            return None, None
        base_tip = str(((br or {}).get("commit") or {}).get("id") or "").strip() if isinstance(br, dict) else ""
        if not base_tip or _sha_matches(merge_base, base_tip):
            return None, None

        # Cancel stale auto-merge on the outdated SHA before updating the PR branch.
        del_req = urllib.request.Request(merge_url, method="DELETE", headers=_headers(token))
        try:
            with urllib.request.urlopen(del_req, context=ctx, timeout=20):
                pass
        except urllib.error.HTTPError as exc:
            if int(exc.code) != 404:
                return None, f"failed cancelling stale auto-merge before branch update (HTTP {exc.code})"
        except Exception as exc:
            return None, f"failed cancelling stale auto-merge before branch update: {exc}"

        upd_url = f"{base_url}/api/v1/repos/{repo}/pulls/{pr_number}/update?style=merge"
        upd_req = urllib.request.Request(upd_url, data=b"", method="POST", headers=_headers(token))
        try:
            with urllib.request.urlopen(upd_req, context=ctx, timeout=30):
                pass
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace").strip()
            return None, f"PR branch is outdated behind {base_ref} and auto-update failed: {_sanitize_error(detail, token) or f'HTTP {exc.code}'}"
        except Exception as exc:
            return None, f"PR branch is outdated behind {base_ref} and auto-update failed: {_sanitize_error(str(exc), token)}"

        try:
            refreshed_pr = _get_json(pr_url, token, ctx)
        except Exception as exc:
            return None, f"failed reading refreshed PR head after branch update: {_sanitize_error(str(exc), token)}"
        new_sha = str((refreshed_pr.get("head") or {}).get("sha") or "").strip() if isinstance(refreshed_pr, dict) else ""
        if not new_sha or _sha_matches(new_sha, actual_head_sha):
            return None, None
        if isinstance(refreshed_pr, dict) and refreshed_pr.get("mergeable") is False:
            return None, f"PR #{pr_number} became unmergeable after updating onto {base_ref}"
        return new_sha, None

    try:
        code, raw = _post_merge(actual_head_sha)
        status = "merged" if code == 200 else "queued_for_ci" if code == 201 else "accepted"
        effective_sha = actual_head_sha
        branch_updated = False

        # Green PR held as queued_for_ci usually means block_on_outdated_branch=true; refresh once.
        if status == "queued_for_ci" and ci_state == "success":
            new_sha, refresh_err = _try_refresh_outdated_branch()
            if refresh_err:
                return {
                    "ok": False,
                    "status": "rejected",
                    "repo": repo,
                    "pr_number": pr_number,
                    "head_sha": actual_head_sha,
                    "error": refresh_err[:500],
                }
            if new_sha:
                code, raw = _post_merge(new_sha)
                status = "merged" if code == 200 else "queued_for_ci" if code == 201 else "accepted"
                effective_sha = new_sha
                branch_updated = True
                ci_state = "pending"

        out: dict[str, Any] = {
            "ok": True,
            "status": status,
            "http_status": code,
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": effective_sha,
            "base_branch": base_ref,
            "ci_state": ci_state,
            "status_counts": status_counts,
            "detail": raw[:400],
        }
        if branch_updated:
            out["branch_updated"] = True
            out["previous_head_sha"] = actual_head_sha
        if status == "queued_for_ci":
            marker = f"<!-- hermes-queued-merge: repo={repo} pr={pr_number} sha={effective_sha} -->"
            out["kanban_marker"] = marker
            out["next_action"] = (
                "Do NOT call kanban_complete or kanban_block yet. Call kanban_schedule with reason "
                f"including kanban_marker ({marker}) so gitea-ci-watch completes on merge or reopens "
                "on CI failure without tripping block_loop_detected."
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


_VALID_REVIEW_EVENTS = frozenset({"APPROVED", "REQUEST_CHANGES", "COMMENT"})


def _load_critic_token(env: Mapping[str, str]) -> str:
    token_file = env.get("HERMES_GITEA_CRITIC_TOKEN_FILE", "").strip()
    if token_file:
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
        if token:
            return token
    return env.get("HERMES_GITEA_CRITIC_TOKEN", "").strip()


def submit_pr_review(
    repo: str,
    pr_number: int,
    head_sha: str,
    event: str,
    body: str,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Post a Gitea PR review using exclusively the critic review token (never falls back to hermes-bot)."""
    source = os.environ if env is None else env
    base_url = source.get("HERMES_GITEA_URL", "").strip().rstrip("/")
    token = _load_critic_token(source)
    if not base_url or not token:
        return {
            "ok": False,
            "status": "error",
            "error": "HERMES_GITEA_URL or HERMES_GITEA_CRITIC_TOKEN_FILE/HERMES_GITEA_CRITIC_TOKEN missing",
        }
    norm_event = str(event or "").strip().upper()
    if norm_event not in _VALID_REVIEW_EVENTS:
        return {
            "ok": False,
            "status": "rejected",
            "error": f"invalid review event {event!r}; expected APPROVED, REQUEST_CHANGES, or COMMENT",
        }
    clean_body = str(body or "").strip()
    if norm_event == "REQUEST_CHANGES" and not clean_body:
        return {
            "ok": False,
            "status": "rejected",
            "error": "body is required when event is REQUEST_CHANGES",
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
            "error": f"PR lookup failed: {_sanitize_error(err_body, token) or f'HTTP {exc.code}'}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "pr_number": pr_number,
            "error": f"PR lookup failed: {_sanitize_error(str(exc), token)}",
        }

    if not isinstance(pr_data, dict):
        return {"ok": False, "status": "error", "error": "PR lookup returned unexpected payload"}
    if str(pr_data.get("state") or "").strip().lower() != "open":
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "error": f"PR #{pr_number} is not open",
        }
    actual_head = str((pr_data.get("head") or {}).get("sha") or "").strip()
    if not _sha_matches(actual_head, head_sha):
        return {
            "ok": False,
            "status": "rejected",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": actual_head,
            "error": f"PR #{pr_number} head SHA {actual_head[:12]} does not match reviewed {head_sha[:12]}",
        }

    review_url = f"{base_url}/api/v1/repos/{repo}/pulls/{pr_number}/reviews"
    payload = {"event": norm_event, "body": clean_body, "commit_id": actual_head}
    req = urllib.request.Request(
        review_url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers=_headers(token, content_type="application/json"),
    )
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=20) as resp:
            raw = resp.read(32768).decode("utf-8", errors="replace").strip()
            data = json.loads(raw) if raw else {}
            return {
                "ok": True,
                "status": "submitted",
                "http_status": int(resp.status),
                "repo": repo,
                "pr_number": pr_number,
                "head_sha": actual_head,
                "event": norm_event,
                "review_id": data.get("id") if isinstance(data, dict) else None,
            }
    except urllib.error.HTTPError as exc:
        err_body = exc.read(8192).decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "status": "rejected",
            "http_status": int(exc.code),
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": actual_head,
            "error": f"review submission failed: {_sanitize_error(err_body, token) or f'HTTP {exc.code}'}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": "error",
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": actual_head,
            "error": f"review submission failed: {_sanitize_error(str(exc), token)}",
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
