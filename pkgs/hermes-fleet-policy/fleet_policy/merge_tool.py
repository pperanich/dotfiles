"""Critic-scoped Hermes tools for read-only Gitea PR inspection and guarded squash auto-merges."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml

from .merge_runner import (
    DEFAULT_ALLOWED_BRANCHES,
    DEFAULT_MAX_DIFF_CHARS,
    DENIED_REPOS,
    _load_critic_token,
    compare_commits,
    get_file_at_ref,
    get_pr_file_diff,
    inspect_ci_jobs,
    inspect_pr,
    run_merge,
    submit_pr_review,
)

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

INSPECT_PR_TOOL_SCHEMA: dict[str, Any] = {
    "name": "gitea_inspect_pr",
    "description": (
        "Read-only Gitea PR inspection for critic reviews. Returns PR title, body, state, "
        "draft/mergeable flags, base/head branch names, head SHA, changed files, bounded diff, "
        "and combined CI commit status."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {
                "type": "string",
                "description": "Gitea repository in owner/name format (e.g. pperanich/ferro).",
            },
            "pr_number": {"type": "integer", "minimum": 1, "description": "Pull request number on Gitea."},
            "max_diff_chars": {
                "type": "integer",
                "minimum": 1000,
                "maximum": 45000,
                "description": "Optional diff character cap (default 32000).",
            },
        },
        "required": ["repo", "pr_number"],
    },
}

PR_FILE_DIFF_TOOL_SCHEMA: dict[str, Any] = {
    "name": "gitea_get_pr_file_diff",
    "description": (
        "Read-only paginated unified diff for a single file in a Gitea PR. "
        "Use after gitea_inspect_pr when a PR diff is truncated or omits lockfiles."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "Gitea repository in owner/name format."},
            "pr_number": {"type": "integer", "minimum": 1, "description": "Pull request number."},
            "filename": {"type": "string", "description": "Exact relative file path inside the PR."},
            "offset": {
                "type": "integer",
                "minimum": 0,
                "description": "Character offset into the file diff (default 0).",
            },
            "limit": {
                "type": "integer",
                "minimum": 256,
                "maximum": 32000,
                "description": "Maximum characters to return (default 16000).",
            },
        },
        "required": ["repo", "pr_number", "filename"],
    },
}

COMPARE_COMMITS_TOOL_SCHEMA: dict[str, Any] = {
    "name": "gitea_compare_commits",
    "description": (
        "Read-only incremental commit-range diff between base_sha and head_sha for follow-up critic reviews. "
        "Returns ordered fix commits, deduplicated changed files, lockfile-filtered diff, and "
        "rebased_or_diverged=true when the branch was force-pushed or rebased (fall back to gitea_inspect_pr)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {
                "type": "string",
                "description": "Gitea repository in owner/name format (e.g. pperanich/ferro).",
            },
            "base_sha": {"type": "string", "description": "Previously reviewed 7-40 char commit SHA."},
            "head_sha": {"type": "string", "description": "Current PR head 7-40 char commit SHA."},
            "max_diff_chars": {
                "type": "integer",
                "minimum": 1000,
                "maximum": 45000,
                "description": "Optional diff character cap (default 32000).",
            },
        },
        "required": ["repo", "base_sha", "head_sha"],
    },
}

FILE_AT_REF_TOOL_SCHEMA: dict[str, Any] = {
    "name": "gitea_get_file_at_ref",
    "description": (
        "Read-only line-bounded text file read at a Gitea branch, tag, or commit SHA. "
        "Blocks binary and sensitive secret files (.env, keys.txt, id_*, *.pem, *.key)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "Gitea repository in owner/name format."},
            "ref": {"type": "string", "description": "Git branch, tag, or commit SHA."},
            "path": {"type": "string", "description": "Relative POSIX file path in the repository."},
            "start_line": {"type": "integer", "minimum": 1, "description": "1-based start line (default 1)."},
            "end_line": {
                "type": "integer",
                "minimum": 1,
                "description": "1-based inclusive end line (default 200, max span 400).",
            },
        },
        "required": ["repo", "ref", "path"],
    },
}

INSPECT_CI_JOBS_TOOL_SCHEMA: dict[str, Any] = {
    "name": "gitea_inspect_ci_jobs",
    "description": (
        "Read-only Gitea Actions run and job inspection by run_id or head_sha, "
        "with optional redacted tail logs for up to 3 failed jobs."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "Gitea repository in owner/name format."},
            "run_id": {"type": "integer", "minimum": 1, "description": "Optional Actions workflow run ID."},
            "head_sha": {
                "type": "string",
                "description": "Optional 7-40 char commit SHA to find matching runs.",
            },
            "include_failed_log_tail": {
                "type": "boolean",
                "description": "Include redacted tail logs for up to 3 failed jobs (default false).",
            },
            "max_log_chars": {
                "type": "integer",
                "minimum": 256,
                "maximum": 8000,
                "description": "Maximum redacted log tail characters per failed job (default 4000).",
            },
        },
        "required": ["repo"],
    },
}

MERGE_TOOL_SCHEMA: dict[str, Any] = {
    "name": "gitea_queue_integration_merge",
    "description": (
        "Queue a guarded squash auto-merge (merge_when_checks_succeed=true, "
        "delete_branch_after_merge=true) for an approved Gitea PR on an explicitly allowlisted "
        "app repo targeting an allowed branch (main). Verifies the PR is open, non-draft, "
        "targets an allowed branch, and matches head_sha before queuing. Never merges dotfiles."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {
                "type": "string",
                "description": "Gitea repository in owner/name format (e.g. pperanich/ferro).",
            },
            "pr_number": {"type": "integer", "minimum": 1, "description": "Pull request number on Gitea."},
            "head_sha": {"type": "string", "description": "Exact reviewed commit SHA of the PR head branch."},
            "title": {"type": "string", "description": "Optional Conventional Commit squash title."},
            "message": {"type": "string", "description": "Optional squash commit message body."},
        },
        "required": ["repo", "pr_number", "head_sha"],
    },
}

SUBMIT_REVIEW_TOOL_SCHEMA: dict[str, Any] = {
    "name": "gitea_submit_pr_review",
    "description": (
        "Submit a formal Gitea PR review (APPROVED, REQUEST_CHANGES, or COMMENT) bound to the exact "
        "reviewed head_sha using the dedicated critic account token (never falls back to hermes-bot)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "Gitea repository in owner/name format."},
            "pr_number": {"type": "integer", "minimum": 1, "description": "Pull request number on Gitea."},
            "head_sha": {"type": "string", "description": "Exact reviewed 7-40 char commit SHA."},
            "event": {
                "type": "string",
                "enum": ["APPROVED", "REQUEST_CHANGES", "COMMENT"],
                "description": "Gitea review event type.",
            },
            "body": {"type": "string", "description": "Review summary (required for REQUEST_CHANGES)."},
        },
        "required": ["repo", "pr_number", "head_sha", "event", "body"],
    },
}


def _active_hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        raw = os.environ.get("HERMES_HOME", "").strip()
        return Path(raw).expanduser() if raw else Path.home() / ".hermes"


def _fleet_policy_settings(*, hermes_home: Path | None = None) -> dict[str, Any]:
    home = hermes_home or _active_hermes_home()
    cfg_path = home / "config.yaml"
    if not cfg_path.is_file():
        return {}
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(data, dict):
        return {}
    entries = (
        ((data.get("plugins") or {}).get("entries") or {}) if isinstance(data.get("plugins"), dict) else {}
    )
    fp_entry = entries.get("fleet-policy") if isinstance(entries, dict) else None
    settings = fp_entry.get("settings") if isinstance(fp_entry, dict) else None
    return settings if isinstance(settings, dict) else {}


def is_merge_allowed_for_active_profile(*, hermes_home: Path | None = None) -> bool:
    return _fleet_policy_settings(hermes_home=hermes_home).get("allow_integration_merge") is True


def is_submit_review_allowed_for_active_profile(
    *,
    hermes_home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Expose gitea_submit_pr_review only when dedicated critic Gitea auth is actually configured."""
    if not is_merge_allowed_for_active_profile(hermes_home=hermes_home):
        return False
    source = os.environ if env is None else env
    return bool(_load_critic_token(source))


