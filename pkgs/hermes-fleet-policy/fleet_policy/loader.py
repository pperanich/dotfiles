"""Live loader for shared markdown policy sections from hermes-wiki/policies/."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

_LOG = logging.getLogger(__name__)
MAX_SECTION_CHARS = 4000


def resolve_policies_dir(configured: str | None = None) -> Path:
    raw = (configured or "").strip()
    if raw:
        return Path(raw).expanduser()
    wiki_dir = os.environ.get("HERMES_WIKI_DIR", "").strip()
    if wiki_dir:
        return Path(wiki_dir).expanduser() / "policies"
    return Path.home() / "wiki" / "policies"


def _safe_policy_file(policies_dir: Path, rel_name: str) -> Path | None:
    clean = rel_name.strip()
    if not clean or clean.startswith("/") or ".." in Path(clean).parts:
        _LOG.warning("fleet-policy: rejected unsafe policy filename %r", rel_name)
        return None
    root = policies_dir.resolve()
    candidate = (root / clean).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        _LOG.warning("fleet-policy: policy path %r escapes %s", rel_name, root)
        return None
    return candidate


def _read_bounded_markdown(path: Path, max_chars: int = MAX_SECTION_CHARS) -> str | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        _LOG.warning("fleet-policy: failed reading %s: %s", path, exc)
        return None
    if not text:
        return None
    if len(text) > max_chars:
        _LOG.warning("fleet-policy: %s exceeded %d chars (%d); truncating", path.name, max_chars, len(text))
        return text[:max_chars].rstrip()
    return text


def load_roles_manifest(policies_dir: Path) -> dict[str, Any]:
    roles_path = policies_dir / "roles.yaml"
    if not roles_path.is_file():
        return {}
    try:
        data = yaml.safe_load(roles_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        _LOG.warning("fleet-policy: failed parsing %s: %s", roles_path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _profile_name(session_info: Mapping[str, Any]) -> str:
    raw = str(session_info.get("profile_name") or "").strip()
    return raw or "default"


def render_common_section(session_info: Mapping[str, Any], *, policies_dir: Path | None = None) -> str | None:
    pdir = policies_dir or resolve_policies_dir()
    manifest = load_roles_manifest(pdir)
    profile = _profile_name(session_info)
    excluded = manifest.get("exclude_common")
    if isinstance(excluded, list) and profile in {str(x).strip() for x in excluded}:
        return None
    common_name = str(manifest.get("common_file") or "all-bots.md")
    target = _safe_policy_file(pdir, common_name)
    if target is None:
        return None
    return _read_bounded_markdown(target)


def render_role_section(session_info: Mapping[str, Any], *, policies_dir: Path | None = None) -> str | None:
    pdir = policies_dir or resolve_policies_dir()
    manifest = load_roles_manifest(pdir)
    roles = manifest.get("roles")
    if not isinstance(roles, dict):
        return None
    profile = _profile_name(session_info)
    selected_file: str | None = None
    for role_cfg in roles.values():
        if not isinstance(role_cfg, dict):
            continue
        members = role_cfg.get("profiles")
        if isinstance(members, list) and profile in {str(x).strip() for x in members}:
            fname = str(role_cfg.get("file") or "").strip()
            if fname:
                selected_file = fname
                break
    if not selected_file:
        return None
    target = _safe_policy_file(pdir, selected_file)
    if target is None:
        return None
    return _read_bounded_markdown(target)
