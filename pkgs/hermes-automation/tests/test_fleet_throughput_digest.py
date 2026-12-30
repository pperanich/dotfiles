"""Unit tests for the zero-token fleet-throughput-digest telemetry job."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hermes_automation.jobs import fleet_throughput_digest as ftd


def _make_board(state_root: Path, board: str) -> sqlite3.Connection:
    db_path = state_root / "kanban" / "boards" / board / "kanban.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE task_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT,
            profile TEXT,
            outcome TEXT,
            started_at REAL,
            ended_at REAL
        );
        CREATE TABLE task_events (
            task_id TEXT,
            kind TEXT,
            payload TEXT,
            created_at REAL
        );
        """
    )
    conn.commit()
    return conn


def test_run_throughput_digest_summarizes_worker_critic_dwell_and_ci(tmp_path: Path) -> None:
    now = 100_000.0
    conn = _make_board(tmp_path, "ferro")
    try:
        # 2 worker runs (30m and 10m -> med 20m, total 40m) + 2 critic runs (2m rework, 2m completed -> total 4m)
        conn.executemany(
            "INSERT INTO task_runs (task_id, profile, outcome, started_at, ended_at) VALUES (?, ?, ?, ?, ?)",
            [
                ("t_1", "ferro", "review_requested", now - 7200, now - 5400),
                ("t_1", "critic", "changes_requested", now - 5100, now - 4980),
                ("t_1", "ferro", "review_requested", now - 4800, now - 4200),
                ("t_1", "critic", "completed", now - 4100, now - 3980),
                ("t_2", "ferro", "crashed", now - 3000, now - 2940),
            ],
        )
        conn.executemany(
            "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, ?, ?, ?)",
            [
                ("t_1", "created", json.dumps({"status": "ready"}), now - 8400),  # 20m ready
                ("t_1", "claimed", "{}", now - 7200),  # 30m running
                ("t_1", "review_requested", "{}", now - 5400),  # 10m review
                ("t_1", "changes_requested", "{}", now - 4800),  # 10m running after immediate claim below
                ("t_1", "claimed", "{}", now - 4800),
                ("t_1", "scheduled", "{}", now - 4200),  # 60m scheduled
                ("t_1", "completed", "{}", now - 600),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    def fake_repo_fetcher(repo: str, _cutoff: float) -> ftd.RepoGiteaMetrics:
        return ftd.RepoGiteaMetrics(
            repo=repo,
            merged_prs=3,
            merged_median_open_min=45.0,
            open_non_draft_prs=2,
            ci_runs=10,
            ci_failed_runs=1,
            ci_median_min=22.5,
            ci_p90_min=48.0,
            slowest_jobs=(("Apple Tests", 8.0, 35.0), ("conformance", 1.0, 20.0)),
        )

    out = ftd.run_throughput_digest(
        tmp_path,
        boards=(("ferro", "pperanich/ferro"),),
        window_hours=6.0,
        repo_fetcher=fake_repo_fetcher,
        now_ts=now,
    )
    assert "Fleet Throughput Telemetry (last 6h)" in out
    assert "3 PR(s) merged, 1 card(s) completed, 1 crashed run(s)" in out
    assert "Workers 41m (91%) vs Critic 4m (9%, rework 1/2 = 50%)" in out
    assert "CI 10 runs (1 fail): med 22.5m / p90 48.0m" in out
    assert "Apple Tests (8.0m q + 35.0m exec)" in out
    assert "scheduled 46% (60m)" in out
    assert "running 31% (40m)" in out


def test_fetch_repo_gitea_metrics_handles_drafts_jobs_and_errors() -> None:
    class FakeClient:
        def get_json(self, path: str, **_kw: object) -> object:
            if "state=open" in path:
                return [
                    {"number": 1, "title": "feat: real PR", "draft": False},
                    {"number": 2, "title": "WIP: hidden draft", "draft": False},
                    {"number": 3, "title": "Draft flag", "draft": True},
                ]
            if "state=closed" in path:
                return [
                    {
                        "number": 10,
                        "merged": True,
                        "created_at": "2026-12-30T10:00:00Z",
                        "merged_at": "2026-12-30T11:00:00Z",
                    },
                    {"number": 9, "merged": False, "created_at": "2026-12-30T10:00:00Z"},
                ]
            if "/jobs" in path:
                return {
                    "jobs": [
                        {
                            "name": "Apple Tests",
                            "started_at": "2026-12-30T10:05:00Z",
                            "completed_at": "2026-12-30T10:35:00Z",
                        }
                    ]
                }
            return {
                "workflow_runs": [
                    {
                        "id": 500,
                        "status": "completed",
                        "conclusion": "success",
                        "created_at": "2026-12-30T10:00:00Z",
                        "updated_at": "2026-12-30T10:35:00Z",
                    }
                ]
            }

    cutoff = ftd._parse_iso_ts("2026-12-30T09:00:00Z")
    assert cutoff is not None
    res = ftd.fetch_repo_gitea_metrics("pperanich/ferro", cutoff_ts=cutoff, client=FakeClient())  # type: ignore[arg-type]
    assert res.open_non_draft_prs == 1
    assert res.merged_prs == 1
    assert res.merged_median_open_min == 60.0
    assert res.ci_runs == 1
    assert res.ci_median_min == 35.0
    assert res.slowest_jobs == (("Apple Tests", 5.0, 30.0),)