def is_gitea_read_allowed_for_active_profile(*, hermes_home: Path | None = None) -> bool:
    settings = _fleet_policy_settings(hermes_home=hermes_home)
    return settings.get("allow_gitea_read") is True or settings.get("allow_integration_merge") is True


def handle_gitea_inspect_pr(
    params: dict[str, Any],
    *,
    hermes_home: Path | None = None,
    inspect_fn: Callable[..., dict[str, Any]] = inspect_pr,
) -> str:
    if not is_gitea_read_allowed_for_active_profile(hermes_home=hermes_home):
        return json.dumps({"ok": False, "error": "PR inspection tool is disabled for this profile"})

    repo = str(params.get("repo") or "").strip()
    if not _REPO_RE.fullmatch(repo):
        return json.dumps({"ok": False, "error": f"invalid repo {repo!r}; expected owner/name"})

    raw_pr = params.get("pr_number")
    if isinstance(raw_pr, bool) or not isinstance(raw_pr, int) or raw_pr < 1:
        return json.dumps({"ok": False, "error": "pr_number must be a positive integer"})

    raw_cap = params.get("max_diff_chars")
    if raw_cap is None:
        max_diff_chars = DEFAULT_MAX_DIFF_CHARS
    elif isinstance(raw_cap, bool) or not isinstance(raw_cap, int) or raw_cap < 1000 or raw_cap > 45_000:
        return json.dumps({"ok": False, "error": "max_diff_chars must be an integer between 1000 and 45000"})
    else:
        max_diff_chars = raw_cap

    result = inspect_fn(repo, raw_pr, max_diff_chars=max_diff_chars)
    return json.dumps(result)


