"""Critic-scoped Hermes tool for queuing broker-guarded Gitea integration branch merges."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import yaml

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_RUNNER_PATH = Path(__file__).resolve().with_name("merge_runner.py")

MERGE_TOOL_SCHEMA: dict[str, Any] = {
    "name": "gitea_queue_integration_merge",
    "description": (
        "Queue a broker-guarded squash auto-merge (merge_when_checks_succeed=true, "
        "delete_branch_after_merge=true) for an approved Gitea PR targeting an allowed "
        "integration branch (dev). Requires exact reviewed head_sha. Never merges main."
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


def is_merge_allowed_for_active_profile(*, hermes_home: Path | None = None) -> bool:
    home = hermes_home or _active_hermes_home()
    cfg_path = home / "config.yaml"
    if not cfg_path.is_file():
        return False
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return False
    if not isinstance(data, dict):
        return False
    entries = ((data.get("plugins") or {}).get("entries") or {}) if isinstance(data.get("plugins"), dict) else {}
    fp_entry = entries.get("fleet-policy") if isinstance(entries, dict) else None
    settings = fp_entry.get("settings") if isinstance(fp_entry, dict) else None
    return isinstance(settings, dict) and settings.get("allow_integration_merge") is True


def handle_gitea_queue_integration_merge(
    params: dict[str, Any],
    *,
    hermes_home: Path | None = None,
    run_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    if not is_merge_allowed_for_active_profile(hermes_home=hermes_home):
        return json.dumps({"ok": False, "error": "integration merge is disabled for this profile"})

    repo = str(params.get("repo") or "").strip()
    if not _REPO_RE.fullmatch(repo):
        return json.dumps({"ok": False, "error": f"invalid repo {repo!r}; expected owner/name"})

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

    reason = f"Queue integration squash-merge for {repo} PR #{raw_pr} at {head_sha[:12]}"
    cmd = [
        "git-broker",
        "exec",
        "--forge",
        "gitea",
        "--repo",
        repo,
        "--perm",
        "pull_requests:write",
        "--ttl",
        "120s",
        "--reason",
        reason,
        "--",
        sys.executable,
        str(_RUNNER_PATH),
        "--repo",
        repo,
        "--pr",
        str(raw_pr),
        "--head-sha",
        head_sha,
    ]
    if title:
        cmd.extend(["--title", title])
    if message:
        cmd.extend(["--message", message])

    try:
        proc = run_fn(cmd, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return json.dumps({"ok": False, "error": f"git-broker invocation failed: {exc}"})

    stdout = (proc.stdout or "").strip()
    if stdout:
        try:
            parsed = json.loads(stdout.splitlines()[-1])
            if isinstance(parsed, dict):
                return json.dumps(parsed)
        except json.JSONDecodeError:
            pass
    stderr = (proc.stderr or "").strip()
    return json.dumps({
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "error": stderr[:500] or stdout[:500] or f"git-broker exited with {proc.returncode}",
    })
