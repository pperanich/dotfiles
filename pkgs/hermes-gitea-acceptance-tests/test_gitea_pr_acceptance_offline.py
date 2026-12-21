"""Offline disposable-board + fake-forge proof for native Gitea PR acceptance."""

from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from hermes_cli import kanban_db, kanban_db_connect
from hermes_cli.kanban_pr_acceptance import _collect_gitea_acceptance, validate_contract

HEAD_SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
NEXT_SHA = "9999888877776666555544443333222211110000"
SECRET_TOKEN = "gitea-offline-proof-secret-999"


class _FakeGitea:
    def __init__(self) -> None:
        self.head_sha = HEAD_SHA
        self.advance_after_status = False
        self.pr_state = "open"
        self.merged = False
        self.status_entries: list[dict[str, Any]] = [
            {"id": 10, "context": "CI / Presubmit (pull_request)", "status": "success", "target_url": "http://ci/10"}
        ]
        self.protection: dict[str, Any] = {
            "branch_name": "main",
            "enable_status_check": True,
            "status_check_contexts": ["CI / Presubmit (pull_request)"],
            "required_approvals": 0,
            "block_on_rejected_reviews": True,
            "dismiss_stale_approvals": True,
            "enable_approvals_whitelist": False,
            "approvals_whitelist_username": [],
        }
        self.reviews: list[dict[str, Any]] = []
        self.force_http_error: int | None = None
        self.pr_reads = 0

        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, code: int, payload: Any) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if fake.force_http_error is not None:
                    self._send(fake.force_http_error, {"message": f"denied with token {SECRET_TOKEN}"})
                    return
                if self.headers.get("Authorization") != f"token {SECRET_TOKEN}":
                    self._send(401, {"message": "unauthorized"})
                    return
                if self.path == "/api/v1/repos/pperanich/demo/pulls/7":
                    fake.pr_reads += 1
                    self._send(
                        200,
                        {
                            "state": fake.pr_state,
                            "merged": fake.merged,
                            "head": {"sha": fake.head_sha},
                            "base": {"ref": "main"},
                        },
                    )
                    return
                if self.path == "/api/v1/repos/pperanich/demo/branch_protections":
                    self._send(200, [fake.protection])
                    return
                if self.path.startswith("/api/v1/repos/pperanich/demo/commits/") and self.path.endswith("/status"):
                    if fake.advance_after_status:
                        fake.head_sha = NEXT_SHA
                    self._send(200, {"statuses": fake.status_entries})
                    return
                if self.path == "/api/v1/repos/pperanich/demo/pulls/7/reviews":
                    self._send(200, fake.reviews)
                    return
                self._send(404, {"message": "not found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    forge = _FakeGitea()
    tok_file = tmp_path / "gitea-read-token"
    tok_file.write_text(SECRET_TOKEN + "\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_GITEA_URL", forge.base_url)
    monkeypatch.setenv("HERMES_GITEA_READ_TOKEN_FILE", str(tok_file))
    db_path = tmp_path / "kanban.db"
    conn = kanban_db_connect.connect(db_path)
    try:
        yield forge, conn
    finally:
        conn.close()
        forge.close()


def _create_scheduled_card(conn: Any, base_url: str, *, contract: str | None = None) -> tuple[str, str]:
    pr_url = f"{base_url}/pperanich/demo/pulls/7"
    tid = kanban_db.create_task(
        conn,
        title="Demo Gitea acceptance card",
        assignee=None,
        completion_contract=contract or pr_url,
    )
    future = int(time.time()) + 3600
    conn.execute("UPDATE tasks SET status='scheduled', scheduled_until=? WHERE id=?", (future, tid))
    conn.commit()
    return tid, pr_url


def _events(conn: Any, task_id: str, event_type: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT payload FROM task_events WHERE task_id=? AND kind=? ORDER BY id",
        (task_id, event_type),
    ).fetchall()
    return [json.loads(r[0]) for r in rows]


def test_scheduled_green_ci_atomically_completes(env_setup: Any) -> None:
    forge, conn = env_setup
    tid, pr_url = _create_scheduled_card(conn, forge.base_url, contract="gitea:pperanich/demo")
    ok = kanban_db.complete_task(
        conn,
        tid,
        result="Merged cleanly after green CI.",
        metadata={"published_pr": pr_url, "expected_head_sha": HEAD_SHA},
    )
    assert ok is True
    row = conn.execute("SELECT status, scheduled_until, completion_contract FROM tasks WHERE id=?", (tid,)).fetchone()
    assert row["status"] == "done"
    assert row["scheduled_until"] is None
    assert row["completion_contract"] == pr_url
    ev = _events(conn, tid, "pr_acceptance")
    assert len(ev) == 1 and ev[0]["ok"] is True and ev[0]["forge"] == "gitea"
    assert ev[0]["head_sha"] == HEAD_SHA


def test_failing_required_check_keeps_scheduled(env_setup: Any) -> None:
    forge, conn = env_setup
    forge.status_entries = [
        {"id": 11, "context": "CI / Presubmit (pull_request)", "status": "failure", "target_url": "http://ci/11"}
    ]
    tid, pr_url = _create_scheduled_card(conn, forge.base_url)
    ok = kanban_db.complete_task(conn, tid, result="Attempt", metadata={"published_pr": pr_url})
    assert ok is False
    row = conn.execute("SELECT status, last_failure_error FROM tasks WHERE id=?", (tid,)).fetchone()
    assert row["status"] == "scheduled"
    assert "failure" in row["last_failure_error"]
    assert "CI / Presubmit (pull_request)" in row["last_failure_error"]


def test_pending_check_keeps_scheduled(env_setup: Any) -> None:
    forge, conn = env_setup
    forge.status_entries = [
        {"id": 12, "context": "CI / Presubmit (pull_request)", "status": "pending", "target_url": "http://ci/12"}
    ]
    tid, pr_url = _create_scheduled_card(conn, forge.base_url)
    assert kanban_db.complete_task(conn, tid, result="Attempt", metadata={"published_pr": pr_url}) is False
    ev = _events(conn, tid, "pr_acceptance")
    assert ev[-1]["classification"] == "pending"


def test_head_sha_advances_mid_check_is_stale(env_setup: Any) -> None:
    forge, conn = env_setup
    forge.advance_after_status = True
    tid, pr_url = _create_scheduled_card(conn, forge.base_url)
    assert kanban_db.complete_task(conn, tid, result="Attempt", metadata={"published_pr": pr_url}) is False
    row = conn.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
    assert row["status"] == "scheduled"
    assert _events(conn, tid, "pr_acceptance")[-1]["classification"] == "stale"


def test_expected_head_sha_mismatch_is_stale(env_setup: Any) -> None:
    forge, conn = env_setup
    tid, pr_url = _create_scheduled_card(conn, forge.base_url)
    assert (
        kanban_db.complete_task(
            conn,
            tid,
            result="Attempt",
            metadata={"published_pr": pr_url, "expected_head_sha": NEXT_SHA},
        )
        is False
    )
    assert _events(conn, tid, "pr_acceptance")[-1]["classification"] == "stale"


def test_request_changes_and_missing_approval(env_setup: Any) -> None:
    forge, conn = env_setup
    forge.reviews = [
        {"id": 1, "state": "REQUEST_CHANGES", "commit_id": HEAD_SHA, "user": {"login": "hermes-critic"}}
    ]
    tid, pr_url = _create_scheduled_card(conn, forge.base_url)
    assert kanban_db.complete_task(conn, tid, result="Attempt", metadata={"published_pr": pr_url}) is False
    assert _events(conn, tid, "pr_acceptance")[-1]["classification"] == "review_rejected"

    forge.protection["required_approvals"] = 1
    forge.protection["enable_approvals_whitelist"] = True
    forge.protection["approvals_whitelist_username"] = ["hermes-critic"]
    forge.reviews = []
    assert kanban_db.complete_task(conn, tid, result="Attempt", metadata={"published_pr": pr_url}) is False
    assert _events(conn, tid, "pr_acceptance")[-1]["classification"] == "review_missing"

    forge.reviews = [{"id": 2, "state": "APPROVED", "commit_id": HEAD_SHA, "user": {"login": "hermes-critic"}}]
    assert kanban_db.complete_task(conn, tid, result="Approved.", metadata={"published_pr": pr_url}) is True


@pytest.mark.parametrize("code", [401, 403, 404])
def test_auth_errors_redact_token(env_setup: Any, code: int) -> None:
    forge, conn = env_setup
    forge.force_http_error = code
    tid, pr_url = _create_scheduled_card(conn, forge.base_url)
    assert kanban_db.complete_task(conn, tid, result="Attempt", metadata={"published_pr": pr_url}) is False
    row = conn.execute("SELECT status, last_failure_error FROM tasks WHERE id=?", (tid,)).fetchone()
    assert row["status"] == "scheduled"
    ev = _events(conn, tid, "pr_acceptance")[-1]
    assert ev["classification"] == "auth"
    assert SECRET_TOKEN not in json.dumps(ev)
    assert SECRET_TOKEN not in (row["last_failure_error"] or "")


def test_validate_contract_rejects_unlisted_host_and_preserves_github(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERMES_GITEA_URL", "https://gitea.example.test:8444")
    assert validate_contract("local-only") == "local-only"
    assert validate_contract("octo/repo") == "octo/repo"
    assert validate_contract("https://github.com/octo/repo/pull/42") == "https://github.com/octo/repo/pull/42"
    assert validate_contract("gitea:pperanich/demo") == "gitea:pperanich/demo"
    assert (
        validate_contract("https://gitea.example.test:8444/pperanich/demo/pulls/7")
        == "https://gitea.example.test:8444/pperanich/demo/pulls/7"
    )
    with pytest.raises(ValueError):
        validate_contract("https://evil.example.test/pperanich/demo/pulls/7")
    with pytest.raises(ValueError):
        validate_contract("https://gitea.example.test:9999/pperanich/demo/pulls/7")

    # Sanity check direct Gitea collector refuses missing HERMES_GITEA_URL.
    monkeypatch.delenv("HERMES_GITEA_URL", raising=False)
    rec = _collect_gitea_acceptance("gitea:pperanich/demo", None)
    assert rec["ok"] is False and rec["classification"] == "auth"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, *sys.argv[1:]]))
