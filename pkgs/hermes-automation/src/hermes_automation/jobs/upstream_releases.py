"""Deterministic GitHub release watcher for Hermes --monitor-script hash suppression."""

from __future__ import annotations

import argparse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from pathlib import Path

from hermes_automation.config import HermesPaths, env_csv
from hermes_automation.state import load_json_state, save_json_state

DEFAULT_REPOS = (
    "NousResearch/hermes-agent",
    "juanfont/headscale",
    "stalwartlabs/stalwart",
    "nix-darwin/nix-darwin",
    "go-gitea/gitea",
    "0xPlaygrounds/rig",
    "redbadger/crux",
    "boltffi/boltffi",
)

ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}


def parse_latest_release_atom(xml_bytes: bytes) -> tuple[str, str]:
    """Return ``(tag_or_id, title)`` for the newest entry in a GitHub releases.atom feed."""
    root = ET.fromstring(xml_bytes)
    entry = root.find("a:entry", ATOM_NS)
    if entry is None:
        return ("none", "no releases")
    title = (entry.findtext("a:title", default="", namespaces=ATOM_NS) or "").strip()
    link_el = entry.find("a:link", ATOM_NS)
    href = link_el.attrib.get("href", "") if link_el is not None else ""
    tag = href.rstrip("/").rsplit("/", 1)[-1] if "/releases/tag/" in href else ""
    if not tag:
        raw_id = (entry.findtext("a:id", default="", namespaces=ATOM_NS) or "").strip()
        tag = raw_id.rsplit("/", 1)[-1] if "/" in raw_id else title or "unknown"
    return tag, title or tag


def fetch_atom(repo: str) -> bytes:
    url = f"https://github.com/{repo}/releases.atom"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "hermes-upstream-releases-check/1.0",
            "Accept": "application/atom+xml",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read()


def collect_releases(
    repos: Sequence[str],
    cache_path: Path,
    fetcher: Callable[[str], bytes] = fetch_atom,
) -> str:
    """Return strictly deterministic sorted lines, falling back to cache on transient HTTP errors."""
    raw_cache, _ = load_json_state(cache_path)
    cached: dict[str, str] = {str(k): str(v) for k, v in raw_cache.items()} if raw_cache is not None else {}

    next_cache = dict(cached)
    lines: list[str] = []
    for repo in sorted(set(repos)):
        try:
            tag, title = parse_latest_release_atom(fetcher(repo))
            line = f"{repo}: {tag}" if title == tag else f"{repo}: {tag} — {title}"
            next_cache[repo] = line
        except Exception:
            line = cached.get(repo, f"{repo}: unavailable")
        lines.append(line)

    save_json_state(cache_path, next_cache)
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="upstream-releases-check",
        description="Emit deterministic upstream GitHub release lines for Hermes monitor-script diffing.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    repos = env_csv("HERMES_UPSTREAM_REPOS", DEFAULT_REPOS)
    print(collect_releases(repos, paths.state_file("upstream-releases-cache.json")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
