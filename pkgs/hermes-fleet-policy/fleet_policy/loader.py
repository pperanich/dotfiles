"""Live loader for shared markdown policy sections from hermes-wiki/policies/."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

_LOG = logging.getLogger(__name__)
MAX_SECTION_CHARS = 4000
_DEFAULT_PROFILE_REPOS: dict[str, str] = {
    "ferro": "pperanich/ferro",
    "feedme": "pperanich/feed-me",
    "brightframe": "pperanich/fuji-recipe-lab",
    "passage": "pperanich/passage",
    "golfcoach": "pperanich/golf-swing-coach",
}


class PolicyBudgetError(ValueError):
    """Raised when a policy file is missing, unsafe, empty, or exceeds MAX_SECTION_CHARS."""


def resolve_policies_dir(configured: str | None = None) -> Path:
    raw = (configured or "").strip()
    if raw:
        return Path(raw).expanduser()
    wiki_dir = os.environ.get("HERMES_WIKI_DIR", "").strip()
    if wiki_dir:
        return Path(wiki_dir).expanduser() / "policies"
    return Path.home() / "wiki" / "policies"


def resolve_main_health_path(configured: Path | None = None) -> Path:
    if configured is not None:
        return configured
    state_root_env = os.environ.get("HERMES_STATE_ROOT", "").strip()
    if state_root_env:
        return Path(state_root_env).expanduser() / "state" / "gitea-main-health.json"
    hermes_home = os.environ.get("HERMES_HOME", "").strip()
    home_path = Path(hermes_home).expanduser() if hermes_home else Path.home() / ".hermes"
    root = home_path.parent.parent if home_path.parent.name == "profiles" else home_path
    return root / "state" / "gitea-main-health.json"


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


def _read_bounded_markdown(
    path: Path,
    max_chars: int = MAX_SECTION_CHARS,
    *,
    strict: bool = False,
) -> str | None:
    if not path.is_file():
        if strict:
            raise PolicyBudgetError(f"missing policy file: {path}")
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        if strict:
            raise PolicyBudgetError(f"failed reading {path}: {exc}") from exc
        _LOG.warning("fleet-policy: failed reading %s: %s", path, exc)
        return None
    if not text:
        if strict:
            raise PolicyBudgetError(f"empty policy file: {path.name}")
        return None
    if len(text) > max_chars:
        if strict:
            raise PolicyBudgetError(
                f"policy file {path.name} is {len(text)} chars, exceeding limit {max_chars}"
            )
        _LOG.error(
            "fleet-policy: %s exceeded %d chars (%d); truncating with visible warning",
            path.name,
            max_chars,
            len(text),
        )
        marker = f"\n\n[POLICY TRUNCATED: {path.name} is {len(text)}/{max_chars} chars; trim immediately]"
        if len(marker) >= max_chars:
            return marker[:max_chars].strip()
        keep = max_chars - len(marker)
        return text[:keep].rstrip() + marker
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


def validate_policies_dir(
    policies_dir: Path,
    *,
    max_chars: int = MAX_SECTION_CHARS,
) -> list[dict[str, Any]]:
    """Validate roles.yaml and verify every referenced policy file fits within max_chars."""
    roles_path = policies_dir / "roles.yaml"
    if not roles_path.is_file():
        raise PolicyBudgetError(f"missing manifest: {roles_path}")
    manifest = load_roles_manifest(policies_dir)
    if not manifest:
        raise PolicyBudgetError(f"empty or invalid manifest: {roles_path}")

    names: list[str] = []
    common_name = str(manifest.get("common_file") or "all-bots.md").strip()
    if common_name:
        names.append(common_name)
    roles = manifest.get("roles")
    if isinstance(roles, dict):
        for role_cfg in roles.values():
            if isinstance(role_cfg, dict):
                fname = str(role_cfg.get("file") or "").strip()
                if fname and fname not in names:
                    names.append(fname)

    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for rel_name in names:
        target = _safe_policy_file(policies_dir, rel_name)
        if target is None:
            errors.append(f"unsafe policy path: {rel_name!r}")
            continue
        try:
            text = _read_bounded_markdown(target, max_chars=max_chars, strict=True)
            assert text is not None
            results.append({"file": rel_name, "chars": len(text), "max_chars": max_chars})
        except PolicyBudgetError as exc:
            errors.append(str(exc))

    if errors:
        raise PolicyBudgetError("; ".join(errors))
    return results


def _profile_name(session_info: Mapping[str, Any]) -> str:
    raw = str(session_info.get("profile_name") or "").strip()
    return raw or "default"


def render_red_main_banner(
    profile: str,
    *,
    health_path: Path | None = None,
) -> str | None:
    """Return a concise red-main circuit breaker notice if this profile's repo has red main CI."""
    path = resolve_main_health_path(health_path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    repos = data.get("repos")
    if not isinstance(repos, dict):
        return None
    profile_repos = data.get("profile_repos")
    repo_map = (
        {str(k): str(v) for k, v in profile_repos.items()}
        if isinstance(profile_repos, dict)
        else _DEFAULT_PROFILE_REPOS
    )
    repo = repo_map.get(profile)
    if not repo:
        return None
    entry = repos.get(repo)
    if not isinstance(entry, dict) or str(entry.get("state") or "").lower() != "red":
        return None
    sha = str(entry.get("sha") or "")[:7] or "unknown"
    url = str(entry.get("run_url") or "").strip()
    ref = f" ({url})" if url else ""
    return (
        f"[RED MAIN CIRCUIT BREAKER] `{repo}` `main` CI is RED at `{sha}`{ref}. "
        "Dispatch only standalone `ci:` / `fix(ci):` PRs until `main` turns green; "
        "do not stack new feature PRs or bundle CI fixes into feature branches."
    )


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


def render_role_section(
    session_info: Mapping[str, Any],
    *,
    policies_dir: Path | None = None,
    health_path: Path | None = None,
) -> str | None:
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
    body = _read_bounded_markdown(target)
    if body is None:
        return None
    banner = render_red_main_banner(profile, health_path=health_path)
    if not banner:
        return body
    combined = f"{banner}\n\n{body}"
    if len(combined) <= MAX_SECTION_CHARS:
        return combined
    keep = MAX_SECTION_CHARS - len(banner) - 2
    return f"{banner}\n\n{body[: max(0, keep)].rstrip()}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fleet-policy-loader",
        description="Validate shared policy markdown files against MAX_SECTION_CHARS.",
    )
    parser.add_argument(
        "--check",
        nargs="?",
        const="",
        default=None,
        help="Validate policies directory (defaults to HERMES_WIKI_DIR/policies).",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=MAX_SECTION_CHARS,
        help=f"Maximum allowed characters per section (default {MAX_SECTION_CHARS}).",
    )
    args = parser.parse_args(argv)
    pdir = resolve_policies_dir(args.check or None)
    try:
        checked = validate_policies_dir(pdir, max_chars=args.max_chars)
    except PolicyBudgetError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    for item in checked:
        print(f"OK: {item['file']} ({item['chars']}/{item['max_chars']} chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
