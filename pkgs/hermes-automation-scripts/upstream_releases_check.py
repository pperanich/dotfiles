#!/usr/bin/env python3
"""Deterministic GitHub release watcher for Hermes --monitor-script hash suppression."""

from __future__ import annotations

import json
import os
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

DEFAULT_REPOS = [
    "NousResearch/hermes-agent",
    "juanfont/headscale",
    "stalwartlabs/stalwart",
    "nix-darwin/nix-darwin",
    "go-gitea/gitea",
    "0xPlaygrounds/rig",
    "redbadger/crux",
    "boltffi/boltffi",
]

ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}


def parse_latest_release_atom(xml_bytes: bytes) -> tuple[str, str]:
    """Return (tag_or_id, title) for the newest entry in a GitHub releases.atom feed."""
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
        headers={"User-Agent": "hermes-upstream-releases-check/1.0", "Accept": "application/atom+xml"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read()


def collect_releases(
    repos: list[str],
    cache_path: Path,
    fetcher=fetch_atom,
) -> str:
    """Return strictly deterministic sorted lines; falls back to cached line on transient HTTP error."""
    cached: dict[str, str] = {}
    if cache_path.is_file():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cached = {str(k): str(v) for k, v in data.items()}
        except Exception:
            cached = {}

    next_cache: dict[str, str] = dict(cached)
    lines: list[str] = []
    for repo in sorted(set(repos)):
        try:
            xml_bytes = fetcher(repo)
            tag, title = parse_latest_release_atom(xml_bytes)
            line = f"{repo}: {tag}" if title == tag else f"{repo}: {tag} — {title}"
            next_cache[repo] = line
        except Exception:
            line = cached.get(repo, f"{repo}: unavailable")
        lines.append(line)

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(next_cache, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, cache_path)
    return "\n".join(lines)


def main() -> int:
    env_repos = os.environ.get("HERMES_UPSTREAM_REPOS", "").strip()
    repos = [r.strip() for r in env_repos.split(",") if r.strip()] if env_repos else DEFAULT_REPOS
    hermes_home = Path(os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")))
    cache_path = hermes_home / "state" / "upstream-releases-cache.json"
    print(collect_releases(repos, cache_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
