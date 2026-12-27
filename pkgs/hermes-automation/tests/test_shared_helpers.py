"""Unit tests for shared hermes_automation helper modules."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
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
    assert disk.is_target_dir_name("target") is True
    assert disk.is_target_dir_name("cargo-target") is True
    assert disk.is_target_dir_name("target-diag") is True
    assert disk.is_target_dir_name("feed-me-crux-http-0-20-1-target") is True
    assert disk.is_target_dir_name("src") is False
    assert disk.target_dir_owner_stem("feed-me-crux-http-0-20-1-probe-target") == "feed-me-crux-http-0-20-1"
    assert disk.target_dir_owner_stem("feed-me-watchdog-target") == "feed-me-watchdog"
    assert disk.target_dir_owner_stem("t_22a0af5f-dd") == "t_22a0af5f"
    assert disk.target_dir_owner_stem("ferro-derived-data") == "ferro"
    assert disk.target_dir_owner_stem("target") == ""
    assert disk.extract_task_id("t_22a0af5f-target") == "t_22a0af5f"
    assert disk.extract_task_id("ferro-derived-data-t_0332983e-macos") == "t_0332983e"
    assert disk.extract_task_id("ferro-derived-data") is None
    dd = tmp_path / "custom-dd"
    (dd / "Build" / "Products").mkdir(parents=True)
    assert disk.is_xcode_derived_data_dir(dd) is True
    assert disk.is_xcode_derived_data_dir(wt) is False
    # target/ mtime is ignored when computing worktree activity.
    assert disk.worktree_latest_mtime(wt) == pytest.approx(old, abs=1.0)


def test_find_regenerable_build_dirs_kanban_and_sibling_targets(tmp_path: Path) -> None:
    # 1) Standalone sibling *-target dir.
    sib = tmp_path / "feed-me-watchdog-target"
    (sib / "debug").mkdir(parents=True)
    assert disk.find_regenerable_build_dirs(sib) == [sib]

    # 2) Nested scratch/cargo-target inside Kanban workspace.
    ws_scratch = tmp_path / "t_scratch"
    (ws_scratch / "scratch" / "cargo-target" / "debug").mkdir(parents=True)
    (ws_scratch / "scratch" / "cargo-target" / "CACHEDIR.TAG").write_text("Signature", encoding="utf-8")
    assert disk.find_regenerable_build_dirs(ws_scratch) == [ws_scratch / "scratch" / "cargo-target"]

    # 3) checkout/target + gitignored checkout/apple/generated (whole dir removed).
    ws_clean = tmp_path / "t_apple_ignored"
    co = ws_clean / "checkout"
    co.mkdir(parents=True)
    subprocess.run(["git", "-C", str(co), "init", "-b", "main"], check=True, capture_output=True)
    (co / ".gitignore").write_text("apple/generated/\n", encoding="utf-8")
    (co / "Cargo.toml").write_text('[package]\nname = "x"\n', encoding="utf-8")
    (co / "target" / "debug").mkdir(parents=True)
    (co / "apple" / "generated" / "Core.xcframework").mkdir(parents=True)
    (co / "apple" / "generated" / "cache.bin").write_bytes(b"gen")
    (co / "apple" / "Sources").mkdir(parents=True)
    (co / "apple" / "Sources" / "App.swift").write_text("struct App {}", encoding="utf-8")
    found_clean = {p.relative_to(ws_clean).as_posix() for p in disk.find_regenerable_build_dirs(ws_clean)}
    assert found_clean == {"checkout/target", "checkout/apple/generated"}

    # 4) Tracked file inside apple/generated -> only *.xcframework removed, source preserved.
    ws_tracked = tmp_path / "t_apple_tracked"
    co2 = ws_tracked / "checkout"
    co2.mkdir(parents=True)
    subprocess.run(["git", "-C", str(co2), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(co2), "config", "user.email", "t@example.com"], check=True, capture_output=True
    )
    subprocess.run(["git", "-C", str(co2), "config", "user.name", "T"], check=True, capture_output=True)
    (co2 / "Cargo.toml").write_text('[package]\nname = "y"\n', encoding="utf-8")
    (co2 / "apple" / "generated" / "Core.xcframework").mkdir(parents=True)
    (co2 / "apple" / "generated" / "keep.swift").write_text("// tracked", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(co2), "add", "apple/generated/keep.swift"], check=True, capture_output=True
    )
    found_tracked = {
        p.relative_to(ws_tracked).as_posix() for p in disk.find_regenerable_build_dirs(ws_tracked)
    }
    assert found_tracked == {"checkout/apple/generated/Core.xcframework"}


def test_gitea_token_loader_and_client(tmp_path: Path) -> None:
    tok_file = tmp_path / "gitea-token"
    tok_file.write_text("pat_from_file\n", encoding="utf-8")
    assert gitea.load_gitea_token({"HERMES_GITEA_TOKEN_FILE": str(tok_file)}) == "pat_from_file"
    assert gitea.load_gitea_token({"HERMES_GITEA_TOKEN": "pat_inline"}) == "pat_inline"
    with pytest.raises(gitea.GiteaError, match="not set"):
        gitea.load_gitea_token({})
    with pytest.raises(gitea.GiteaError, match="HERMES_GITEA_URL"):
        gitea.GiteaClient.from_env({"HERMES_GITEA_TOKEN": "pat_inline"})

    seen: list[tuple[str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: object) -> None:
            pass

        def do_GET(self) -> None:
            seen.append(("GET", self.path, self.headers.get("Authorization") or ""))
            if self.path == "/fail":
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b"forbidden")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True}).encode("utf-8"))

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8")
            seen.append(("POST", self.path, body))
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"created": True}).encode("utf-8"))

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = srv.server_address
        client = gitea.GiteaClient.from_env(
            {
                "HERMES_GITEA_URL": f"http://{host}:{port}/",
                "HERMES_GITEA_TOKEN_FILE": str(tok_file),
            }
        )
        assert client.get_json("/api/v1/version") == {"ok": True}
        assert client.post_json("/api/v1/repos/a/b/pulls/1/reviews", {"event": "COMMENT"}) == {
            "created": True
        }
        with pytest.raises(gitea.GiteaError, match="HTTP 403"):
            client.get_json("/fail")
    finally:
        srv.shutdown()
        srv.server_close()

    assert seen[0] == ("GET", "/api/v1/version", "token pat_from_file")
    assert seen[1][0] == "POST"
    assert json.loads(seen[1][2]) == {"event": "COMMENT"}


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
    assert hermes_store.query_all_kanban_task_statuses(tmp_path) == {
        ("default", "root-1"): "blocked",
        ("default", "done-1"): "done",
        ("feed-me", "fm-2"): "review",
        ("feed-me", "done-1"): "done",
    }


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


def test_hermes_store_state_entry_ts_uses_current_interval_only(tmp_path: Path) -> None:
    db_path = tmp_path / "kanban.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, created_at REAL, completed_at REAL, result TEXT)"
        )
        conn.execute(
            "CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, run_id TEXT, kind TEXT, payload TEXT, created_at REAL)"
        )
        # Old task created at 1000, blocked at 1100, scheduled at 2000, unblocked at 2500, reblocked at 3000, commented at 3500.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, NULL, '')",
            ("t_reblock", "Reblocked", "blocked", "ops", 1000.0),
        )
        events = [
            ("t_reblock", None, "blocked", json.dumps({"reason": "first"}), 1100.0),
            ("t_reblock", None, "scheduled", json.dumps({"reason": "wait"}), 2000.0),
            ("t_reblock", None, "unblocked", json.dumps({"status": "ready"}), 2500.0),
            ("t_reblock", None, "blocked", json.dumps({"reason": "second"}), 3000.0),
            ("t_reblock", None, "commented", json.dumps({"body": "note"}), 3500.0),
            ("t_reblock", None, "heartbeat", None, 3600.0),
        ]
        conn.executemany(
            "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)",
            events,
        )
        # Initially blocked card.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, NULL, '')",
            ("t_init", "Initial block", "blocked", "ops", 1200.0),
        )
        conn.execute(
            "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, ?, ?, ?)",
            ("t_init", "blocked", json.dumps({"reason": "initial_status", "status": "blocked"}), 1200.0),
        )
        # Review card.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, NULL, '')",
            ("t_rev", "In review", "review", "critic", 1500.0),
        )
        conn.execute(
            "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, ?, ?, ?)",
            ("t_rev", "review_requested", json.dumps({}), 4000.0),
        )
        # Legacy card with no events and no updated_at column -> state_entered_ts must be None.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, NULL, '')",
            ("t_noprov", "No provenance", "blocked", "ops", 500.0),
        )
        # Completed card for recently completed query.
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("t_done", "Shipped fix", "done", "ops", 1000.0, 5000.0, "Merged and verified cleanly."),
        )
        conn.commit()
    finally:
        conn.close()

    by_id = {c.card_id: c for c in hermes_store.query_waiting_kanban_cards(tmp_path)}
    assert by_id["t_reblock"].state_entered_ts == 3000.0
    assert by_id["t_init"].state_entered_ts == 1200.0
    assert by_id["t_rev"].state_entered_ts == 4000.0
    assert by_id["t_noprov"].state_entered_ts is None

    done = hermes_store.query_recently_completed_kanban_tasks(tmp_path, 4500.0)
    assert [(d.card_id, d.title) for d in done] == [("t_done", "Shipped fix")]


def test_collect_pending_approvals_digest_deduplicates_and_wiki_details(tmp_path: Path) -> None:
    ops_mem = tmp_path / "profiles" / "ops" / "pending" / "memory"
    ops_sk = tmp_path / "profiles" / "ops" / "pending" / "skills"
    per_mem = tmp_path / "profiles" / "personal" / "pending" / "memory"
    ops_mem.mkdir(parents=True)
    ops_sk.mkdir(parents=True)
    per_mem.mkdir(parents=True)

    for idx in (1, 2):
        (ops_mem / f"m{idx}.json").write_text(
            json.dumps(
                {
                    "id": f"m{idx}",
                    "subsystem": "memory",
                    "action": "batch",
                    "summary": "Add rule: always check CI status",
                    "created_at": 1000 + idx,
                    "payload": {"operations": [{"action": "add", "content": "rule"}]},
                }
            ),
            encoding="utf-8",
        )
    for idx in (1, 2, 3):
        (ops_sk / f"s{idx}.json").write_text(
            json.dumps(
                {
                    "id": f"s{idx}",
                    "subsystem": "skills",
                    "action": "batch",
                    "summary": f"Patch github skill #{idx}",
                    "created_at": 2000 + idx,
                    "payload": {"operations": [{"name": "github", "action": "patch"}]},
                }
            ),
            encoding="utf-8",
        )
    (per_mem / "p1.json").write_text(
        json.dumps(
            {
                "id": "p1",
                "subsystem": "memory",
                "action": "batch",
                "summary": "Private personal reminder",
                "created_at": 3000,
                "payload": {"operations": [{"action": "add", "content": "private"}]},
            }
        ),
        encoding="utf-8",
    )

    report = hermes_store.collect_pending_approvals_digest(
        tmp_path,
        exclude_profiles=frozenset({"personal"}),
    )
    assert report.raw_memory == 2
    assert report.raw_skills == 3
    assert len(report.groups) == 2
    sk_group = next(g for g in report.groups if g.subsystem == "skills")
    assert sk_group.target == "github"
    assert sk_group.file_count == 3
    assert sk_group.op_count == 3
    mem_group = next(g for g in report.groups if g.subsystem == "memory")
    assert mem_group.file_count == 2

    review_dir = tmp_path / "wiki" / "review"
    review_dir.mkdir(parents=True)
    (review_dir / "2026-12-19.md").write_text("# Daily Review Heading\n\nBody\n", encoding="utf-8")
    details = hermes_store.list_pending_wiki_review_details(tmp_path / "wiki")
    assert [(d.filename, d.title) for d in details] == [("2026-12-19.md", "Daily Review Heading")]
