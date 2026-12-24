"""Unit tests for the read-only Hermes Kanban stdio MCP server."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

PKG_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PKG_DIR))

import hermes_kanban_mcp as mcp  # noqa: E402


def _create_board(
    state_root: Path,
    slug: str,
    *,
    name: str | None = None,
    archived: bool = False,
    with_updated_at: bool = False,
) -> Path:
    board_dir = state_root / "kanban" / "boards" / slug
    board_dir.mkdir(parents=True, exist_ok=True)
    if name is not None or archived:
        (board_dir / "board.json").write_text(
            json.dumps({"slug": slug, "name": name or slug.title(), "archived": archived}),
            encoding="utf-8",
        )
    db_path = board_dir / "kanban.db"
    conn = sqlite3.connect(db_path)
    updated_col = ", updated_at INTEGER" if with_updated_at else ""
    conn.execute(
        f"""
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            body TEXT,
            assignee TEXT,
            status TEXT NOT NULL,
            priority INTEGER DEFAULT 0,
            created_by TEXT,
            created_at INTEGER NOT NULL,
            started_at INTEGER,
            completed_at INTEGER,
            workspace_kind TEXT NOT NULL DEFAULT 'scratch',
            branch_name TEXT,
            project_id TEXT,
            result TEXT,
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            last_heartbeat_at INTEGER,
            block_kind TEXT{updated_col}
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE task_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            author TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE task_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT,
            created_at INTEGER NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()
    return db_path


def test_open_sqlite_ro_forbids_writes(tmp_path: Path) -> None:
    db_path = _create_board(tmp_path, "ferro", name="Ferro")
    with mcp.open_sqlite_ro(db_path) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO tasks (id, title, status, created_at) VALUES ('t1', 'x', 'ready', 1700000000)"
            )


def test_list_boards_counts_and_archived_filter(tmp_path: Path) -> None:
    db_ferro = _create_board(tmp_path, "ferro", name="Ferro App")
    conn = sqlite3.connect(db_ferro)
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at) VALUES ('f1', 'One', 'ready', 1700000001)"
    )
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at) VALUES ('f2', 'Two', 'review', 1700000002)"
    )
    conn.execute(
        "INSERT INTO tasks (id, title, status, created_at) VALUES ('f3', 'Three', 'review', 1700000003)"
    )
    conn.commit()
    conn.close()

    _create_board(tmp_path, "old-board", name="Old Board", archived=True)

    res = mcp.kanban_list_boards(tmp_path)
    assert res["untrusted_data"] is True
    assert len(res["boards"]) == 1
    assert res["boards"][0] == {
        "slug": "ferro",
        "name": "Ferro App",
        "archived": False,
        "total_tasks": 3,
        "counts": {"ready": 1, "review": 2},
    }

    res_all = mcp.kanban_list_boards(tmp_path, include_archived=True)
    assert [b["slug"] for b in res_all["boards"]] == ["ferro", "old-board"]


def test_list_cards_filters_clamps_limit_and_derives_updated_at(tmp_path: Path) -> None:
    db_path = _create_board(tmp_path, "ferro", name="Ferro")
    conn = sqlite3.connect(db_path)
    for i in range(120):
        status = "review" if i % 2 == 0 else "ready"
        conn.execute(
            "INSERT INTO tasks (id, title, status, priority, assignee, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (f"task-{i:03d}", f"Card {i}", status, i % 3, "ferro", 1700000000 + i),
        )
    conn.execute(
        "INSERT INTO task_events (task_id, kind, created_at) VALUES ('task-000', 'review_requested', 1700009999)"
    )
    conn.commit()
    conn.close()

    # Limit clamped to 100
    all_res = mcp.kanban_list_cards(tmp_path, board="ferro", limit=500)
    assert all_res["limit"] == 100
    assert all_res["total_returned"] == 100
    # task-000 has the newest event timestamp so it sorts first
    assert all_res["cards"][0]["id"] == "task-000"
    assert all_res["cards"][0]["updated_at"] == "2023-11-15T00:59:59Z"

    # Status filtering
    review_res = mcp.kanban_list_cards(tmp_path, board="ferro", statuses=["review"], limit=5)
    assert review_res["total_returned"] == 5
    assert all(c["status"] == "review" for c in review_res["cards"])


