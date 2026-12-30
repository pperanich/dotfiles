"""Unit tests for the declarative Hermes automation catalog and sync reconciler."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from hermes_automation.sync import catalog as cat_mod
from hermes_automation.sync import cli as sync_cli
from hermes_automation.sync import reconciler


def test_packaged_catalog_loads_and_validates() -> None:
    catalog = cat_mod.load_catalog()
    assert len(catalog.jobs) == 30
    assert len(catalog.webhooks) == 6
    by_key = {j.key: j for j in catalog.jobs}
    assert by_key[("critic", "gitea-pr-critic")].enabled is False
    assert by_key[("critic", "gitea-pr-critic")].paused_reason is not None
    assert by_key[("ops", "gitea-ci-watch")].no_agent is True
    assert by_key[("ops", "gitea-ci-watch")].schedule == "*/5 * * * *"
    assert by_key[("ops", "fleet-recovery-watch")].no_agent is True
    assert by_key[("ops", "fleet-recovery-watch")].schedule == "*/10 * * * *"
    assert by_key[("ops", "fleet-recovery-watch")].script == "fleet-recovery-watch.py"
    assert by_key[("ops", "fleet-throughput-digest")].no_agent is True
    assert by_key[("ops", "fleet-throughput-digest")].schedule == "0 20 * * *"
    assert by_key[("ops", "fleet-throughput-digest")].script == "fleet-throughput-digest.py"
    assert by_key[("ops", "approvals-weekly-digest")].no_agent is True
    assert by_key[("ops", "approvals-weekly-digest")].script == "approvals-digest.py"
    assert by_key[("ops", "redteam-audit-watch")].no_agent is True
    assert by_key[("ops", "redteam-audit-watch")].script == "redteam-audit-watch.py"
    assert by_key[("ops", "redteam-audit-watch")].schedule == "15 */6 * * *"
    assert by_key[("ops", "redteam-audit-watch")].deliver == "local"
    assert "heartbeat=true" in by_key[("feedme", "glitchtip-triage")].prompt
    assert "heartbeat=true" in by_key[("personal", "paperless-action-digest")].prompt
    assert "boot_verify" in by_key[("ops", "backup-audit-triage")].prompt
    assert "Self-Scorecard" in by_key[("ops", "gitea-weekly-digest")].prompt
    assert "session_search" in by_key[("gardener", "wiki-garden")].prompt
    assert by_key[("personal", "gmail-hermes-triage")].reasoning_effort == "low"
    assert by_key[("personal", "gmail-hermes-triage")].schedule == "0 7-22 * * *"
    assert by_key[("personal", "gmail-hermes-triage")].enabled is False
    assert by_key[("personal", "gmail-hermes-triage")].paused_reason is not None
    assert by_key[("personal", "dot-proactive-scan")].schedule == "15 9,14,19 * * *"
    assert by_key[("personal", "dot-proactive-scan")].script == "dot-context.py"
    assert by_key[("personal", "dot-proactive-scan")].reasoning_effort == "medium"
    assert "pperanich+hermes@gmail.com" in by_key[("personal", "dot-proactive-scan")].prompt
    assert "pperanich+hermes@gmail.com" in by_key[("personal", "morning-briefing")].prompt
    for job in catalog.jobs:
        if not job.no_agent:
            assert job.deliver == "inbox", f"{job.profile}/{job.name} should deliver to inbox"
    expected_market = {
        "golfcoach": "0 9 * * 1",
        "ferro": "0 9 * * 2",
        "feedme": "0 9 * * 3",
        "brightframe": "0 9 * * 4",
        "passage": "0 9 * * 5",
    }
    for proj, sched in expected_market.items():
        job = by_key[(proj, f"market-research-{proj}")]
        assert job.schedule == sched
        assert job.deliver == "inbox"
        assert job.workdir == "/Users/hermes/wiki"
        assert job.script == "market-research-context.py"
        assert job.continuity is True
        assert f"/Users/hermes/wiki/market/{proj}/" in job.prompt
        assert "[SILENT]" in job.prompt
        assert "\u2014" not in job.prompt
    for prof, repo_dir in (
        ("ferro", "/Users/hermes/repos/ferro"),
        ("feedme", "/Users/hermes/repos/feed-me"),
        ("golfcoach", "/Users/hermes/repos/golf-swing-coach"),
    ):
        job = by_key[(prof, "triage-promote")]
        assert job.schedule == "*/15 * * * *"
        assert job.deliver == "inbox"
        assert job.script == "triage-promote-context.py"
        assert job.continuity is True
        assert job.workdir == repo_dir
        assert job.reasoning_effort == "medium"
        assert "kanban_promote_triage" in job.prompt
        assert "[SILENT]" in job.prompt
        assert "\u2014" not in job.prompt
    assert ("brightframe", "triage-promote") not in by_key
    assert ("passage", "triage-promote") not in by_key
    hooks_by_name = {w.name: w for w in catalog.webhooks}
    assert hooks_by_name["gitea"].signature == "generic"
    assert set(hooks_by_name) == {
        "gitea",
        "alertmanager",
        "mail",
        "glitchtip",
        "paperless",
        "backup-audit",
    }


def test_catalog_validation_rejects_broken_references() -> None:
    bad_toml = """
    [[jobs]]
    profile = "ops"
    name = "bad-job"
    schedule = "*/5 * * * *"
    deliver = "bot-chat:ops"
    no_agent = true
    """
    with pytest.raises(cat_mod.CatalogValidationError, match="no_agent=true requires script"):
        cat_mod.parse_catalog_toml(bad_toml)

    bad_no_agent_inbox = """
    [[jobs]]
    profile = "ops"
    name = "bad-inbox"
    schedule = "*/5 * * * *"
    deliver = "inbox"
    script = "gitea-ci-watch.py"
    no_agent = true
    """
    with pytest.raises(cat_mod.CatalogValidationError, match="no_agent=true cannot use deliver='inbox'"):
        cat_mod.parse_catalog_toml(bad_no_agent_inbox)

    bad_hook = """
    [[jobs]]
    profile = "ops"
    name = "real-job"
    schedule = "0 0 1 1 *"
    deliver = "bot-chat:ops"

    [[webhooks]]
    name = "hook"
    profile = "ops"
    cron_job = "missing-job"
    signature = "generic"
    description = "x"
    prompt = "y"
    """
    with pytest.raises(cat_mod.CatalogValidationError, match="references unknown job"):
        cat_mod.parse_catalog_toml(bad_hook)


def test_reconcile_idempotent_update_and_preserves_unmanaged(tmp_path: Path) -> None:
    spec_toml = """
    [defaults]
    timezone = "America/New_York"

    [[jobs]]
    profile = "ops"
    name = "gitea-ci-watch"
    schedule = "*/15 * * * *"
    deliver = "bot-chat:ops"
    script = "gitea-ci-watch.py"
    no_agent = true
    prompt = ""

    [[jobs]]
    profile = "ops"
    name = "backup-audit-triage"
    schedule = "0 0 1 1 *"
    deliver = "bot-chat:ops"
    continuity = true
    prompt = "Triage backup audit."

    [[webhooks]]
    name = "backup-audit"
    profile = "ops"
    cron_job = "backup-audit-triage"
    signature = "generic"
    deliver = "log"
    description = "Weekly backup audit"
    prompt = "Audit {host}"
    """
    catalog = cat_mod.parse_catalog_toml(spec_toml)

    jobs_file = tmp_path / "profiles" / "ops" / "cron" / "jobs.json"
    jobs_file.parent.mkdir(parents=True)
    jobs_file.write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "id": "job-ci",
                        "name": "gitea-ci-watch",
                        "schedule": {"expr": "*/15 * * * *"},
                        "timezone": None,
                        "deliver": "bot-chat:ops",
                        "script": "gitea-ci-watch.py",
                        "no_agent": True,
                        "prompt": "",
                    },
                    {
                        "id": "job-backup",
                        "name": "backup-audit-triage",
                        "schedule": {"expr": "0 0 1 1 *"},
                        "timezone": "America/New_York",
                        "deliver": "bot-chat:ops",
                        "context_from": ["self"],
                        "prompt": "Triage backup audit.",
                    },
                    {
                        "id": "job-adhoc",
                        "name": "my-one-off-reminder",
                        "schedule": {"expr": "0 9 * * *"},
                        "deliver": "bot-chat:ops",
                        "prompt": "Keep me!",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    hooks_file = tmp_path / "webhook_subscriptions.json"
    hooks_file.write_text(
        json.dumps(
            {
                "backup-audit": {
                    "profile": "ops",
                    "signature": "generic",
                    "deliver": "log",
                    "description": "Old description",
                    "prompt": "Audit {host}",
                    "cron_job": "job-backup",
                    "secret": "keep-existing-secret",
                    "events": [],
                    "skills": [],
                }
            }
        ),
        encoding="utf-8",
    )

    executed: list[list[str]] = []

    def fake_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        executed.append(list(cmd))
        return subprocess.CompletedProcess(list(cmd), 0, stdout="ok", stderr="")

    # Dry-run executes nothing, flags timezone drift + webhook description drift, lists unmanaged job.
    actions, unmanaged = reconciler.reconcile(catalog, tmp_path, apply=False, runner=fake_runner)
    assert executed == []
    assert unmanaged == ["job ops/my-one-off-reminder"]
    by_target = {a.target: a for a in actions}
    assert by_target["ops/gitea-ci-watch"].operation == "update"
    assert by_target["ops/backup-audit-triage"].operation == "ok"
    hook_act = by_target["backup-audit -> ops/backup-audit-triage"]
    assert hook_act.operation == "update"
    # Existing secret and --route-profile are NOT passed on same-profile metadata edit.
    assert "--secret" not in hook_act.command
    assert "--route-profile" not in hook_act.command

    # Apply runs only the 2 drifted commands.
    reconciler.reconcile(catalog, tmp_path, apply=True, runner=fake_runner)
    assert len(executed) == 2
    assert executed[0][:5] == ["hermes", "-p", "ops", "cron", "edit"]
    assert "--timezone" in executed[0]
    assert executed[1][:4] == ["hermes", "webhook", "subscribe", "backup-audit"]


def test_new_webhook_requires_secret_and_redacts_display_command(tmp_path: Path) -> None:
    spec_toml = """
    [[jobs]]
    profile = "ops"
    name = "backup-audit-triage"
    schedule = "0 0 1 1 *"
    deliver = "bot-chat:ops"
    prompt = "Triage."

    [[webhooks]]
    name = "backup-audit"
    profile = "ops"
    cron_job = "backup-audit-triage"
    signature = "generic"
    description = "Audit"
    prompt = "{__raw__}"
    sops_key = '["hermes-webhooks"]["backup-audit-secret"]'
    """
    catalog = cat_mod.parse_catalog_toml(spec_toml)
    jobs_file = tmp_path / "profiles" / "ops" / "cron" / "jobs.json"
    jobs_file.parent.mkdir(parents=True)
    jobs_file.write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "id": "job-1",
                        "name": "backup-audit-triage",
                        "schedule": {"expr": "0 0 1 1 *"},
                        "deliver": "bot-chat:ops",
                        "prompt": "Triage.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    # Without secret -> error (refuses to silently invent random secret).
    actions, _ = reconciler.reconcile(catalog, tmp_path, apply=False, env={})
    hook_act = [a for a in actions if a.kind == "webhook"][0]
    assert hook_act.operation == "error"
    assert "HERMES_WEBHOOK_SECRET_BACKUP_AUDIT" in hook_act.detail

    # With secret in secrets_dir -> creates with real secret in command, redacted in display_command.
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "backup-audit").write_text("super-secret-value\n", encoding="utf-8")
    actions2, _ = reconciler.reconcile(catalog, tmp_path, apply=False, secrets_dir=secrets_dir, env={})
    hook_act2 = [a for a in actions2 if a.kind == "webhook"][0]
    assert hook_act2.operation == "create"
    assert "super-secret-value" in hook_act2.command
    assert "super-secret-value" not in hook_act2.display_command
    assert "<REDACTED>" in hook_act2.display_command


def test_sync_cli_validate_and_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert sync_cli.main(["validate"]) == 0
    assert "30 managed cron jobs, 6 webhook routes" in capsys.readouterr().out

    assert sync_cli.main(["list", "--profile", "critic"]) == 0
    out = capsys.readouterr().out
    assert "critic/gitea-pr-critic" in out
    assert "[paused]" in out
    assert "ops/gitea-ci-watch" not in out


def test_catalog_validates_reasoning_effort_and_paused_reason() -> None:
    bad_effort = """
    [[jobs]]
    profile = "personal"
    name = "triage"
    schedule = "0 9 * * *"
    deliver = "bot-chat:personal"
    reasoning_effort = "turbo"
    """
    with pytest.raises(cat_mod.CatalogValidationError, match="invalid reasoning_effort"):
        cat_mod.parse_catalog_toml(bad_effort)

    bad_pause = """
    [[jobs]]
    profile = "critic"
    name = "gitea-pr-critic"
    schedule = "*/5 * * * *"
    deliver = "bot-chat:critic"
    paused_reason = "should require enabled=false"
    """
    with pytest.raises(cat_mod.CatalogValidationError, match="paused_reason requires enabled=false"):
        cat_mod.parse_catalog_toml(bad_pause)


def test_reconcile_paused_state_and_reasoning_effort(tmp_path: Path) -> None:
    spec_toml = """
    [defaults]
    timezone = "America/New_York"

    [[jobs]]
    profile = "critic"
    name = "gitea-pr-critic"
    schedule = "*/5 * * * *"
    deliver = "bot-chat:critic"
    script = "gitea-pr-critic.py"
    no_agent = true
    enabled = false
    paused_reason = "Conserve usage"
    prompt = "Critic"

    [[jobs]]
    profile = "personal"
    name = "gmail-triage"
    schedule = "0 7-22 * * *"
    deliver = "bot-chat:personal"
    reasoning_effort = "low"
    prompt = "Fast path."
    """
    catalog = cat_mod.parse_catalog_toml(spec_toml)

    # Missing live jobs: create passes --paused, --paused-reason, and --reasoning-effort.
    actions_create, _ = reconciler.reconcile(catalog, tmp_path, apply=False)
    by_target = {a.target: a for a in actions_create}
    critic_cmd = by_target["critic/gitea-pr-critic"].command
    assert "--paused" in critic_cmd
    assert "--paused-reason" in critic_cmd
    assert "Conserve usage" in critic_cmd
    gmail_cmd = by_target["personal/gmail-triage"].command
    assert "--reasoning-effort" in gmail_cmd
    assert "low" in gmail_cmd

    # Existing live jobs: simultaneous field drift + enabled True -> False emits edit then pause.
    critic_jobs = tmp_path / "profiles" / "critic" / "cron" / "jobs.json"
    critic_jobs.parent.mkdir(parents=True)
    critic_jobs.write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "id": "job-critic",
                        "name": "gitea-pr-critic",
                        "schedule": {"expr": "*/5 * * * *"},
                        "timezone": "America/New_York",
                        "deliver": "bot-chat:critic",
                        "script": "gitea-pr-critic.py",
                        "no_agent": True,
                        "enabled": True,
                        "state": "scheduled",
                        "prompt": "Old prompt",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    personal_jobs = tmp_path / "profiles" / "personal" / "cron" / "jobs.json"
    personal_jobs.parent.mkdir(parents=True)
    personal_jobs.write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "id": "job-gmail",
                        "name": "gmail-triage",
                        "schedule": {"expr": "*/30 * * * *"},
                        "timezone": "America/New_York",
                        "deliver": "bot-chat:personal",
                        "enabled": True,
                        "state": "scheduled",
                        "prompt": "Fast path.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    executed: list[list[str]] = []

    def fake_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        executed.append(list(cmd))
        return subprocess.CompletedProcess(list(cmd), 0, stdout="ok", stderr="")

    actions_upd, _ = reconciler.reconcile(catalog, tmp_path, apply=True, runner=fake_runner)
    by_upd = {a.target: a for a in actions_upd}
    assert len(by_upd["critic/gitea-pr-critic"].all_commands) == 2
    assert executed[0][:6] == ["hermes", "-p", "critic", "cron", "edit", "job-critic"]
    assert executed[1] == ["hermes", "-p", "critic", "cron", "pause", "job-critic"]
    assert executed[2][:6] == ["hermes", "-p", "personal", "cron", "edit", "job-gmail"]
    assert "--reasoning-effort" in executed[2]

    # Once live critic is paused and prompt matches, reconciliation is idempotent (ok).
    critic_jobs.write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "id": "job-critic",
                        "name": "gitea-pr-critic",
                        "schedule": {"expr": "*/5 * * * *"},
                        "timezone": "America/New_York",
                        "deliver": "bot-chat:critic",
                        "script": "gitea-pr-critic.py",
                        "no_agent": True,
                        "enabled": False,
                        "state": "paused",
                        "prompt": "Critic",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    actions_ok, _ = reconciler.reconcile(catalog, tmp_path, apply=False)
    assert {a.target: a.operation for a in actions_ok}["critic/gitea-pr-critic"] == "ok"

    # Re-enabling a paused job emits cron resume.
    resumed_catalog = cat_mod.parse_catalog_toml(
        """
        [defaults]
        timezone = "America/New_York"

        [[jobs]]
        profile = "critic"
        name = "gitea-pr-critic"
        schedule = "*/5 * * * *"
        deliver = "bot-chat:critic"
        script = "gitea-pr-critic.py"
        no_agent = true
        enabled = true
        prompt = "Critic"
        """
    )
    actions_res, _ = reconciler.reconcile(resumed_catalog, tmp_path, apply=False)
    assert actions_res[0].operation == "update"
    assert actions_res[0].all_commands == (("hermes", "-p", "critic", "cron", "resume", "job-critic"),)


def test_sync_cli_scorecard_and_redteam_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home_dir = tmp_path / "home"
    state_root = home_dir / ".hermes"
    state_root.mkdir(parents=True)
    assert (
        sync_cli.main(["scorecard", "--state-root", str(state_root), "--user-home", str(home_dir), "--json"])
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["days"] == 7
    assert "kanban" in payload
