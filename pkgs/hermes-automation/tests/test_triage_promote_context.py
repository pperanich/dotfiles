"""Unit tests for the ferro/feedme triage-promote wakeAgent pre-gate."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from hermes_automation.config import HermesPaths
from hermes_automation.jobs import triage_promote_context as tpc


def _make_paths(tmp_path: Path, profile: str) -> HermesPaths:
    state_root = tmp_path / ".hermes"
    prof_home = state_root / "profiles" / profile
    state_dir = prof_home / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_root / "state").mkdir(parents=True, exist_ok=True)
    return HermesPaths(
        hermes_home=prof_home,
        state_root=state_root,
        state_dir=state_dir,
        wiki_dir=tmp_path / "wiki",
        user_home=tmp_path,
    )


def _init_board_db(state_root: Path, board: str) -> Path:
    db_path = state_root / "kanban" / "boards" / board / "kanban.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT,
            status TEXT,
            assignee TEXT,
            priority INTEGER DEFAULT 0,
            body TEXT DEFAULT '',
            created_at INTEGER,
            updated_at INTEGER,
            completed_at INTEGER,
            block_recurrences INTEGER DEFAULT 0,
            block_kind TEXT
        );
        CREATE TABLE task_links (
            parent_id TEXT,
            child_id TEXT
        );
        """
    )
    conn.close()
    return db_path


def _write_main_health(state_root: Path, repo: str, state: str) -> None:
    path = state_root / "state" / "gitea-main-health.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"repos": {repo: {"state": state}}}), encoding="utf-8")


def test_resolve_project_strictly_scoped_to_ferro_and_feedme(tmp_path: Path) -> None:
    assert tpc.resolve_project("ferro").board == "ferro"
    assert tpc.resolve_project("feedme").board == "feed-me"
    assert tpc.resolve_project("feed-me").slug == "feedme"
    assert tpc.resolve_project("golfcoach").board == "golf-swing-coach"
    assert tpc.resolve_project("golf-swing-coach").slug == "golfcoach"

    ferro_home = tmp_path / ".hermes" / "profiles" / "ferro"
    assert tpc.resolve_project(hermes_home=ferro_home, env={}).slug == "ferro"

    golfcoach_home = tmp_path / ".hermes" / "profiles" / "golfcoach"
    assert tpc.resolve_project(hermes_home=golfcoach_home, env={}).slug == "golfcoach"

    feedme_scripts = tmp_path / ".hermes" / "profiles" / "feedme" / "scripts"
    assert tpc.resolve_project(env={}, cwd=feedme_scripts).slug == "feedme"

    for disallowed in ("brightframe", "passage", "ops", "personal", "critic", "default"):
        with pytest.raises(ValueError):
            tpc.resolve_project(disallowed)
        disallowed_home = tmp_path / ".hermes" / "profiles" / disallowed
        with pytest.raises(ValueError):
            tpc.resolve_project(hermes_home=disallowed_home, env={})


