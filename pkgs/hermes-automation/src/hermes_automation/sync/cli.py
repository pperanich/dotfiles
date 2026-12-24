"""CLI entrypoint for `hermes-automation` (validate, list, sync)."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path

from hermes_automation.approvals_digest import build_approvals_digest, format_approvals_digest
from hermes_automation.config import HermesPaths, env_csv, env_int
from hermes_automation.jobs.redteam_audit_watch import (
    DEFAULT_LOC_THRESHOLD,
    DEFAULT_PR_THRESHOLD,
    DEFAULT_REDTEAM_REPOS,
    run_redteam_check,
)
from hermes_automation.scorecard import collect_hermes_scorecard, format_hermes_scorecard
from hermes_automation.sync.catalog import CatalogValidationError, load_catalog
from hermes_automation.sync.reconciler import SyncError, reconcile


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hermes-automation",
        description="Validate, inspect, and idempotently sync declarative Hermes automations.",
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        default=None,
        help="Path to a custom catalog.toml (defaults to the packaged catalog).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("validate", help="Validate catalog.toml schema, scripts, and webhook bindings.")

    lst = sub.add_parser("list", help="List managed cron jobs and webhook routes from the catalog.")
    lst.add_argument("--profile", default=None, help="Filter by Hermes profile name.")

    syn = sub.add_parser(
        "sync",
        help="Diff or reconcile managed cron jobs and webhook routes against live Hermes state.",
    )
    syn.add_argument(
        "--apply",
        action="store_true",
        help="Apply changes via the Hermes CLI (default is read-only dry-run).",
    )
    syn.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned changes without modifying Hermes state (default).",
    )
    syn.add_argument("--profile", default=None, help="Limit reconciliation to one profile.")
    syn.add_argument(
        "--state-root",
        type=Path,
        default=None,
        help="Override Hermes root state dir (defaults to resolved HERMES_STATE_ROOT/HERMES_HOME).",
    )
    syn.add_argument("--hermes-bin", default="hermes", help="Path to the hermes CLI binary.")
    syn.add_argument(
        "--secrets-dir",
        type=Path,
        default=None,
        help="Directory containing per-route webhook secret files (<route-name>) for new routes.",
    )
    syn.add_argument(
        "--allow-random-secrets",
        action="store_true",
        help="Allow Hermes to auto-generate random HMAC secrets for missing webhook routes.",
    )
    syn.add_argument(
        "--verbose",
        action="store_true",
        help="Show unchanged items and redacted commands.",
    )

    ad = sub.add_parser(
        "approvals-digest",
        help="Show a deduplicated summary of pending memory/skill approvals and Silver wiki reviews.",
    )
    ad.add_argument("--profile", default=None, help="Filter pending approvals to one profile.")
    ad.add_argument("--state-root", type=Path, default=None, help="Override Hermes root state dir.")
    ad.add_argument("--wiki-dir", type=Path, default=None, help="Override Hermes wiki dir.")
    ad.add_argument("--json", action="store_true", help="Emit JSON output instead of Markdown.")
    ad.add_argument("--no-wiki", action="store_true", help="Skip scanning wiki/review/.")

    rt = sub.add_parser(
        "redteam-check",
        help="Check merged PR and LOC watermarks and open ready deep architectural review cards.",
    )
    rt.add_argument("--dry-run", action="store_true", help="Report triggers without creating cards.")
    rt.add_argument("--state-root", type=Path, default=None, help="Override Hermes root state dir.")
    rt.add_argument(
        "--pr-threshold",
        type=int,
        default=None,
        help=f"Merged PR threshold since last review (default {DEFAULT_PR_THRESHOLD}).",
    )
    rt.add_argument(
        "--loc-threshold",
        type=int,
        default=None,
        help=f"Changed LOC threshold since last review (default {DEFAULT_LOC_THRESHOLD}).",
    )
    rt.add_argument("--repos", default=None, help="Comma-separated owner/repo list.")

    sc = sub.add_parser(
        "scorecard",
        help="Print the zero-token Weekly Hermes Self-Scorecard.",
    )
    sc.add_argument("--days", type=int, default=7, help="Lookback window in days (default 7).")
    sc.add_argument("--state-root", type=Path, default=None, help="Override Hermes root state dir.")
    sc.add_argument("--user-home", type=Path, default=None, help="Override Hermes user home dir.")
    sc.add_argument("--json", action="store_true", help="Emit JSON output instead of Markdown.")
    return parser


def _cmd_validate(catalog_path: Path | None) -> int:
    catalog = load_catalog(catalog_path)
    print(f"OK: {len(catalog.jobs)} managed cron jobs, {len(catalog.webhooks)} webhook routes.")
    return 0


def _cmd_list(catalog_path: Path | None, profile: str | None) -> int:
    catalog = load_catalog(catalog_path)
    jobs = [j for j in catalog.jobs if profile is None or j.profile == profile]
    hooks = [w for w in catalog.webhooks if profile is None or w.profile == profile]

    print(f"Managed cron jobs ({len(jobs)}):")
    for job in jobs:
        mode = "no-agent" if job.no_agent else ("monitor" if job.monitor_script else "agent")
        src = job.script or job.monitor_script or "-"
        extras: list[str] = []
        if job.reasoning_effort:
            extras.append(f"effort={job.reasoning_effort}")
        if not job.enabled:
            extras.append("[paused]")
        suffix = ("  " + "  ".join(extras)) if extras else ""
        print(f"  - {job.profile}/{job.name}  [{job.schedule}]  mode={mode}  script={src}{suffix}")

    print(f"\nManaged webhook routes ({len(hooks)}):")
    for hook in hooks:
        print(
            f"  - /p/{hook.profile}/webhooks/{hook.name}  "
            f"sig={hook.signature}  job={hook.profile}/{hook.cron_job}"
        )
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    if args.apply and args.dry_run:
        sys.stderr.write("error: --apply and --dry-run are mutually exclusive\n")
        return 2

    catalog = load_catalog(args.catalog)
    state_root = args.state_root or HermesPaths.from_env().state_root
    actions, unmanaged = reconcile(
        catalog,
        state_root,
        apply=args.apply,
        profile_filter=args.profile,
        hermes_bin=args.hermes_bin,
        secrets_dir=args.secrets_dir,
        allow_random_secrets=args.allow_random_secrets,
    )

    counts = {"create": 0, "update": 0, "ok": 0, "error": 0}
    for action in actions:
        counts[action.operation] = counts.get(action.operation, 0) + 1
        if action.operation == "ok" and not args.verbose:
            continue
        tag = action.operation.upper()
        print(f"[{tag}] {action.kind} {action.target}")
        for change in action.changes:
            print(f"  - {change}")
        if action.detail:
            print(f"  ! {action.detail}")
        if args.verbose:
            for cmd in action.all_display_commands:
                print("  $ " + " ".join(shlex.quote(part) for part in cmd))

    if unmanaged:
        print(f"\nUnmanaged (left untouched): {', '.join(unmanaged)}")

    mode = "Applied" if args.apply else "Dry-run"
    print(
        f"\n{mode}: {counts['create']} create, {counts['update']} update, "
        f"{counts['ok']} unchanged, {counts['error']} error(s)."
    )
    if not args.apply and (counts["create"] or counts["update"]):
        print("Re-run with --apply to reconcile.")
    return 1 if counts["error"] > 0 else 0


def _cmd_approvals_digest(args: argparse.Namespace) -> int:
    paths = HermesPaths.from_env()
    state_root = args.state_root or paths.state_root
    wiki_dir = None if args.no_wiki else (args.wiki_dir or paths.wiki_dir)
    data = build_approvals_digest(
        state_root,
        wiki_dir,
        profile=args.profile,
        include_wiki=not args.no_wiki,
    )
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(format_approvals_digest(data, silent_when_empty=False))
    return 0


def _cmd_redteam_check(args: argparse.Namespace) -> int:
    paths = HermesPaths.from_env()
    repos = (
        [r.strip() for r in args.repos.split(",") if r.strip()]
        if args.repos
        else env_csv("HERMES_REDTEAM_REPOS", DEFAULT_REDTEAM_REPOS)
    )
    out = run_redteam_check(
        repos=repos,
        state_path=paths.state_file("redteam-audit-watch.json"),
        state_root=args.state_root or paths.state_root,
        pr_threshold=args.pr_threshold
        if args.pr_threshold is not None
        else env_int("HERMES_REDTEAM_PR_THRESHOLD", DEFAULT_PR_THRESHOLD),
        loc_threshold=args.loc_threshold
        if args.loc_threshold is not None
        else env_int("HERMES_REDTEAM_LOC_THRESHOLD", DEFAULT_LOC_THRESHOLD),
        dry_run=args.dry_run,
    )
    if out:
        print(out)
    else:
        print("No repositories crossed architectural review thresholds.")
    return 0


def _cmd_scorecard(args: argparse.Namespace) -> int:
    paths = HermesPaths.from_env()
    data = collect_hermes_scorecard(
        args.state_root or paths.state_root,
        args.user_home or paths.user_home,
        days=args.days,
    )
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print(format_hermes_scorecard(data))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "validate":
            return _cmd_validate(args.catalog)
        if args.command == "list":
            return _cmd_list(args.catalog, args.profile)
        if args.command == "approvals-digest":
            return _cmd_approvals_digest(args)
        if args.command == "redteam-check":
            return _cmd_redteam_check(args)
        if args.command == "scorecard":
            return _cmd_scorecard(args)
        return _cmd_sync(args)
    except (CatalogValidationError, SyncError, OSError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