def handle_gitea_get_pr_file_diff(
    params: dict[str, Any],
    *,
    hermes_home: Path | None = None,
    file_diff_fn: Callable[..., dict[str, Any]] = get_pr_file_diff,
) -> str:
    if not is_gitea_read_allowed_for_active_profile(hermes_home=hermes_home):
        return json.dumps({"ok": False, "error": "Gitea read tools are disabled for this profile"})

    repo = str(params.get("repo") or "").strip()
    if not _REPO_RE.fullmatch(repo):
        return json.dumps({"ok": False, "error": f"invalid repo {repo!r}; expected owner/name"})

    raw_pr = params.get("pr_number")
    if isinstance(raw_pr, bool) or not isinstance(raw_pr, int) or raw_pr < 1:
        return json.dumps({"ok": False, "error": "pr_number must be a positive integer"})

    filename = str(params.get("filename") or "").strip()
    if not filename:
        return json.dumps({"ok": False, "error": "filename is required"})

    raw_offset = params.get("offset")
    if raw_offset is None:
        offset = 0
    elif isinstance(raw_offset, bool) or not isinstance(raw_offset, int) or raw_offset < 0:
        return json.dumps({"ok": False, "error": "offset must be a non-negative integer"})
    else:
        offset = raw_offset

    raw_limit = params.get("limit")
    if raw_limit is None:
        limit = 16_000
    elif (
        isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or raw_limit < 256 or raw_limit > 32_000
    ):
        return json.dumps({"ok": False, "error": "limit must be an integer between 256 and 32000"})
    else:
        limit = raw_limit

    return json.dumps(file_diff_fn(repo, raw_pr, filename, offset=offset, limit=limit))


def handle_gitea_compare_commits(
    params: dict[str, Any],
    *,
    hermes_home: Path | None = None,
    compare_fn: Callable[..., dict[str, Any]] = compare_commits,
) -> str:
    if not is_gitea_read_allowed_for_active_profile(hermes_home=hermes_home):
        return json.dumps({"ok": False, "error": "Gitea read tools are disabled for this profile"})

    repo = str(params.get("repo") or "").strip()
    if not _REPO_RE.fullmatch(repo):
        return json.dumps({"ok": False, "error": f"invalid repo {repo!r}; expected owner/name"})

    base_sha = str(params.get("base_sha") or "").strip()
    if not _SHA_RE.fullmatch(base_sha):
        return json.dumps({"ok": False, "error": "base_sha must be a 7-40 character hex commit SHA"})

    head_sha = str(params.get("head_sha") or "").strip()
    if not _SHA_RE.fullmatch(head_sha):
        return json.dumps({"ok": False, "error": "head_sha must be a 7-40 character hex commit SHA"})

    raw_cap = params.get("max_diff_chars")
    if raw_cap is None:
        max_diff_chars = DEFAULT_MAX_DIFF_CHARS
    elif isinstance(raw_cap, bool) or not isinstance(raw_cap, int) or raw_cap < 1000 or raw_cap > 45_000:
        return json.dumps({"ok": False, "error": "max_diff_chars must be an integer between 1000 and 45000"})
    else:
        max_diff_chars = raw_cap

    return json.dumps(compare_fn(repo, base_sha, head_sha, max_diff_chars=max_diff_chars))