def test_wake_false_when_at_cap_red_main_or_no_eligible_cards(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path, "ferro")
    db_path = _init_board_db(paths.state_root, "ferro")
    _write_main_health(paths.state_root, "pperanich/ferro", "green")

    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        INSERT INTO tasks VALUES ('t_run1', 'Active worker', 'running', 'ferro', 80, '', 10, 10, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_rev1', 'In critic review', 'review', 'critic', 80, '', 11, 11, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_elig', 'Ready-to-go triage', 'triage', 'ferro', 90, 'Do feature X', 12, 12, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_crit', 'Critic triage card', 'triage', 'critic', 95, 'Review', 13, 13, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_bloop', 'Blocked loop', 'triage', 'ferro', 99, 'Loop', 14, 14, NULL, 2, 'manual');
        INSERT INTO tasks VALUES ('t_child', 'Waiting child', 'triage', 'ferro', 98, 'Child', 15, 15, NULL, 0, NULL);
        INSERT INTO task_links VALUES ('t_elig', 't_child');
        """
    )
    conn.commit()
    conn.close()

    project = tpc.PROJECTS["ferro"]

    # 1 running + 1 review (even assigned to critic) == 2 active -> wakeAgent=false.
    woke, out = tpc.evaluate_triage_promote_gate(project, paths, now_ts=1000.0)
    assert woke is False
    assert json.loads(out) == {"wakeAgent": False}

    # Drop review card to done -> 1 slot open, but red main still suppresses wake.
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE tasks SET status = 'done', completed_at = 20 WHERE id = 't_rev1'")
    conn.commit()
    conn.close()
    _write_main_health(paths.state_root, "pperanich/ferro", "red")

    woke, out = tpc.evaluate_triage_promote_gate(project, paths, now_ts=1000.0)
    assert woke is False
    assert json.loads(out) == {"wakeAgent": False}

    # Main green again, but block t_elig -> wakeAgent=false (critic/bloop/parent-blocked excluded).
    _write_main_health(paths.state_root, "pperanich/ferro", "green")
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE tasks SET status = 'blocked' WHERE id = 't_elig'")
    conn.commit()
    conn.close()

    woke, out = tpc.evaluate_triage_promote_gate(project, paths, now_ts=1000.0)
    assert woke is False
    assert json.loads(out) == {"wakeAgent": False}

    # Completing t_elig unblocks t_child, making it eligible and waking the agent.
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE tasks SET status = 'done', completed_at = 25 WHERE id = 't_elig'")
    conn.commit()
    conn.close()

    # Pending gateway drain/reload suppresses wake until restart finishes.
    pending_sentinel = paths.state_root / ".gateway-reload-pending"
    pending_sentinel.write_text("pending\n", encoding="utf-8")
    woke_drain, out_drain = tpc.evaluate_triage_promote_gate(project, paths, dry_run=True, now_ts=1000.0)
    assert woke_drain is False and json.loads(out_drain) == {"wakeAgent": False}
    pending_sentinel.unlink()

    woke, out = tpc.evaluate_triage_promote_gate(project, paths, dry_run=True, now_ts=1000.0)
    assert woke is True
    assert "t_child" in out
    assert "t_crit" not in out
    assert "t_bloop" not in out


def test_wake_digest_priority_unblocks_todo_git_log_and_cooldown(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path, "feedme")
    db_path = _init_board_db(paths.state_root, "feed-me")
    _write_main_health(paths.state_root, "pperanich/feed-me", "green")

    # Seed a small local git repo to verify recent commit injection.
    repo_dir = tmp_path / "repos" / "feed-me"
    repo_dir.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo_dir), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"], check=True)
    (repo_dir / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "feat: add vegan filter"], check=True)

    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        INSERT INTO tasks VALUES ('t_done1', 'Shipped parser fix', 'done', 'feedme', 70, '', 5, 5, 50, 0, NULL);
        INSERT INTO tasks VALUES ('t_todo1', 'Verify Android CI workflow', 'todo', 'feedme', 90, '', 6, 6, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_prereq', 'Restore Android CI with PR #184', 'triage', 'feedme', 80, 'Fix Gradle build.', 7, 7, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_high', 'Higher priority unrelated card', 'triage', 'feedme', 95, 'Improve UI.', 8, 8, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_human', 'Owner: sign legal LLC forms', 'triage', 'feedme', 99, 'Manual checklist.', 9, 9, NULL, 0, NULL);
        INSERT INTO task_links VALUES ('t_prereq', 't_todo1');
        """
    )
    conn.commit()
    conn.close()

    project = tpc.PROJECTS["feedme"]

    # Dry-run wakes and formats digest without persisting cooldown state.
    woke, out = tpc.evaluate_triage_promote_gate(project, paths, dry_run=True, now_ts=1000.0)
    assert woke is True
    assert not paths.state_file("triage-promote-gate.json").exists()
    assert "slots_open = 2" in out
    assert "t_todo1 [@feedme, waiting on: t_prereq:triage]" in out
    assert "feat: add vegan filter" in out
    assert "t_done1 [@feedme] Shipped parser fix" in out
    # Prerequisite unblocking a waiting todo child surfaces ahead of higher-priority non-unblocking cards.
    assert out.index("t_prereq") < out.index("t_high")
    assert "[unblocks: t_todo1:todo]" in out
    assert out.splitlines()[-1].strip() != tpc.WAKE_FALSE_LINE

    # Live wake writes cooldown state; immediate repeat on unchanged board suppresses wake.
    woke1, _ = tpc.evaluate_triage_promote_gate(project, paths, now_ts=1000.0)
    assert woke1 is True
    woke2, out2 = tpc.evaluate_triage_promote_gate(project, paths, now_ts=1900.0)
    assert woke2 is False and json.loads(out2) == {"wakeAgent": False}

    # --force overrides cooldown; elapsed > cooldown also wakes.
    woke_force, _ = tpc.evaluate_triage_promote_gate(project, paths, force=True, dry_run=True, now_ts=1900.0)
    assert woke_force is True
    woke_later, _ = tpc.evaluate_triage_promote_gate(
        project, paths, dry_run=True, now_ts=1000.0 + tpc.DEFAULT_COOLDOWN_SECONDS + 5
    )
    assert woke_later is True

    # Any board mutation (e.g. an unrelated card promoted to ready) invalidates the fingerprint immediately.
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE tasks SET status = 'ready' WHERE id = 't_high'")
    conn.commit()
    conn.close()
    woke_changed, out_changed = tpc.evaluate_triage_promote_gate(project, paths, now_ts=1900.0)
    assert woke_changed is True
    assert "slots_open = 1" in out_changed