def test_get_card_untrusted_tag_and_bounds(tmp_path: Path) -> None:
    db_path = _create_board(tmp_path, "feedme", name="Feed Me", with_updated_at=True)
    conn = sqlite3.connect(db_path)
    big_body = "B" * (mcp.MAX_BODY_CHARS + 500)
    big_result = "R" * (mcp.MAX_RESULT_CHARS + 500)
    conn.execute(
        """
        INSERT INTO tasks (
            id, title, body, assignee, status, priority, created_by, created_at,
            branch_name, result, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "card-42",
            "Harden parser",
            big_body,
            "feedme",
            "review",
            2,
            "operator",
            1700000000,
            "feat/harden-parser",
            big_result,
            1700000500,
        ),
    )
    for idx in range(25):
        comment_body = ("C" * (mcp.MAX_COMMENT_CHARS + 50)) if idx == 24 else f"Comment {idx}"
        conn.execute(
            "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, ?, ?, ?)",
            ("card-42", "critic", comment_body, 1700000100 + idx),
        )
    conn.commit()
    conn.close()

    res = mcp.kanban_get_card(tmp_path, board="feedme", task_id="card-42")
    assert res["untrusted_data"] is True
    assert "untrusted" in res["notice"].lower()
    assert res["card"]["body_truncated"] is True
    assert len(res["card"]["body"]) <= mcp.MAX_BODY_CHARS
    assert res["card"]["result_truncated"] is True
    assert len(res["card"]["result"]) <= mcp.MAX_RESULT_CHARS
    assert res["comments_total"] == 25
    assert res["comments_truncated"] is True
    assert len(res["comments"]) == mcp.MAX_COMMENTS
    # Chronological order of the 20 most recent comments (idx 5..24)
    assert res["comments"][0]["body"] == "Comment 5"
    assert res["comments"][-1]["truncated"] is True
    assert len(res["comments"][-1]["body"]) <= mcp.MAX_COMMENT_CHARS


def test_path_traversal_and_missing_targets_rejected(tmp_path: Path) -> None:
    _create_board(tmp_path, "ferro", name="Ferro")
    with pytest.raises(mcp.ToolError):
        mcp.kanban_list_cards(tmp_path, board="../etc")
    with pytest.raises(mcp.ToolError):
        mcp.kanban_list_cards(tmp_path, board="a/b")
    with pytest.raises(mcp.ToolError):
        mcp.kanban_get_card(tmp_path, board="ferro", task_id="missing-id")


def test_stdio_jsonrpc_roundtrip(tmp_path: Path) -> None:
    db_path = _create_board(tmp_path, "ferro", name="Ferro")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO tasks (id, title, body, status, assignee, created_at) VALUES ('k-1', 'Ship MCP', 'Details', 'ready', 'ferro', 1700000000)"
    )
    conn.commit()
    conn.close()

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "kanban_list_boards", "arguments": {}}},
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "kanban_get_card", "arguments": {"board": "ferro", "task_id": "k-1"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "kanban_get_card", "arguments": {"board": "nope", "task_id": "k-1"}},
        },
        {"jsonrpc": "2.0", "id": 7, "method": "unknown/method"},
    ]
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n{bad json\n"

    proc = subprocess.run(
        [sys.executable, str(PKG_DIR / "hermes_kanban_mcp.py"), "--hermes-home", str(tmp_path)],
        input=stdin_payload,
        text=True,
        capture_output=True,
        check=True,
    )
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    # notifications/initialized emits no response -> 8 responses total (ids 1,2,3,4,5,6,7 + parse error)
    assert len(lines) == 8
    by_id = {entry["id"]: entry for entry in lines}

    assert by_id[1]["result"]["serverInfo"]["name"] == "hermes-kanban-mcp"
    assert by_id[1]["result"]["protocolVersion"] == "2025-03-26"
    assert by_id[2]["result"] == {}
    tool_names = [t["name"] for t in by_id[3]["result"]["tools"]]
    assert tool_names == ["kanban_list_boards", "kanban_list_cards", "kanban_get_card"]

    boards_payload = json.loads(by_id[4]["result"]["content"][0]["text"])
    assert boards_payload["boards"][0]["slug"] == "ferro"

    card_payload = json.loads(by_id[5]["result"]["content"][0]["text"])
    assert card_payload["untrusted_data"] is True
    assert card_payload["card"]["title"] == "Ship MCP"

    assert by_id[6]["result"]["isError"] is True
    assert by_id[7]["error"]["code"] == -32601
    assert by_id[None]["error"]["code"] == -32700
