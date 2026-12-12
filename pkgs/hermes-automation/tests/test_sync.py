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
    assert len(catalog.jobs) == 17
    assert len(catalog.webhooks) == 6
    assert {w.name for w in catalog.webhooks} == {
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
    assert "17 managed cron jobs, 6 webhook routes" in capsys.readouterr().out

    assert sync_cli.main(["list", "--profile", "critic"]) == 0
    out = capsys.readouterr().out
    assert "critic/gitea-pr-critic" in out
    assert "ops/gitea-ci-watch" not in out
