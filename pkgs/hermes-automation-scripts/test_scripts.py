#!/usr/bin/env python3
"""Unit tests for hermes-automation-scripts."""

from __future__ import annotations

import json
import sqlite3
import ssl
import tempfile
import unittest
from pathlib import Path

import gitea_ci_watch as ci
import wiki_garden_check as garden


class TestGiteaCiWatch(unittest.TestCase):
    def test_bootstrap_then_no_change_then_new_failure_and_pr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state" / "gitea-ci-watch.json"
            sample = {
                "runs": [
                    {
                        "id": 10,
                        "status": "failure",
                        "display_title": "CI",
                        "head_branch": "main",
                        "head_sha": "abcdef1234",
                        "html_url": "https://gitea.example/runs/10",
                    }
                ],
                "pulls": [
                    {
                        "number": 3,
                        "title": "Existing PR",
                        "updated_at": "2026-12-09T10:00:00Z",
                        "user": {"login": "hermes-bot"},
                        "html_url": "https://gitea.example/pulls/3",
                    }
                ],
            }

            # Initial run seeds state silently.
            out1 = ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=lambda _r: sample)
            self.assertEqual(out1, "")
            self.assertTrue(state_path.exists())

            # Unchanged run stays silent.
            out2 = ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=lambda _r: sample)
            self.assertEqual(out2, "")

            # New failure + updated PR surfaces in Markdown.
            updated = {
                "runs": [
                    {
                        "id": 11,
                        "status": "failure",
                        "display_title": "Lint",
                        "head_branch": "feat/x",
                        "head_sha": "1234567890",
                        "html_url": "https://gitea.example/runs/11",
                    },
                    sample["runs"][0],
                ],
                "pulls": [
                    {
                        "number": 3,
                        "title": "Existing PR",
                        "updated_at": "2026-12-09T11:00:00Z",
                        "user": {"login": "hermes-bot"},
                        "html_url": "https://gitea.example/pulls/3",
                    }
                ],
            }
            out3 = ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=lambda _r: updated)
            self.assertIn("run #11", out3)
            self.assertNotIn("run #10", out3)
            self.assertIn("PR #3", out3)

    def test_fetcher_error_surfaces_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "gitea-ci-watch.json"

            def boom(_repo: str) -> dict:
                raise RuntimeError("broker unreachable")

            out = ci.run_watch(["pperanich/dotfiles"], state_path, fetcher=boom)
            self.assertIn("Gitea Watch Errors", out)
            self.assertIn("broker unreachable", out)

    def test_build_mtls_context_clears_strict_flag(self) -> None:
        ctx = ci.build_mtls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        strict = getattr(ssl, "VERIFY_X509_STRICT", 0)
        if strict:
            self.assertEqual(ctx.verify_flags & strict, 0)


class TestWikiGardenCheck(unittest.TestCase):
    def _create_db(self, path: Path, started_at: float, message_count: int = 2) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        try:
            conn.execute(
                """
                CREATE TABLE sessions (
                    id TEXT PRIMARY KEY,
                    started_at REAL NOT NULL,
                    last_activity_at REAL,
                    hidden INTEGER DEFAULT 0,
                    message_count INTEGER DEFAULT 0
                )
                """
            )
            conn.execute(
                "INSERT INTO sessions (id, started_at, last_activity_at, hidden, message_count) VALUES (?, ?, ?, 0, ?)",
                ("s1", started_at, started_at, message_count),
            )
            conn.commit()
        finally:
            conn.close()

    def test_quiet_vs_actionable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wiki_dir = root / "wiki"
            (wiki_dir / "review").mkdir(parents=True)
            state_root = root / "hermes"
            state_path = state_root / "profiles" / "gardener" / "state" / "wiki-garden.json"
            self._create_db(state_root / "state.db", started_at=500.0)

            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({"last_check_ts": 1000.0}), encoding="utf-8")

            # No new sessions and no review files -> wakeAgent=false
            out_quiet = garden.run_check(wiki_dir, state_root, state_path, now_ts=1500.0)
            self.assertEqual(out_quiet, "wakeAgent=false")

            # Add a review draft and a new profile session -> digest printed
            (wiki_dir / "review" / "candidate.md").write_text("# Draft\n", encoding="utf-8")
            self._create_db(state_root / "profiles" / "ops" / "state.db", started_at=1600.0)
            out_active = garden.run_check(wiki_dir, state_root, state_path, now_ts=2000.0)
            self.assertIn("candidate.md", out_active)
            self.assertIn("ops=1", out_active)


if __name__ == "__main__":
    unittest.main()
