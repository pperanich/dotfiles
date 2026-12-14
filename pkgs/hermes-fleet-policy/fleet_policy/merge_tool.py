"""Critic-scoped Hermes tools for read-only Gitea PR inspection and guarded squash auto-merges."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from .merge_runner import DEFAULT_ALLOWED_BRANCHES, DEFAULT_MAX_DIFF_CHARS, DENIED_REPOS, inspect_pr, run_merge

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
            "repo": {"type": "string", "description": "Gitea repository in owner/name format (e.g. pperanich/ferro)."},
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
            "repo": {"type": "string", "description": "Gitea repository in owner/name format (e.g. pperanich/ferro)."},
            "pr_number": {"type": "integer", "minimum": 1, "description": "Pull request number on Gitea."},
            "head_sha": {"type": "string", "description": "Exact reviewed commit SHA of the PR head branch."},
            "title": {"type": "string", "description": "Optional Conventional Commit squash title."},
            "message": {"type": "string", "description": "Optional squash commit message body."},
        },
        "required": ["repo", "pr_number", "head_sha"],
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
    entries = ((data.get("plugins") or {}).get("entries") or {}) if isinstance(data.get("plugins"), dict) else {}
    fp_entry = entries.get("fleet-policy") if isinstance(entries, dict) else None
    settings = fp_entry.get("settings") if isinstance(fp_entry, dict) else None
    return settings if isinstance(settings, dict) else {}


def is_merge_allowed_for_active_profile(*, hermes_home: Path | None = None) -> bool:
    return _fleet_policy_settings(hermes_home=hermes_home).get("allow_integration_merge") is True


def handle_gitea_inspect_pr(
    params: dict[str, Any],
    *,
    hermes_home: Path | None = None,
    inspect_fn: Callable[..., dict[str, Any]] = inspect_pr,
) -> str:
    settings = _fleet_policy_settings(hermes_home=hermes_home)
    if settings.get("allow_integration_merge") is not True:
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