def test_main_rejects_disallowed_profile_and_supports_help(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _make_paths(tmp_path, "ferro")
    _init_board_db(paths.state_root, "ferro")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(paths.hermes_home))

    assert tpc.main(["--project", "passage"]) == 2
    assert "allowed: feedme, ferro, golfcoach" in capsys.readouterr().err

    assert tpc.main(["--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out) == {"wakeAgent": False}


def test_hold_markers_owner_prefixes_excluded_and_blocked_prs_surfaced(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path, "ferro")
    db_path = _init_board_db(paths.state_root, "ferro")
    _write_main_health(paths.state_root, "pperanich/ferro", "green")

    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE task_comments (task_id TEXT, body TEXT);
        INSERT INTO tasks VALUES ('t_owner', 'Owner: add Apple Team ID', 'triage', 'ferro', 99, 'Manual.', 1, 1, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_op', 'Operator: clean live catalog', 'triage', 'ferro', 98, 'Manual.', 2, 2, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_holdb', 'Ferro Web backend', 'triage', 'ferro', 97, '<!-- hermes-hold --> wait', 3, 3, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_holdc', 'Server hardening', 'triage', 'ferro', 96, 'Server.', 4, 4, NULL, 0, NULL);
        INSERT INTO task_comments VALUES ('t_holdc', 'HOLD before removing WIP draft status');
        INSERT INTO tasks VALUES ('t_good', 'Implement workout chart export', 'triage', 'ferro', 80, 'Code task.', 5, 5, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_blkpr', 'Fix blocked PR work', 'blocked', 'ferro', 90, 'Tracks PR #75', 6, 6, NULL, 1, 'needs_input');
        """
    )
    conn.commit()
    conn.close()

    woke, out = tpc.evaluate_triage_promote_gate(tpc.PROJECTS["ferro"], paths, dry_run=True, now_ts=1000.0)
    assert woke is True
    assert "t_good" in out
    assert "t_owner" not in out
    assert "t_op" not in out
    assert "t_holdb" not in out
    assert "t_holdc" not in out
    assert "Blocked cards with open PRs" in out
    assert "t_blkpr" in out


def test_live_queued_todo_chain_counts_toward_cap_while_blocked_todo_does_not(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path, "ferro")
    db_path = _init_board_db(paths.state_root, "ferro")
    _write_main_health(paths.state_root, "pperanich/ferro", "green")

    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        INSERT INTO tasks VALUES ('t_sched', 'Active PR #84', 'scheduled', 'ferro', 65, '', 1, 1, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_q1', 'Queued PR #80', 'todo', 'ferro', 72, '', 2, 2, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_q2', 'Queued PR #76', 'todo', 'ferro', 88, '', 3, 3, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_ops_q', 'Ops followup', 'todo', 'ops', 10, '', 4, 4, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_blk', 'Parked ops card', 'blocked', 'ops', 100, '', 5, 5, NULL, 1, 'needs_input');
        INSERT INTO tasks VALUES ('t_parked_todo', 'Waiting on blocked card', 'todo', 'ferro', 90, '', 6, 6, NULL, 0, NULL);
        INSERT INTO tasks VALUES ('t_triage', 'New feature work', 'triage', 'ferro', 80, 'Code task.', 7, 7, NULL, 0, NULL);
        INSERT INTO task_links VALUES ('t_sched', 't_q1');
        INSERT INTO task_links VALUES ('t_q1', 't_q2');
        INSERT INTO task_links VALUES ('t_q2', 't_ops_q');
        INSERT INTO task_links VALUES ('t_blk', 't_parked_todo');
        """
    )
    conn.commit()
    conn.close()

    project = tpc.PROJECTS["ferro"]

    # 1 active (t_sched) + 2 live-queued ferro todo cards (t_q1, t_q2) = 3 >= 2 -> stay quiet!
    woke, out = tpc.evaluate_triage_promote_gate(project, paths, dry_run=True, now_ts=1000.0)
    assert woke is False and json.loads(out) == {"wakeAgent": False}

    # Once t_sched, t_q1, t_q2 are all done, only t_parked_todo (waiting on blocked t_blk) remains -> wakes!
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE tasks SET status = 'done' WHERE id IN ('t_sched', 't_q1', 't_q2')")
    conn.commit()
    conn.close()

    woke2, out2 = tpc.evaluate_triage_promote_gate(project, paths, dry_run=True, now_ts=1000.0)
    assert woke2 is True
    assert "slots_open = 2" in out2
    assert "t_triage" in out2


def test_open_non_draft_pr_wip_cap_blocks_promotion_and_caps_slots(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path, "ferro")
    db_path = _init_board_db(paths.state_root, "ferro")
    health_path = paths.state_root / "state" / "gitea-main-health.json"

    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO tasks VALUES ('t_new1', 'Fresh triage item', 'triage', 'ferro', 90, 'Build X', 1, 1, NULL, 0, NULL)"
    )
    conn.commit()
    conn.close()

    project = tpc.PROJECTS["ferro"]

    # 2 open non-draft PRs with 0 active Kanban cards -> still suppresses promotion (WIP cap).
    health_path.write_text(
        json.dumps(
            {
                "repos": {
                    "pperanich/ferro": {
                        "state": "green",
                        "open_non_draft_pr_count": 2,
                        "open_non_draft_prs": [
                            {"number": 78, "title": "fix(coach): bugs", "branch": "fix/coach"},
                            {"number": 89, "title": "feat(web): calendar", "branch": "feat/web"},
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    woke_full, out_full = tpc.evaluate_triage_promote_gate(project, paths, dry_run=True, now_ts=1000.0)
    assert woke_full is False and json.loads(out_full) == {"wakeAgent": False}

    # 1 open non-draft PR with 0 active Kanban cards -> wakes with slots_open = 1 and lists the open PR.
    health_path.write_text(
        json.dumps(
            {
                "repos": {
                    "pperanich/ferro": {
                        "state": "green",
                        "open_non_draft_pr_count": 1,
                        "open_non_draft_prs": [
                            {"number": 78, "title": "fix(coach): bugs", "branch": "fix/coach"},
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    woke_one, out_one = tpc.evaluate_triage_promote_gate(project, paths, dry_run=True, now_ts=1000.0)
    assert woke_one is True
    assert "slots_open = 1" in out_one
    assert "Open non-draft PRs (1 / 2)" in out_one
    assert "PR #78" in out_one