def handle_gitea_get_file_at_ref(
    params: dict[str, Any],
    *,
    hermes_home: Path | None = None,
    file_fn: Callable[..., dict[str, Any]] = get_file_at_ref,
) -> str:
    if not is_gitea_read_allowed_for_active_profile(hermes_home=hermes_home):
        return json.dumps({"ok": False, "error": "Gitea read tools are disabled for this profile"})

    repo = str(params.get("repo") or "").strip()
    if not _REPO_RE.fullmatch(repo):
        return json.dumps({"ok": False, "error": f"invalid repo {repo!r}; expected owner/name"})

    ref = str(params.get("ref") or "").strip()
    if not ref:
        return json.dumps({"ok": False, "error": "ref is required"})

    path = str(params.get("path") or "").strip()
    if not path:
        return json.dumps({"ok": False, "error": "path is required"})

    raw_start = params.get("start_line")
    if raw_start is None:
        start_line = 1
    elif isinstance(raw_start, bool) or not isinstance(raw_start, int) or raw_start < 1:
        return json.dumps({"ok": False, "error": "start_line must be an integer >= 1"})
    else:
        start_line = raw_start

    raw_end = params.get("end_line")
    if raw_end is None:
        end_line = start_line + 199
    elif isinstance(raw_end, bool) or not isinstance(raw_end, int) or raw_end < start_line:
        return json.dumps({"ok": False, "error": "end_line must be an integer >= start_line"})
    else:
        end_line = raw_end

    return json.dumps(file_fn(repo, ref, path, start_line=start_line, end_line=end_line))


def handle_gitea_inspect_ci_jobs(
    params: dict[str, Any],
    *,
    hermes_home: Path | None = None,
    ci_jobs_fn: Callable[..., dict[str, Any]] = inspect_ci_jobs,
) -> str:
    if not is_gitea_read_allowed_for_active_profile(hermes_home=hermes_home):
        return json.dumps({"ok": False, "error": "Gitea read tools are disabled for this profile"})

    repo = str(params.get("repo") or "").strip()
    if not _REPO_RE.fullmatch(repo):
        return json.dumps({"ok": False, "error": f"invalid repo {repo!r}; expected owner/name"})

    raw_run = params.get("run_id")
    if raw_run is not None and (isinstance(raw_run, bool) or not isinstance(raw_run, int) or raw_run < 1):
        return json.dumps({"ok": False, "error": "run_id must be a positive integer"})

    raw_sha = params.get("head_sha")
    head_sha = str(raw_sha).strip() if raw_sha is not None else None
    if head_sha is not None and not _SHA_RE.fullmatch(head_sha):
        return json.dumps({"ok": False, "error": "head_sha must be a 7-40 character hex commit SHA"})

    if raw_run is None and not head_sha:
        return json.dumps({"ok": False, "error": "run_id or head_sha is required"})

    include_logs = params.get("include_failed_log_tail") is True
    raw_max_log = params.get("max_log_chars")
    if raw_max_log is None:
        max_log_chars = 4_000
    elif (
        isinstance(raw_max_log, bool)
        or not isinstance(raw_max_log, int)
        or raw_max_log < 256
        or raw_max_log > 8_000
    ):
        return json.dumps({"ok": False, "error": "max_log_chars must be an integer between 256 and 8000"})
    else:
        max_log_chars = raw_max_log

    return json.dumps(
        ci_jobs_fn(
            repo,
            run_id=raw_run,
            head_sha=head_sha,
            include_failed_log_tail=include_logs,
            max_log_chars=max_log_chars,
        )
    )


