"""CLI entrypoint for hermes-webhook-relay (NixOS bridges and host probes)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from hermes_automation.relay.alertmanager import run_alertmanager_bridge
from hermes_automation.relay.backup_audit import run_backup_audit
from hermes_automation.relay.boot_verify import run_boot_verify
from hermes_automation.relay.gitea import (
    DEFAULT_DEBOUNCE_SECONDS,
    DEFAULT_MAX_COMMENT_CHARS,
    DEFAULT_MAX_WAIT_SECONDS,
    DEFAULT_MIN_INTERVAL_SECONDS,
    run_gitea_bridge,
)
from hermes_automation.relay.glitchtip import run_glitchtip_watch
from hermes_automation.relay.mail import run_mail_bridge
from hermes_automation.relay.paperless import MAX_PAPERLESS_CONTENT_CHARS, run_paperless_digest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hermes-webhook-relay",
        description="Signed HTTP/SMTP webhook bridges and host-side probes for Hermes.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    am = sub.add_parser("alertmanager-bridge", help="Run loopback Alertmanager HTTP -> HMAC bridge.")
    am.add_argument("--listen", default="127.0.0.1:9097")
    am.add_argument("--target-url", required=True)
    am.add_argument("--secret-file", required=True)

    gb = sub.add_parser(
        "gitea-bridge",
        help="Run loopback Gitea HTTP webhook filter, coalescer, and HMAC-V2 bridge.",
    )
    gb.add_argument("--listen", default="127.0.0.1:9098")
    gb.add_argument("--target-url", required=True)
    gb.add_argument("--secret-file", required=True)
    gb.add_argument("--debounce-seconds", type=float, default=DEFAULT_DEBOUNCE_SECONDS)
    gb.add_argument("--max-wait-seconds", type=float, default=DEFAULT_MAX_WAIT_SECONDS)
    gb.add_argument("--min-interval-seconds", type=float, default=DEFAULT_MIN_INTERVAL_SECONDS)
    gb.add_argument("--max-comment-chars", type=int, default=DEFAULT_MAX_COMMENT_CHARS)

    mb = sub.add_parser("mail-bridge", help="Run SMTP ingress -> HMAC webhook bridge for Stalwart.")
    mb.add_argument("--listen", action="append", default=[])
    mb.add_argument("--target-url", required=True)
    mb.add_argument("--secret-file", required=True)

    pd = sub.add_parser("paperless-digest", help="Forward newly scanned Paperless documents to Hermes.")
    pd.add_argument("--paperless-url", default="http://127.0.0.1:28981")
    pd.add_argument("--host-header", default="")
    pd.add_argument("--token-file", required=True)
    pd.add_argument("--target-url", required=True)
    pd.add_argument("--secret-file", required=True)
    pd.add_argument("--state-file", required=True)
    pd.add_argument("--lookback-hours", type=int, default=26)
    pd.add_argument("--max-content-chars", type=int, default=MAX_PAPERLESS_CONTENT_CHARS)
    pd.add_argument("--heartbeat-days", type=int, default=30)
    pd.add_argument("--send-heartbeat", action="store_true")

    gw = sub.add_parser("glitchtip-watch", help="Forward new or spiking GlitchTip issues to Hermes.")
    gw.add_argument("--glitchtip-url", default="http://127.0.0.1:8180")
    gw.add_argument("--host-header", default="")
    gw.add_argument("--org-slug", default="")
    gw.add_argument("--token-file", required=True)
    gw.add_argument("--target-url", required=True)
    gw.add_argument("--secret-file", required=True)
    gw.add_argument("--state-file", required=True)
    gw.add_argument("--heartbeat-days", type=int, default=30)
    gw.add_argument("--send-heartbeat", action="store_true")

    ba = sub.add_parser("backup-audit", help="Audit systemd/launchd backup units, status files, and disk.")
    ba.add_argument("--host-label", required=True)
    ba.add_argument("--platform", choices=("auto", "systemd", "launchd"), default="auto")
    ba.add_argument("--unit", action="append", default=[])
    ba.add_argument("--status-file", action="append", default=[])
    ba.add_argument("--fresh-glob", action="append", default=[])
    ba.add_argument("--disk-path", action="append", default=[])
    ba.add_argument("--max-unit-age-hours", type=float, default=30.0)
    ba.add_argument("--target-url", required=True)
    ba.add_argument("--secret-file", required=True)
    ba.add_argument("--always-send", action="store_true")

    bv = sub.add_parser("boot-verify", help="Verify post-reboot launchd domains, services, and HTTP health.")
    bv.add_argument("--host-label", required=True)
    bv.add_argument("--delay-seconds", type=float, default=90.0)
    bv.add_argument("--retries", type=int, default=3)
    bv.add_argument("--retry-interval", type=float, default=20.0)
    bv.add_argument("--launchd-domain", action="append", default=[])
    bv.add_argument("--launchd-service", action="append", default=[])
    bv.add_argument("--http-url", action="append", default=[])
    bv.add_argument("--output-file", default="")
    bv.add_argument("--target-url", required=True)
    bv.add_argument("--secret-file", required=True)
    bv.add_argument("--always-send", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "alertmanager-bridge":
        return run_alertmanager_bridge(args)
    if args.command == "gitea-bridge":
        return run_gitea_bridge(args)
    if args.command == "mail-bridge":
        return run_mail_bridge(args)
    if args.command == "paperless-digest":
        return run_paperless_digest(args)
    if args.command == "glitchtip-watch":
        return run_glitchtip_watch(args)
    if args.command == "boot-verify":
        return run_boot_verify(args)
    return run_backup_audit(args)


if __name__ == "__main__":
    raise SystemExit(main())
