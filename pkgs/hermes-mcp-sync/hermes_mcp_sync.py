#!/usr/bin/env python3
"""Idempotently merge managed stdio MCP servers across interactive AI harnesses."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

TOML_HEADER_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def default_config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "hermes-mcp" / "config.json"


def _atomic_write_text(path: Path, content: str, *, default_mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = default_mode
    if path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _format_entry(harness: str, spec: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "command": str(spec["command"]),
        "args": [str(a) for a in spec.get("args", [])],
    }
    env = spec.get("env")
    if isinstance(env, dict) and env:
        entry["env"] = {str(k): str(v) for k, v in env.items()}
    if harness == "claude":
        entry = {"type": "stdio", **entry}
    elif harness == "pi":
        exposure = spec.get("pi_exposure")
        if isinstance(exposure, str) and exposure:
            entry["exposure"] = exposure
        description = spec.get("description")
        if isinstance(description, str) and description:
            entry["description"] = description
    return entry


def sync_json_harness(
    harness: str,
    path: Path,
    servers: dict[str, dict[str, Any]],
    *,
    default_mode: int,
    dry_run: bool = False,
) -> str:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"hermes-mcp-sync: skipping {harness} ({path}): {exc}", file=sys.stderr)
            return "error"
        if not isinstance(data, dict):
            print(f"hermes-mcp-sync: skipping {harness} ({path}): top-level JSON is not an object", file=sys.stderr)
            return "error"
    else:
        data = {}

    existing_servers = data.get("mcpServers")
    if existing_servers is None:
        existing_servers = {}
        data["mcpServers"] = existing_servers
    elif not isinstance(existing_servers, dict):
        print(f"hermes-mcp-sync: skipping {harness} ({path}): mcpServers is not an object", file=sys.stderr)
        return "error"

    changed = False
    for name, spec in servers.items():
        desired = _format_entry(harness, spec)
        if existing_servers.get(name) != desired:
            existing_servers[name] = desired
            changed = True

    if not changed:
        return "unchanged"
    if dry_run:
        return "would-update"
    _atomic_write_text(path, json.dumps(data, indent=2) + "\n", default_mode=default_mode)
    return "updated"


def _toml_key(key: str) -> str:
    return key if TOML_BARE_KEY_RE.match(key) else json.dumps(key)


def _toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, str):
        return json.dumps(val)
    if isinstance(val, list):
        return "[" + ", ".join(_toml_value(v) for v in val) + "]"
    raise TypeError(f"Unsupported TOML value type: {type(val).__name__}")


def _parse_toml_header_parts(header: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    in_quote: str | None = None
    escaped = False
    for ch in header.strip():
        if escaped:
            cur.append(ch)
            escaped = False
        elif in_quote:
            if ch == "\\" and in_quote == '"':
                escaped = True
            elif ch == in_quote:
                in_quote = None
            else:
                cur.append(ch)
        elif ch in ('"', "'"):
            in_quote = ch
        elif ch == ".":
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur).strip())
    return [p for p in parts if p]


def _render_codex_table(name: str, entry: dict[str, Any]) -> str:
    key = _toml_key(name)
    lines = [
        f"[mcp_servers.{key}]",
        f"command = {_toml_value(entry['command'])}",
        f"args = {_toml_value(entry['args'])}",
    ]
    env = entry.get("env")
    if isinstance(env, dict) and env:
        lines.append("")
        lines.append(f"[mcp_servers.{key}.env]")
        for k, v in sorted(env.items()):
            lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
    return "\n".join(lines)


def sync_codex_toml(path: Path, servers: dict[str, dict[str, Any]], *, dry_run: bool = False) -> str:
    existing_text = ""
    existing_data: dict[str, Any] = {}
    if path.exists():
        try:
            existing_text = path.read_text(encoding="utf-8")
            existing_data = tomllib.loads(existing_text)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            print(f"hermes-mcp-sync: skipping codex ({path}): {exc}", file=sys.stderr)
            return "error"

    existing_mcp = existing_data.get("mcp_servers", {})
    desired_map = {name: _format_entry("codex", spec) for name, spec in servers.items()}
    if isinstance(existing_mcp, dict) and all(existing_mcp.get(k) == v for k, v in desired_map.items()):
        return "unchanged"
    if dry_run:
        return "would-update"

    managed = set(desired_map)
    kept_lines: list[str] = []
    skipping = False
    for line in existing_text.splitlines():
        m = TOML_HEADER_RE.match(line)
        if m:
            parts = _parse_toml_header_parts(m.group(1))
            skipping = len(parts) >= 2 and parts[0] == "mcp_servers" and parts[1] in managed
        if not skipping:
            kept_lines.append(line)

    while kept_lines and not kept_lines[-1].strip():
        kept_lines.pop()

    rendered_blocks = [_render_codex_table(name, desired_map[name]) for name in desired_map]
    prefix = ("\n".join(kept_lines) + "\n\n") if kept_lines else ""
    new_text = prefix + "\n\n".join(rendered_blocks) + "\n"

    # Verify full TOML validity and exact round-trip before replacing the file.
    reparsed = tomllib.loads(new_text)
    reparsed_mcp = reparsed.get("mcp_servers", {})
    for name, expected in desired_map.items():
        if reparsed_mcp.get(name) != expected:
            print(f"hermes-mcp-sync: refusing codex write; round-trip mismatch for {name}", file=sys.stderr)
            return "error"

    _atomic_write_text(path, new_text, default_mode=0o600)
    return "updated"


def sync_qmd_index(qmd_cfg: dict[str, Any], *, dry_run: bool = False, update: bool = False) -> str:
    wiki_dir = Path(str(qmd_cfg.get("wiki_dir", ""))).expanduser()
    qmd_bin = str(qmd_cfg.get("qmd_bin", "")).strip()
    index_name = str(qmd_cfg.get("index", "hermes-wiki")).strip()
    collections = qmd_cfg.get("collections") or []
    if not wiki_dir.is_dir():
        return "skipped-no-wiki"
    if not qmd_bin or not os.access(qmd_bin, os.X_OK):
        return "skipped-no-qmd"

    added = 0
    for col in collections:
        if not isinstance(col, dict):
            continue
        name = str(col.get("name") or "").strip()
        subdir = str(col.get("subdir") or "").strip()
        context = str(col.get("context") or "").strip()
        col_path = wiki_dir / subdir if subdir else wiki_dir
        if not name or not col_path.is_dir():
            continue
        probe = subprocess.run(
            [qmd_bin, "--index", index_name, "collection", "show", name],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if probe.returncode == 0:
            continue
        if dry_run:
            added += 1
            continue
        res = subprocess.run(
            [qmd_bin, "--index", index_name, "collection", "add", str(col_path), "--name", name],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if res.returncode != 0:
            print(
                f"hermes-mcp-sync: qmd collection add {name} failed: {res.stderr.strip()}",
                file=sys.stderr,
            )
            return "error"
        if context:
            subprocess.run(
                [qmd_bin, "--index", index_name, "context", "add", f"qmd://{name}", context],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        added += 1

    if update and not dry_run:
        res = subprocess.run(
            [qmd_bin, "--index", index_name, "update"],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if res.returncode != 0:
            print(f"hermes-mcp-sync: qmd update failed: {res.stderr.strip()}", file=sys.stderr)
            return "error"
        return "updated"

    if added:
        return "would-update" if dry_run else "updated"
    return "unchanged"


def sync_all(
    config: dict[str, Any],
    *,
    home_dir: Path | None = None,
    dry_run: bool = False,
    sync_qmd: bool = True,
    update_qmd: bool = False,
) -> dict[str, str]:
    home = (home_dir or Path.home()).expanduser()
    servers = config.get("servers") or {}
    targets = config.get("targets") or ["agy", "claude", "codex", "pi"]
    statuses: dict[str, str] = {}

    json_targets: dict[str, tuple[Path, int]] = {
        "agy": (home / ".gemini" / "config" / "mcp_config.json", 0o600),
        "claude": (home / ".claude.json", 0o600),
        "pi": (home / ".pi" / "agent" / "mcp.json", 0o644),
    }
    for target in targets:
        if target in json_targets:
            tpath, tmode = json_targets[target]
            statuses[target] = sync_json_harness(target, tpath, servers, default_mode=tmode, dry_run=dry_run)
        elif target == "codex":
            statuses["codex"] = sync_codex_toml(home / ".codex" / "config.toml", servers, dry_run=dry_run)

    qmd_cfg = config.get("qmd")
    if sync_qmd and isinstance(qmd_cfg, dict):
        statuses["qmd"] = sync_qmd_index(qmd_cfg, dry_run=dry_run, update=update_qmd)
    return statuses


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hermes-mcp-sync",
        description="Idempotently configure read-only Hermes MCP servers across interactive AI harnesses.",
    )
    parser.add_argument("--config", type=Path, default=default_config_path(), help="Path to JSON sync spec.")
    parser.add_argument("--home", type=Path, default=None, help="Override target HOME directory.")
    parser.add_argument("--dry-run", action="store_true", help="Report planned changes without modifying files.")
    parser.add_argument("--no-qmd", action="store_true", help="Skip local QMD named-index collection checks.")
    parser.add_argument("--update-qmd", action="store_true", help="Also run 'qmd update' on the wiki index.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print status summary as JSON.")
    args = parser.parse_args(argv)

    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"hermes-mcp-sync: cannot read config {args.config}: {exc}", file=sys.stderr)
        return 1

    statuses = sync_all(
        config,
        home_dir=args.home,
        dry_run=args.dry_run,
        sync_qmd=not args.no_qmd,
        update_qmd=args.update_qmd,
    )
    if args.as_json:
        print(json.dumps(statuses, indent=2))
    else:
        for key, state in statuses.items():
            if state not in ("unchanged", "skipped-no-wiki", "skipped-no-qmd"):
                print(f"  {key}: {state}")
    return 1 if "error" in statuses.values() else 0


if __name__ == "__main__":
    raise SystemExit(main())
