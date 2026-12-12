"""Unit tests for shared hermes_automation helper modules."""

from __future__ import annotations

import json
import os
import sqlite3
import ssl
import stat
import subprocess
from pathlib import Path

import pytest

from hermes_automation import config, disk, gitea, hermes_store, rex, state, timeutil


def test_hermes_paths_resolves_profile_and_root() -> None:
    profile_paths = config.HermesPaths.from_env(
        {
            "HOME": "/Users/hermes",
            "HERMES_HOME": "/Users/hermes/.hermes/profiles/ops",
            "HERMES_WIKI_DIR": "/srv/wiki",
        }
    )
    assert profile_paths.state_root == Path("/Users/hermes/.hermes")
    assert profile_paths.state_file("x.json") == Path("/Users/hermes/.hermes/profiles/ops/state/x.json")
    assert profile_paths.wiki_dir == Path("/srv/wiki")
    assert profile_paths.worktrees_dir == Path("/Users/hermes/repos/.worktrees")

    override_paths = config.HermesPaths.from_env(
        {
            "HOME": "/Users/hermes",
            "HERMES_HOME": "/Users/hermes/.hermes",
            "HERMES_STATE_ROOT": "/custom/root",
        }
    )
    assert override_paths.state_root == Path("/custom/root")


def test_env_parsers() -> None:
    env = {"CSV": " a/b , , c/d ", "FLT": "12.5", "INT": "7", "FLAG": "true"}
    assert config.env_csv("CSV", env=env) == ["a/b", "c/d"]
    assert config.env_csv("MISSING", ("x/y",), env=env) == ["x/y"]
    assert config.env_float("FLT", 1.0, env=env) == 12.5
    assert config.env_float("MISSING", 1.0, env=env) == 1.0
    assert config.env_int("INT", 3, env=env) == 7
    assert config.env_flag("FLAG", env=env) is True
    assert config.env_flag("MISSING", env=env) is False


def test_atomic_json_state_roundtrip_and_corruption(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "state.json"
    assert state.load_json_state(path) == (None, False)

    state.save_json_state(path, {"b": 2, "a": 1})
    loaded, ok = state.load_json_state(path)
    assert ok is True
    assert loaded == {"a": 1, "b": 2}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["state.json"]

    path.write_text("not-json{", encoding="utf-8")
    assert state.load_json_state(path) == (None, False)

    path.write_text("[1, 2, 3]", encoding="utf-8")
    assert state.load_json_state(path) == (None, False)


def test_parse_timestamp_variants() -> None:
    assert timeutil.parse_timestamp(None) is None
    assert timeutil.parse_timestamp(True) is None
    assert timeutil.parse_timestamp("") is None
    assert timeutil.parse_timestamp("garbage") is None
    assert timeutil.parse_timestamp(1700000000) == 1700000000.0
    assert timeutil.parse_timestamp("1700000000.5") == 1700000000.5
    assert timeutil.parse_timestamp("2026-01-01T00:00:00Z") == 1767225600.0
    assert timeutil.parse_timestamp("2026-01-01T00:00:00") == 1767225600.0


def test_disk_helpers(tmp_path: Path) -> None:
    assert disk.format_bytes_human(500) == "500 B"
    assert disk.format_bytes_human(2048) == "2.0 KiB"
    assert disk.format_bytes_human(5 * disk.MIB) == "5.0 MiB"
    assert disk.format_bytes_human(3 * disk.GIB) == "3.0 GiB"

    wt = tmp_path / "wt"
    (wt / "target" / "debug").mkdir(parents=True)
    src = wt / "src.rs"
    src.write_text("fn main() {}", encoding="utf-8")
    old = 1_700_000_000.0
    new = 1_800_000_000.0
    os.utime(src, (old, old))
    os.utime(wt, (old, old))
    os.utime(wt / "target", (new, new))

    assert disk.is_cargo_target_dir(wt / "target") is True
    assert disk.is_cargo_target_dir(tmp_path / "missing") is False
    # target/ mtime is ignored when computing worktree activity.
    assert disk.worktree_latest_mtime(wt) == pytest.approx(old, abs=1.0)


def test_build_mtls_context_clears_strict_flag() -> None:
    ctx = gitea.build_mtls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    strict = getattr(ssl, "VERIFY_X509_STRICT", 0)
    if strict:
        assert ctx.verify_flags & strict == 0


def test_run_broker_subcommand_handles_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert gitea.run_broker_subcommand(lambda: {"ok": True}) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True}

    def boom() -> dict[str, str]:
        raise KeyError("GIT_BROKER_TOKEN")

    assert gitea.run_broker_subcommand(boom) == 1
    assert "GIT_BROKER_TOKEN" in capsys.readouterr().err


def test_hermes_store_kanban_and_wiki_discovery(tmp_path: Path) -> None:
    for db_path, card_id, status in [
        (tmp_path / "kanban.db", "root-1", "blocked"),
        (tmp_path / "kanban" / "boards" / "feed-me" / "kanban.db", "fm-2", "review"),
    ]:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                "CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, updated_at REAL)"
            )
            conn.execute(
                "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
                (card_id, f"Task {card_id}", status, "ops", 1_700_000_000.0),
            )
            conn.execute(
                "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
                ("done-1", "Done", "done", "ops", 1_700_000_000.0),
            )
            conn.commit()
        finally:
            conn.close()

    cards = hermes_store.query_waiting_kanban_cards(tmp_path)
    assert [(c.board, c.card_id, c.status) for c in cards] == [
        ("default", "root-1", "blocked"),
        ("feed-me", "fm-2", "review"),
    ]

    review_dir = tmp_path / "wiki" / "review"
    review_dir.mkdir(parents=True)
    (review_dir / "README.md").write_text("# Readme", encoding="utf-8")
    (review_dir / "b.md").write_text("# B", encoding="utf-8")
    (review_dir / "a.md").write_text("# A", encoding="utf-8")
    assert hermes_store.list_pending_wiki_reviews(tmp_path / "wiki") == ["a.md", "b.md"]


def test_rex_discover_and_ephemeral_cleanup_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    hosts = rex.discover_remote_hosts(
        {
            "REX_COCKPIT_HOSTS": json.dumps(
                [
                    {"id": "pp-wsl1", "server": "http://pp-wsl1.pp-ts:7297", "enabled": True},
                    {"id": "disabled", "server": "http://bad:7297", "enabled": False},
                    {"id": "local", "server": ""},
                ]
            )
        }
    )
    assert len(hosts) == 1
    assert hosts[0].host_id == "pp-wsl1"

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "new" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout='{"session_id": "s-123"}', stderr="")
        if "run" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="remote failed")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(rex.subprocess, "run", fake_run)
    with pytest.raises(rex.RexError, match="rex run failed"):
        rex.run_ephemeral_command("http://pp-wsl1:7297", "probe", ["true"])

    assert any("kill" in cmd and "s-123" in cmd for cmd in calls)
