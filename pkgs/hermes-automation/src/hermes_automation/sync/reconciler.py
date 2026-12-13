"""Idempotent reconciler syncing catalog.toml to live Hermes cron jobs and webhooks."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hermes_automation.sync.catalog import AutomationCatalog, CronJobSpec, WebhookSpec

CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


class SyncError(RuntimeError):
    """Raised when a Hermes CLI reconciliation command fails or lacks a required secret."""


@dataclass(frozen=True, slots=True)
class SyncAction:
    kind: str  # "job" | "webhook"
    target: str
    operation: str  # "create" | "update" | "ok" | "error"
    changes: tuple[str, ...] = ()
    command: tuple[str, ...] = ()
    display_command: tuple[str, ...] = ()
    extra_commands: tuple[tuple[str, ...], ...] = ()
    extra_display_commands: tuple[tuple[str, ...], ...] = ()
    detail: str = ""

    @property
    def all_commands(self) -> tuple[tuple[str, ...], ...]:
        if not self.command:
            return self.extra_commands
        return (self.command, *self.extra_commands)

    @property
    def all_display_commands(self) -> tuple[tuple[str, ...], ...]:
        if not self.display_command:
            return self.extra_display_commands
        return (self.display_command, *self.extra_display_commands)


def _read_profile_jobs(state_root: Path, profile: str) -> list[dict[str, Any]]:
    path = state_root / "profiles" / profile / "cron" / "jobs.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    raw = data.get("jobs", []) if isinstance(data, dict) else data
    return [j for j in raw if isinstance(j, dict)]


def _read_webhooks(state_root: Path) -> dict[str, dict[str, Any]]:
    path = state_root / "webhook_subscriptions.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def _live_schedule_expr(live: dict[str, Any]) -> str:
    sched = live.get("schedule")
    if isinstance(sched, dict) and sched.get("expr"):
        return str(sched["expr"]).strip()
    return str(live.get("schedule_display") or "").strip()


def _live_continuity(live: dict[str, Any]) -> bool:
    ctx = live.get("context_from")
    return isinstance(ctx, list) and "self" in ctx


def _opt_live_str(val: Any) -> str | None:
    if val is None:
        return None
    text = str(val).strip()
    return text or None


def _live_enabled(live: dict[str, Any]) -> bool:
    return bool(live.get("enabled", True)) and str(live.get("state") or "") != "paused"


def _build_cron_create_cmd(hermes_bin: str, spec: CronJobSpec) -> list[str]:
    cmd = [
        hermes_bin,
        "-p",
        spec.profile,
        "cron",
        "create",
        spec.schedule,
    ]
    if spec.prompt:
        cmd.append(spec.prompt)
    cmd.extend(["--name", spec.name, "--deliver", spec.deliver])
    if spec.timezone:
        cmd.extend(["--timezone", spec.timezone])
    if spec.script:
        cmd.extend(["--script", spec.script])
    if spec.monitor_script:
        cmd.extend(["--monitor-script", spec.monitor_script])
    if spec.no_agent:
        cmd.append("--no-agent")
    if spec.continuity:
        cmd.append("--continuity")
    if spec.workdir:
        cmd.extend(["--workdir", spec.workdir])
    if spec.reasoning_effort:
        cmd.extend(["--reasoning-effort", spec.reasoning_effort])
    if not spec.enabled:
        cmd.append("--paused")
        if spec.paused_reason:
            cmd.extend(["--paused-reason", spec.paused_reason])
    return cmd


def plan_job_action(
    spec: CronJobSpec,
    live: dict[str, Any] | None,
    *,
    hermes_bin: str = "hermes",
) -> SyncAction:
    target = f"{spec.profile}/{spec.name}"
    if live is None:
        cmd = tuple(_build_cron_create_cmd(hermes_bin, spec))
        return SyncAction(
            kind="job",
            target=target,
            operation="create",
            changes=("create missing cron job",),
            command=cmd,
            display_command=cmd,
        )

    job_id = str(live.get("id") or "")
    edit_cmd = [hermes_bin, "-p", spec.profile, "cron", "edit", job_id]
    changes: list[str] = []

    if _live_schedule_expr(live) != spec.schedule:
        changes.append(f"schedule: {_live_schedule_expr(live)!r} -> {spec.schedule!r}")
        edit_cmd.extend(["--schedule", spec.schedule])
    if _opt_live_str(live.get("timezone")) != spec.timezone:
        changes.append(f"timezone: {_opt_live_str(live.get('timezone'))!r} -> {spec.timezone!r}")
        edit_cmd.extend(["--timezone", spec.timezone or ""])
    if str(live.get("deliver") or "") != spec.deliver:
        changes.append(f"deliver: {live.get('deliver')!r} -> {spec.deliver!r}")
        edit_cmd.extend(["--deliver", spec.deliver])
    if _opt_live_str(live.get("script")) != spec.script:
        changes.append(f"script: {_opt_live_str(live.get('script'))!r} -> {spec.script!r}")
        edit_cmd.extend(["--script", spec.script or ""])
    if _opt_live_str(live.get("monitor_script")) != spec.monitor_script:
        changes.append(
            f"monitor_script: {_opt_live_str(live.get('monitor_script'))!r} -> {spec.monitor_script!r}"
        )
        edit_cmd.extend(["--monitor-script", spec.monitor_script or ""])
    if bool(live.get("no_agent", False)) != spec.no_agent:
        changes.append(f"no_agent: {bool(live.get('no_agent', False))} -> {spec.no_agent}")
        edit_cmd.append("--no-agent" if spec.no_agent else "--agent")
    if _live_continuity(live) != spec.continuity:
        changes.append(f"continuity: {_live_continuity(live)} -> {spec.continuity}")
        edit_cmd.append("--continuity" if spec.continuity else "--no-continuity")
    if _opt_live_str(live.get("workdir")) != spec.workdir:
        changes.append(f"workdir: {_opt_live_str(live.get('workdir'))!r} -> {spec.workdir!r}")
        edit_cmd.extend(["--workdir", spec.workdir or ""])
    if _opt_live_str(live.get("reasoning_effort")) != spec.reasoning_effort:
        changes.append(
            f"reasoning_effort: {_opt_live_str(live.get('reasoning_effort'))!r} -> {spec.reasoning_effort!r}"
        )
        edit_cmd.extend(["--reasoning-effort", spec.reasoning_effort or ""])
    if str(live.get("prompt") or "") != spec.prompt:
        changes.append("prompt updated")
        edit_cmd.extend(["--prompt", spec.prompt])

    cmds: list[tuple[str, ...]] = []
    if len(edit_cmd) > 6:
        cmds.append(tuple(edit_cmd))

    live_enabled = _live_enabled(live)
    if live_enabled != spec.enabled:
        reason_note = f" ({spec.paused_reason})" if (not spec.enabled and spec.paused_reason) else ""
        changes.append(f"enabled: {live_enabled} -> {spec.enabled}{reason_note}")
        state_verb = "resume" if spec.enabled else "pause"
        cmds.append((hermes_bin, "-p", spec.profile, "cron", state_verb, job_id))

    if not cmds:
        return SyncAction(kind="job", target=target, operation="ok")
    return SyncAction(
        kind="job",
        target=target,
        operation="update",
        changes=tuple(changes),
        command=cmds[0],
        display_command=cmds[0],
        extra_commands=tuple(cmds[1:]),
        extra_display_commands=tuple(cmds[1:]),
    )


def _resolve_webhook_secret(
    spec: WebhookSpec,
    *,
    secrets_dir: Path | None,
    env: Mapping[str, str],
) -> str | None:
    if secrets_dir is not None:
        candidate = secrets_dir / spec.name
        if candidate.is_file():
            val = candidate.read_text(encoding="utf-8").strip()
            if val:
                return val
    env_val = env.get(spec.secret_env_var, "").strip()
    return env_val or None


def _redact_secret_args(cmd: Sequence[str]) -> tuple[str, ...]:
    redacted: list[str] = []
    skip_next = False
    for token in cmd:
        if skip_next:
            redacted.append("<REDACTED>")
            skip_next = False
            continue
        redacted.append(token)
        if token == "--secret":
            skip_next = True
    return tuple(redacted)


def plan_webhook_action(
    spec: WebhookSpec,
    live: dict[str, Any] | None,
    resolved_job_id: str | None,
    *,
    hermes_bin: str = "hermes",
    secrets_dir: Path | None = None,
    allow_random_secrets: bool = False,
    env: Mapping[str, str] | None = None,
) -> SyncAction:
    source_env = os.environ if env is None else env
    target = f"{spec.name} -> {spec.profile}/{spec.cron_job}"
    if not resolved_job_id:
        return SyncAction(
            kind="webhook",
            target=target,
            operation="error",
            detail=f"target cron job {spec.profile}/{spec.cron_job} has no live job ID yet",
        )

    if live is None:
        secret = _resolve_webhook_secret(spec, secrets_dir=secrets_dir, env=source_env)
        if secret is None and not allow_random_secrets:
            hint = f"set {spec.secret_env_var} or place file in --secrets-dir/{spec.name}"
            if spec.sops_key:
                hint += f" (SOPS key: {spec.sops_key})"
            return SyncAction(
                kind="webhook",
                target=target,
                operation="error",
                detail=f"missing HMAC secret for new webhook route {spec.name!r}; {hint}",
            )
        cmd = [
            hermes_bin,
            "webhook",
            "subscribe",
            spec.name,
            "--route-profile",
            spec.profile,
            "--signature",
            spec.signature,
            "--description",
            spec.description,
            "--prompt",
            spec.prompt,
            "--deliver",
            spec.deliver,
            "--cron-job",
            resolved_job_id,
        ]
        if spec.events:
            cmd.extend(["--events", ",".join(spec.events)])
        if spec.skills:
            cmd.extend(["--skills", ",".join(spec.skills)])
        if secret is not None:
            cmd.extend(["--secret", secret])
        return SyncAction(
            kind="webhook",
            target=target,
            operation="create",
            changes=("create missing webhook route",),
            command=tuple(cmd),
            display_command=_redact_secret_args(cmd),
        )

    changes: list[str] = []
    live_profile = str(live.get("profile") or "default")
    profile_changed = live_profile != spec.profile
    if profile_changed:
        changes.append(f"profile: {live_profile!r} -> {spec.profile!r}")
    if str(live.get("signature") or "generic") != spec.signature:
        changes.append(f"signature: {live.get('signature')!r} -> {spec.signature!r}")
    if str(live.get("description") or "") != spec.description:
        changes.append("description updated")
    if str(live.get("prompt") or "") != spec.prompt:
        changes.append("prompt updated")
    if str(live.get("deliver") or "log") != spec.deliver:
        changes.append(f"deliver: {live.get('deliver')!r} -> {spec.deliver!r}")
    if str(live.get("cron_job") or "") != resolved_job_id:
        changes.append(f"cron_job: {live.get('cron_job')!r} -> {resolved_job_id!r}")
    live_events = tuple(str(e) for e in live.get("events") or [])
    if live_events != spec.events:
        changes.append(f"events: {list(live_events)!r} -> {list(spec.events)!r}")
    live_skills = tuple(str(s) for s in live.get("skills") or [])
    if live_skills != spec.skills:
        changes.append(f"skills: {list(live_skills)!r} -> {list(spec.skills)!r}")

    if not changes:
        return SyncAction(kind="webhook", target=target, operation="ok")

    secret: str | None = None
    if profile_changed:
        secret = _resolve_webhook_secret(spec, secrets_dir=secrets_dir, env=source_env)
        if secret is None and not allow_random_secrets:
            return SyncAction(
                kind="webhook",
                target=target,
                operation="error",
                detail=(
                    f"changing profile on webhook {spec.name!r} rotates its HMAC secret; "
                    f"provide {spec.secret_env_var} or --secrets-dir/{spec.name}"
                ),
            )

    # Omit --secret and --route-profile when profile is unchanged so Hermes preserves the existing secret.
    cmd = [
        hermes_bin,
        "webhook",
        "subscribe",
        spec.name,
        "--signature",
        spec.signature,
        "--description",
        spec.description,
        "--prompt",
        spec.prompt,
        "--deliver",
        spec.deliver,
        "--cron-job",
        resolved_job_id,
    ]
    if profile_changed:
        cmd.extend(["--route-profile", spec.profile])
    if spec.events:
        cmd.extend(["--events", ",".join(spec.events)])
    if spec.skills:
        cmd.extend(["--skills", ",".join(spec.skills)])
    if secret is not None:
        cmd.extend(["--secret", secret])
    return SyncAction(
        kind="webhook",
        target=target,
        operation="update",
        changes=tuple(changes),
        command=tuple(cmd),
        display_command=_redact_secret_args(cmd),
    )


def _default_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=30, check=False)


def reconcile(
    catalog: AutomationCatalog,
    state_root: Path,
    *,
    apply: bool = False,
    profile_filter: str | None = None,
    hermes_bin: str = "hermes",
    secrets_dir: Path | None = None,
    allow_random_secrets: bool = False,
    runner: CommandRunner = _default_runner,
    env: Mapping[str, str] | None = None,
) -> tuple[list[SyncAction], list[str]]:
    """Plan (and optionally apply) catalog changes. Returns ``(actions, unmanaged_items)``."""
    actions: list[SyncAction] = []
    unmanaged: list[str] = []

    jobs = [j for j in catalog.jobs if profile_filter is None or j.profile == profile_filter]
    webhooks = [w for w in catalog.webhooks if profile_filter is None or w.profile == profile_filter]

    profiles = sorted({j.profile for j in jobs} | {w.profile for w in webhooks})
    live_jobs_by_profile: dict[str, dict[str, dict[str, Any]]] = {}
    for prof in profiles:
        by_name: dict[str, dict[str, Any]] = {}
        for job in _read_profile_jobs(state_root, prof):
            name = str(job.get("name") or "")
            if name:
                by_name[name] = job
        live_jobs_by_profile[prof] = by_name

    managed_job_keys = {j.key for j in jobs}
    for prof, by_name in sorted(live_jobs_by_profile.items()):
        for name in sorted(by_name):
            if (prof, name) not in managed_job_keys:
                unmanaged.append(f"job {prof}/{name}")

    for spec in jobs:
        live = live_jobs_by_profile.get(spec.profile, {}).get(spec.name)
        action = plan_job_action(spec, live, hermes_bin=hermes_bin)
        if apply and action.operation in {"create", "update"}:
            for cmd in action.all_commands:
                proc = runner(cmd)
                if proc.returncode != 0:
                    detail = (proc.stderr or proc.stdout).strip()[:400]
                    raise SyncError(f"failed {action.operation} {action.target}: {detail}")
        actions.append(action)

    # Reload live job IDs after apply so newly created jobs can bind webhooks in one pass.
    if apply and any(a.kind == "job" and a.operation == "create" for a in actions):
        for prof in profiles:
            live_jobs_by_profile[prof] = {
                str(j.get("name") or ""): j for j in _read_profile_jobs(state_root, prof) if j.get("name")
            }

    live_webhooks = _read_webhooks(state_root)
    managed_hook_names = {w.name for w in webhooks}
    for name, hook in sorted(live_webhooks.items()):
        hook_prof = str(hook.get("profile") or "default")
        if (profile_filter is None or hook_prof == profile_filter) and name not in managed_hook_names:
            unmanaged.append(f"webhook {name} ({hook_prof})")

    pending_new_jobs = {a.target for a in actions if a.kind == "job" and a.operation == "create"}
    for spec in webhooks:
        live_job = live_jobs_by_profile.get(spec.profile, {}).get(spec.cron_job)
        job_id = str(live_job["id"]) if live_job and live_job.get("id") else None
        if job_id is None and not apply and f"{spec.profile}/{spec.cron_job}" in pending_new_jobs:
            job_id = f"<new:{spec.cron_job}>"
        action = plan_webhook_action(
            spec,
            live_webhooks.get(spec.name),
            job_id,
            hermes_bin=hermes_bin,
            secrets_dir=secrets_dir,
            allow_random_secrets=allow_random_secrets,
            env=env,
        )
        if apply and action.operation == "error":
            raise SyncError(f"{action.target}: {action.detail}")
        if apply and action.operation in {"create", "update"}:
            for cmd in action.all_commands:
                proc = runner(cmd)
                if proc.returncode != 0:
                    detail = (proc.stderr or proc.stdout).strip()[:400]
                    raise SyncError(f"failed {action.operation} {action.target}: {detail}")
        actions.append(action)

    return actions, unmanaged
