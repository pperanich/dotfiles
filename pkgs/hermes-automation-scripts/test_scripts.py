#!/usr/bin/env python3
"""Unit tests for hermes-automation-scripts."""

from __future__ import annotations

import json
import os
import sqlite3
import ssl
import tempfile
import unittest
from pathlib import Path

import gitea_ci_watch as ci
import gitea_pr_critic as critic
import gitea_weekly_digest as weekly
import hermes_hygiene_watch as hygiene
import morning_context as morning
import public_tls_watch as tls_watch
import upstream_releases_check as releases
import wiki_garden_check as garden
import worker_disk_watch as disk_watch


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


class TestWorkerDiskWatch(unittest.TestCase):
    def test_clean_idle_target_respects_active_and_age_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = 2_000_000_000.0
            old = now - 10 * 86400.0
            fresh = now - 2 * 86400.0

            # Idle old worktree -> target/ removed, source preserved.
            wt_old = root / "wt-old"
            (wt_old / "target" / "debug").mkdir(parents=True)
            (wt_old / "target" / "CACHEDIR.TAG").write_text("Signature", encoding="utf-8")
            (wt_old / "src.rs").write_text("fn main() {}", encoding="utf-8")
            os.utime(wt_old / "src.rs", (old, old))
            os.utime(wt_old, (old, old))

            # Active old worktree (named in Rex output) -> target/ kept.
            wt_active = root / "wt-active"
            (wt_active / "target" / "debug").mkdir(parents=True)
            os.utime(wt_active, (old, old))

            # Fresh worktree -> target/ kept.
            wt_fresh = root / "wt-fresh"
            (wt_fresh / "target" / "debug").mkdir(parents=True)
            os.utime(wt_fresh, (fresh, fresh))

            cleaned = disk_watch.clean_idle_worktree_targets(
                root,
                auto_clean_days=7.0,
                active_rex_blob="session wt-active",
                active_ps_blob="",
                now_ts=now,
            )
            self.assertEqual([c["worktree"] for c in cleaned], ["wt-old"])
            self.assertFalse((wt_old / "target").exists())
            self.assertTrue((wt_old / "src.rs").is_file())
            self.assertTrue((wt_active / "target").is_dir())
            self.assertTrue((wt_fresh / "target").is_dir())

    def test_evaluate_thresholds_silent_then_warn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "disk.json"
            ok_rep = [
                {
                    "host": "pp-ms1",
                    "used_pct": 40.0,
                    "used_gib": 370.0,
                    "avail_gib": 550.0,
                    "total_gib": 920.0,
                    "worktrees_gib": 5.0,
                    "worktrees": [],
                    "extras_gib": {},
                    "cleaned_targets": [],
                }
            ]
            self.assertEqual(disk_watch.evaluate_and_format(ok_rep, state), "wakeAgent=false")

            high_wt = [dict(ok_rep[0], worktrees_gib=80.0)]
            out = disk_watch.evaluate_and_format(high_wt, state)
            self.assertIn("WARN", out)
            self.assertIn("worktrees=80.0 GiB", out)


class TestHermesHygieneWatch(unittest.TestCase):
    def test_detects_stuck_kanban_and_pending_buildup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = 2_000_000_000.0
            conn = sqlite3.connect(root / "kanban.db")
            try:
                conn.execute(
                    "CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, updated_at REAL)"
                )
                conn.execute(
                    "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
                    ("t1", "Stuck task", "blocked", "ops", now - 30 * 3600.0),
                )
                conn.commit()
            finally:
                conn.close()

            pdir = root / "profiles" / "ops" / "pending" / "memory"
            pdir.mkdir(parents=True)
            for i in range(6):
                (pdir / f"{i}.json").write_text("{}", encoding="utf-8")

            out = hygiene.run_hygiene(root, stale_hours=24.0, pending_threshold=5, now_ts=now, rex_lister=lambda: [])
            self.assertIn("Stuck task", out)
            self.assertIn("6 pending", out)