def handle_gitea_queue_integration_merge(
    params: dict[str, Any],
    *,
    hermes_home: Path | None = None,
    merge_fn: Callable[..., dict[str, Any]] = run_merge,
) -> str:
    settings = _fleet_policy_settings(hermes_home=hermes_home)
    if settings.get("allow_integration_merge") is not True:
        return json.dumps({"ok": False, "error": "integration merge is disabled for this profile"})

    repo = str(params.get("repo") or "").strip()
    if not _REPO_RE.fullmatch(repo):
        return json.dumps({"ok": False, "error": f"invalid repo {repo!r}; expected owner/name"})

    raw_allowed_repos = settings.get("allowed_integration_repos")
    allowed_repos = (
        {str(r).strip() for r in raw_allowed_repos if str(r).strip()}
        if isinstance(raw_allowed_repos, list)
        else set()
    )
    if not allowed_repos or repo.lower() in DENIED_REPOS or repo not in allowed_repos:
        return json.dumps({"ok": False, "error": f"repo {repo!r} is not allowed for automated merge"})

    raw_pr = params.get("pr_number")
    if isinstance(raw_pr, bool) or not isinstance(raw_pr, int) or raw_pr < 1:
        return json.dumps({"ok": False, "error": "pr_number must be a positive integer"})

    head_sha = str(params.get("head_sha") or "").strip()
    if not _SHA_RE.fullmatch(head_sha):
        return json.dumps({"ok": False, "error": "head_sha must be a 7-40 character hex commit SHA"})

    title = str(params.get("title") or "").strip() or None
    message = str(params.get("message") or "").strip() or None
    if (title and "\u2014" in title) or (message and "\u2014" in message):
        return json.dumps({"ok": False, "error": "title and message must not contain em dashes"})

    raw_branches = settings.get("allowed_integration_branches")
    allowed_branches = (
        tuple(str(b).strip() for b in raw_branches if str(b).strip())
        if isinstance(raw_branches, list) and raw_branches
        else DEFAULT_ALLOWED_BRANCHES
    )

    raw_req_map = settings.get("required_status_contexts")
    required_contexts: tuple[str, ...] = ()
    if isinstance(raw_req_map, dict):
        repo_ctxs = raw_req_map.get(repo)
        if isinstance(repo_ctxs, list):
            required_contexts = tuple(str(c).strip() for c in repo_ctxs if str(c).strip())

    kwargs: dict[str, Any] = {
        "title": title,
        "message": message,
        "allowed_branches": allowed_branches,
    }
    if required_contexts:
        kwargs["required_status_contexts"] = required_contexts

    result = merge_fn(
        repo,
        raw_pr,
        head_sha,
        **kwargs,
    )
    return json.dumps(result)


def handle_gitea_submit_pr_review(
    params: dict[str, Any],
    *,
    hermes_home: Path | None = None,
    review_fn: Callable[..., dict[str, Any]] = submit_pr_review,
) -> str:
    if not is_merge_allowed_for_active_profile(hermes_home=hermes_home):
        return json.dumps({"ok": False, "error": "PR review submission is disabled for this profile"})

    repo = str(params.get("repo") or "").strip()
    if not _REPO_RE.fullmatch(repo):
        return json.dumps({"ok": False, "error": f"invalid repo {repo!r}; expected owner/name"})

    raw_pr = params.get("pr_number")
    if isinstance(raw_pr, bool) or not isinstance(raw_pr, int) or raw_pr < 1:
        return json.dumps({"ok": False, "error": "pr_number must be a positive integer"})

    head_sha = str(params.get("head_sha") or "").strip()
    if not _SHA_RE.fullmatch(head_sha):
        return json.dumps({"ok": False, "error": "head_sha must be a 7-40 character hex commit SHA"})

    event = str(params.get("event") or "").strip().upper()
    if event not in {"APPROVED", "REQUEST_CHANGES", "COMMENT"}:
        return json.dumps({"ok": False, "error": "event must be APPROVED, REQUEST_CHANGES, or COMMENT"})

    body = str(params.get("body") or "")
    if "\u2014" in body:
        return json.dumps({"ok": False, "error": "review body must not contain em dashes"})
    if event == "REQUEST_CHANGES" and not body.strip():
        return json.dumps({"ok": False, "error": "body is required when event is REQUEST_CHANGES"})

    return json.dumps(review_fn(repo, raw_pr, head_sha, event, body))
