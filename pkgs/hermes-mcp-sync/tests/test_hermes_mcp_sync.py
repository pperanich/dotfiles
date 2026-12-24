"""Unit tests for hermes-mcp-sync."""

from __future__ import annotations

import json
import stat
import sys
import tomllib
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PKG_DIR))

import hermes_mcp_sync as sync  # noqa: E402


SAMPLE_CONFIG = {
    "targets": ["agy", "claude", "codex", "pi"],
    "servers": {
        "hermes-wiki": {
            "command": "/etc/profiles/per-user/tester/bin/qmd",
            "args": ["--index", "hermes-wiki", "mcp"],
            "pi_exposure": "deferred",
            "description": "Local read-only search over the Hermes wiki.",
        },
        "hermes-kanban": {
            "command": "/usr/bin/ssh",
            "args": [
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=5",
                "coordinator.example.test",
                "hermes-ctl",
                "hermes-kanban-mcp",
            ],
            "pi_exposure": "deferred",
            "description": "Read-only Hermes Kanban board queries over SSH.",
        },
    },
}


def test_preserves_existing_entries_and_is_idempotent(tmp_path: Path) -> None:
    gemini_cfg = tmp_path / ".gemini" / "config" / "mcp_config.json"
    gemini_cfg.parent.mkdir(parents=True)
    gemini_cfg.write_text(
        json.dumps({"mcpServers": {"chrome-devtools": {"command": "npx", "args": ["-y", "chrome-devtools-mcp"]}}}),
        encoding="utf-8",
    )
    gemini_cfg.chmod(0o600)

    claude_cfg = tmp_path / ".claude.json"
    claude_cfg.write_text(
        json.dumps(
            {
                "numStartups": 42,
                "mcpServers": {"superlogical": {"type": "http", "url": "https://example.test/mcp"}},
            }
        ),
        encoding="utf-8",
    )
    claude_cfg.chmod(0o600)

    pi_cfg = tmp_path / ".pi" / "agent" / "mcp.json"
    pi_cfg.parent.mkdir(parents=True)
    pi_cfg.write_text(
        json.dumps({"mcpServers": {"superlogical": {"url": "https://example.test/mcp"}}}),
        encoding="utf-8",
    )

    codex_cfg = tmp_path / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text(
        '# Keep my comment\nmodel = "gpt-test"\n\n'
        '[mcp_servers.superlogical]\nurl = "https://example.test/mcp"\n\n'
        '[mcp_servers.hermes-wiki]\ncommand = "/old/qmd"\nargs = ["mcp"]\n\n'
        '[projects."/tmp/work"]\ntrust_level = "trusted"\n',
        encoding="utf-8",
    )
    codex_cfg.chmod(0o600)

    first = sync.sync_all(SAMPLE_CONFIG, home_dir=tmp_path, sync_qmd=False)
    assert first == {"agy": "updated", "claude": "updated", "codex": "updated", "pi": "updated"}

    # Existing entries and file modes remain intact.
    g_data = json.loads(gemini_cfg.read_text(encoding="utf-8"))
    assert "chrome-devtools" in g_data["mcpServers"]
    assert g_data["mcpServers"]["hermes-wiki"] == {
        "command": "/etc/profiles/per-user/tester/bin/qmd",
        "args": ["--index", "hermes-wiki", "mcp"],
    }
    assert stat.S_IMODE(gemini_cfg.stat().st_mode) == 0o600

    c_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
    assert c_data["numStartups"] == 42
    assert "superlogical" in c_data["mcpServers"]
    assert c_data["mcpServers"]["hermes-kanban"]["type"] == "stdio"
    assert stat.S_IMODE(claude_cfg.stat().st_mode) == 0o600

    p_data = json.loads(pi_cfg.read_text(encoding="utf-8"))
    assert "superlogical" in p_data["mcpServers"]
    assert p_data["mcpServers"]["hermes-wiki"]["exposure"] == "deferred"
    assert p_data["mcpServers"]["hermes-kanban"]["exposure"] == "deferred"

    codex_text = codex_cfg.read_text(encoding="utf-8")
    assert "# Keep my comment" in codex_text
    codex_parsed = tomllib.loads(codex_text)
    assert codex_parsed["mcp_servers"]["superlogical"]["url"] == "https://example.test/mcp"
    assert codex_parsed["projects"]["/tmp/work"]["trust_level"] == "trusted"
    assert codex_parsed["mcp_servers"]["hermes-wiki"]["args"] == ["--index", "hermes-wiki", "mcp"]
    assert codex_parsed["mcp_servers"]["hermes-kanban"]["command"] == "/usr/bin/ssh"
    assert stat.S_IMODE(codex_cfg.stat().st_mode) == 0o600

    # Second run is a clean no-op.
    second = sync.sync_all(SAMPLE_CONFIG, home_dir=tmp_path, sync_qmd=False)
    assert second == {"agy": "unchanged", "claude": "unchanged", "codex": "unchanged", "pi": "unchanged"}


def test_dry_run_makes_no_changes(tmp_path: Path) -> None:
    res = sync.sync_all(SAMPLE_CONFIG, home_dir=tmp_path, dry_run=True, sync_qmd=False)
    assert res == {
        "agy": "would-update",
        "claude": "would-update",
        "codex": "would-update",
        "pi": "would-update",
    }
    assert not (tmp_path / ".claude.json").exists()
    assert not (tmp_path / ".codex" / "config.toml").exists()


def test_malformed_file_warns_without_clobbering_other_harnesses(tmp_path: Path) -> None:
    claude_cfg = tmp_path / ".claude.json"
    claude_cfg.write_text("{not-valid-json", encoding="utf-8")
    res = sync.sync_all(SAMPLE_CONFIG, home_dir=tmp_path, sync_qmd=False)
    assert res["claude"] == "error"
    assert claude_cfg.read_text(encoding="utf-8") == "{not-valid-json"
    assert res["agy"] == "updated"
    assert res["codex"] == "updated"
    assert res["pi"] == "updated"
