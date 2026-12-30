"""Typed loader and validator for the declarative Hermes automation catalog."""

from __future__ import annotations

import importlib.resources
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VALID_SIGNATURES = frozenset({"generic", "github", "gitlab", "linear"})

VALID_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"})

KNOWN_CRON_SCRIPTS = frozenset(
    {
        "approvals-digest.py",
        "dot-context.py",
        "fleet-recovery-watch.py",
        "fleet-throughput-digest.py",
        "gitea-ci-watch.py",
        "gitea-pr-critic.py",
        "gitea-weekly-digest.py",
        "hermes-hygiene-watch.py",
        "market-research-context.py",
        "morning-context.py",
        "public-tls-watch.py",
        "redteam-audit-watch.py",
        "triage-promote-context.py",
        "upstream-releases-check.py",
        "wiki-garden-check.py",
        "worker-disk-watch.py",
    }
)


class CatalogValidationError(ValueError):
    """Raised when catalog.toml contains invalid or inconsistent declarations."""


@dataclass(frozen=True, slots=True)
class CronJobSpec:
    profile: str
    name: str
    schedule: str
    deliver: str
    prompt: str = ""
    timezone: str | None = None
    script: str | None = None
    monitor_script: str | None = None
    no_agent: bool = False
    continuity: bool = False
    workdir: str | None = None
    enabled: bool = True
    paused_reason: str | None = None
    reasoning_effort: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (self.profile, self.name)


@dataclass(frozen=True, slots=True)
class WebhookSpec:
    name: str
    profile: str
    cron_job: str
    signature: str
    description: str
    prompt: str
    deliver: str = "log"
    events: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    sops_key: str = ""

    @property
    def secret_env_var(self) -> str:
        normalized = self.name.upper().replace("-", "_")
        return f"HERMES_WEBHOOK_SECRET_{normalized}"


@dataclass(frozen=True, slots=True)
class AutomationCatalog:
    jobs: tuple[CronJobSpec, ...]
    webhooks: tuple[WebhookSpec, ...]

    def validate(self) -> None:
        errors: list[str] = []
        seen_jobs: set[tuple[str, str]] = set()
        for job in self.jobs:
            if not job.profile.strip() or not job.name.strip():
                errors.append(f"job missing profile or name: {job!r}")
                continue
            if job.key in seen_jobs:
                errors.append(f"duplicate job {job.profile}/{job.name}")
            seen_jobs.add(job.key)
            if not job.schedule.strip():
                errors.append(f"job {job.profile}/{job.name}: schedule is empty")
            if not job.deliver.strip():
                errors.append(f"job {job.profile}/{job.name}: deliver is empty")
            if job.no_agent and not job.script:
                errors.append(f"job {job.profile}/{job.name}: no_agent=true requires script")
            if job.no_agent and any(p.strip().lower() == "inbox" for p in job.deliver.split(",")):
                errors.append(f"job {job.profile}/{job.name}: no_agent=true cannot use deliver='inbox'")
            if job.monitor_script and job.no_agent:
                errors.append(
                    f"job {job.profile}/{job.name}: monitor_script cannot be combined with no_agent"
                )
            if job.monitor_script and job.script:
                errors.append(f"job {job.profile}/{job.name}: cannot set both script and monitor_script")
            if job.script and job.script not in KNOWN_CRON_SCRIPTS:
                errors.append(f"job {job.profile}/{job.name}: unknown script {job.script!r}")
            if job.monitor_script and job.monitor_script not in KNOWN_CRON_SCRIPTS:
                errors.append(f"job {job.profile}/{job.name}: unknown monitor_script {job.monitor_script!r}")
            if job.reasoning_effort is not None and job.reasoning_effort not in VALID_REASONING_EFFORTS:
                errors.append(
                    f"job {job.profile}/{job.name}: invalid reasoning_effort {job.reasoning_effort!r}"
                )
            if job.paused_reason and job.enabled:
                errors.append(f"job {job.profile}/{job.name}: paused_reason requires enabled=false")

        seen_webhooks: set[str] = set()
        for hook in self.webhooks:
            if not hook.name.strip():
                errors.append(f"webhook missing name: {hook!r}")
                continue
            if hook.name in seen_webhooks:
                errors.append(f"duplicate webhook route {hook.name!r}")
            seen_webhooks.add(hook.name)
            if hook.signature not in VALID_SIGNATURES:
                errors.append(f"webhook {hook.name}: invalid signature {hook.signature!r}")
            if (hook.profile, hook.cron_job) not in seen_jobs:
                errors.append(f"webhook {hook.name}: references unknown job {hook.profile}/{hook.cron_job}")

        if errors:
            raise CatalogValidationError("; ".join(errors))


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def parse_catalog_toml(raw_toml: str) -> AutomationCatalog:
    data = tomllib.loads(raw_toml)
    defaults = data.get("defaults") or {}
    default_tz = _opt_str(defaults.get("timezone"))

    jobs: list[CronJobSpec] = []
    for item in data.get("jobs") or []:
        tz = _opt_str(item.get("timezone")) if "timezone" in item else default_tz
        jobs.append(
            CronJobSpec(
                profile=str(item["profile"]).strip(),
                name=str(item["name"]).strip(),
                schedule=str(item["schedule"]).strip(),
                deliver=str(item["deliver"]).strip(),
                prompt=str(item.get("prompt", "")),
                timezone=tz,
                script=_opt_str(item.get("script")),
                monitor_script=_opt_str(item.get("monitor_script")),
                no_agent=bool(item.get("no_agent", False)),
                continuity=bool(item.get("continuity", False)),
                workdir=_opt_str(item.get("workdir")),
                enabled=bool(item.get("enabled", True)),
                paused_reason=_opt_str(item.get("paused_reason")),
                reasoning_effort=_opt_str(item.get("reasoning_effort")),
            )
        )

    webhooks: list[WebhookSpec] = []
    for item in data.get("webhooks") or []:
        webhooks.append(
            WebhookSpec(
                name=str(item["name"]).strip(),
                profile=str(item["profile"]).strip(),
                cron_job=str(item["cron_job"]).strip(),
                signature=str(item.get("signature", "generic")).strip(),
                description=str(item.get("description", "")),
                prompt=str(item.get("prompt", "")),
                deliver=str(item.get("deliver", "log")).strip(),
                events=tuple(str(e).strip() for e in item.get("events") or [] if str(e).strip()),
                skills=tuple(str(s).strip() for s in item.get("skills") or [] if str(s).strip()),
                sops_key=str(item.get("sops_key", "")),
            )
        )

    catalog = AutomationCatalog(jobs=tuple(jobs), webhooks=tuple(webhooks))
    catalog.validate()
    return catalog


def load_catalog(path: Path | None = None) -> AutomationCatalog:
    if path is not None:
        return parse_catalog_toml(path.read_text(encoding="utf-8"))
    raw = importlib.resources.files("hermes_automation").joinpath("catalog.toml").read_text(encoding="utf-8")
    return parse_catalog_toml(raw)