class TestUpstreamReleasesAndTlsAndMorning(unittest.TestCase):
    def test_atom_parse_and_transient_error_fallback(self) -> None:
        atom = b"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <id>tag:github.com,2008:Repository/1/v1.2.3</id>
            <link rel="alternate" type="text/html" href="https://github.com/org/repo/releases/tag/v1.2.3"/>
            <title>Release v1.2.3</title>
          </entry>
        </feed>"""
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "releases.json"
            out1 = releases.collect_releases(["org/repo"], cache, fetcher=lambda _r: atom)
            self.assertEqual(out1, "org/repo: v1.2.3 — Release v1.2.3")

            def fail(_r: str) -> bytes:
                raise RuntimeError("network blip")

            # Transient error keeps deterministic cached output.
            out2 = releases.collect_releases(["org/repo"], cache, fetcher=fail)
            self.assertEqual(out2, out1)

    def test_tls_watch_silent_vs_warn(self) -> None:
        self.assertEqual(tls_watch.run_tls_watch(["example.com:443"], warn_days=21.0, prober=lambda _h, _p: 45.0), "")
        warn = tls_watch.run_tls_watch(["example.com:443"], warn_days=21.0, prober=lambda _h, _p: 10.0)
        self.assertIn("expires in `10.0` days", warn)

    def test_morning_context_and_weekly_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "wiki" / "review").mkdir(parents=True)
            (root / "wiki" / "review" / "proposal.md").write_text("# P", encoding="utf-8")
            ctx = morning.build_context(
                root,
                root / "wiki",
                ["pperanich/feed-me"],
                fetcher=lambda _r: {"issues": [{"number": 40, "title": "Prod hold"}], "pulls": []},
            )
            self.assertIn("proposal.md", ctx)
            self.assertIn("issue #40", ctx)

            now = 1_800_000_000.0
            merged_iso = "2027-01-15T00:00:00Z"
            digest = weekly.summarize_weekly(
                ["pperanich/dotfiles"],
                fetcher=lambda _r: {
                    "closed_prs": [{"number": 9, "merged": True, "merged_at": merged_iso, "title": "Ship it"}],
                    "open_prs": [],
                    "open_issues": [],
                },
                now_ts=now,
            )
            self.assertIn("Weekly Gitea & Worktree Digest", digest)


class TestGiteaPrCritic(unittest.TestCase):
    def test_skips_draft_and_marker_posts_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "pr-reviews.json"
            posted: list[tuple[str, int, dict]] = []
            prs = [
                {"number": 1, "title": "WIP: draft", "draft": True, "head": {"sha": "aaa"}, "_review_bodies": []},
                {
                    "number": 2,
                    "title": "Already reviewed",
                    "draft": False,
                    "head": {"sha": "bbb"},
                    "_review_bodies": ["LGTM\n\n<!-- hermes-critic-sha:bbb -->"],
                },
                {
                    "number": 3,
                    "title": "Fix race",
                    "draft": False,
                    "head": {"sha": "ccc1234567"},
                    "html_url": "https://gitea.example/pulls/3",
                    "_review_bodies": [],
                },
            ]
            out = critic.run_critic_sweep(
                ["pperanich/feed-me"],
                state,
                Path(tmp),
                list_prs=lambda _r: prs,
                fetch_bundle=lambda _r, n, _s: {
                    "pr": {"number": n, "title": "Fix race", "head": {"ref": "fix", "sha": "ccc1234567"}, "base": {"ref": "main"}},
                    "files": [{"filename": "a.rs", "status": "modified", "additions": 3, "deletions": 1}],
                    "diff": "+let x = 1;",
                    "status": {"state": "success"},
                },
                reviewer=lambda _p: "Found race condition in a.rs.\n\nVERDICT: REQUEST_CHANGES",
                post_review=lambda r, n, payload: (posted.append((r, n, payload)) or {}),
            )
            self.assertEqual(len(posted), 1)
            self.assertEqual(posted[0][1], 3)
            self.assertEqual(posted[0][2]["event"], "REQUEST_CHANGES")
            self.assertIn("<!-- hermes-critic-sha:ccc1234567 -->", posted[0][2]["body"])
            self.assertIn("PR #3", out)

            # Second sweep with same SHA stays completely silent.
            out2 = critic.run_critic_sweep(
                ["pperanich/feed-me"],
                state,
                Path(tmp),
                list_prs=lambda _r: prs,
                fetch_bundle=lambda *_a: self.fail("should not refetch"),
                reviewer=lambda *_a: self.fail("should not review again"),
                post_review=lambda *_a: self.fail("should not repost"),
            )
            self.assertEqual(out2, "")

    def test_extract_hermes_reply_and_never_auto_approve(self) -> None:
        raw = "Query: hi\n────\n☤ Hermes\nLooks clean.\n\nVERDICT: APPROVE\n────────\nResume this session with:"
        reply = critic.extract_hermes_reply(raw)
        self.assertEqual(reply, "Looks clean.\n\nVERDICT: APPROVE")
        self.assertEqual(critic.parse_verdict(reply), "COMMENT")


if __name__ == "__main__":
    unittest.main()
