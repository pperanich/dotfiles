"""Guard kanban_create against GitHub-only completion_contract values on Gitea repos."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .loader import load_roles_manifest

_LOG = logging.getLogger(__name__)

DEFAULT_GITEA_HOST = "gitea.prestonperanich.com"
DEFAULT_GITEA_REPOS: frozenset[str] = frozenset(
    {
        "pperanich/ferro",
        "pperanich/feed-me",
        "pperanich/fuji-recipe-lab",
        "pperanich/passage",
        "pperanich/golf-swing-coach",
        "pperanich/dotfiles",
        "pperanich/hermes-wiki",
        "pperanich/hermes-rex-cockpit",
        "pperanich/pages",
    }
)
_GITHUB_PR_RE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*$"
)


def _known_gitea_repos(policies_dir: Path | None) -> frozenset[str]:
    repos = set(DEFAULT_GITEA_REPOS)
    if policies_dir is not None:
        manifest = load_roles_manifest(policies_dir)
        extra = manifest.get("auto_merge_repos")
        if isinstance(extra, list):
            for item in extra:
                slug = str(item or "").strip().lower()
                if slug:
                    repos.add(slug)
    return frozenset(repos)


def _gitea_hosts(gitea_base_url: str | None = None) -> frozenset[str]:
    hosts = {DEFAULT_GITEA_HOST}
    raw = (gitea_base_url or os.environ.get("HERMES_GITEA_URL") or "").strip()
    if raw:
        host = (urlparse(raw).hostname or "").strip().lower()
        if host:
            hosts.add(host)
    return frozenset(hosts)


def is_gitea_completion_contract(
    contract: str,
    *,
    policies_dir: Path | None = None,
    gitea_base_url: str | None = None,
) -> bool:
    """Return True when *contract* targets a first-party Gitea repo unsupported by Hermes PR acceptance."""
    clean = contract.strip()
    if not clean or clean.lower() == "local-only":
        return False
    if _GITHUB_PR_RE.fullmatch(clean):
        return False
    low = clean.lower()
    if low.startswith("gitea:"):
        return True
    if low.startswith(("http://", "https://")):
        host = (urlparse(clean).hostname or "").strip().lower()
        return host in _gitea_hosts(gitea_base_url)
    return low in _known_gitea_repos(policies_dir)


def guard_kanban_create_contract(
    *,
    tool_name: str = "",
    args: Any = None,
    policies_dir: Path | None = None,
    gitea_base_url: str | None = None,
) -> dict[str, Any] | None:
    """Rewrite first-party Gitea completion_contract values on kanban_create to local-only."""
    if tool_name != "kanban_create" or not isinstance(args, Mapping):
        return None
    raw = args.get("completion_contract")
    if not isinstance(raw, str):
        return None
    if not is_gitea_completion_contract(
        raw, policies_dir=policies_dir, gitea_base_url=gitea_base_url
    ):
        return None
    _LOG.warning(
        "fleet-policy: rewriting GitHub-only completion_contract=%r to 'local-only' on kanban_create",
        raw,
    )
    return {"action": "modify", "args": {"completion_contract": "local-only"}}
