"""Zero-token pre-run context helper for personal's Dot-style proactive assistant loop."""

from __future__ import annotations

import argparse
import time
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from hermes_automation.config import HermesPaths
from hermes_automation.hermes_store import recent_profile_cron_responses

DEFAULT_TZ = "America/New_York"
DEFAULT_CALENDAR_WINDOW_DAYS = 21
DEFAULT_HISTORY_DAYS = 7


def build_dot_context(
    state_root: Path,
    wiki_dir: Path,
    *,
    profile: str = "personal",
    tz_name: str = DEFAULT_TZ,
    calendar_window_days: int = DEFAULT_CALENDAR_WINDOW_DAYS,
    history_days: float = DEFAULT_HISTORY_DAYS,
    now_ts: float | None = None,
) -> str:
    """Assemble local date bounds and 7-day anti-repeat alert history for personal proactive scans."""
    del wiki_dir
    now = time.time() if now_ts is None else now_ts
    tz = ZoneInfo(tz_name)
    local_now = datetime.fromtimestamp(now, tz=tz)
    start_day = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_day = (start_day + timedelta(days=max(1, calendar_window_days))).replace(
        hour=23, minute=59, second=59, microsecond=0
    )

    sent_notices = recent_profile_cron_responses(
        state_root,
        profile,
        now_ts=now,
        lookback_days=history_days,
        tz_name=tz_name,
    )

    lines = [
        "### Dot Proactive Scan Context (Read-Only)",
        "",
        f"- **Local time:** {local_now.strftime('%A, %Y-%m-%d %H:%M %Z')} (`{tz_name}`)",
        f"- **Calendar window ({calendar_window_days}d):** `time_min={start_day.isoformat()}`, `time_max={end_day.isoformat()}`",
        "- **Ambient Gmail query:** `newer_than:2d -category:promotions -category:social`",
        '- **Active watches list:** Google Tasks `"Hermes Watches"` (`tasklist_id="S2NhTW51Tl9QbnRQcHA0WA"`)',
        "",
        f"**Recent non-silent `{profile}` notices (last {int(history_days)}d; do not repeat unless materially changed):**",
        *(
            [f"- [{n.timestamp}] `{n.job_name}`: {n.excerpt}" for n in sent_notices]
            if sent_notices
            else ["- None"]
        ),
    ]
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dot-context",
        description="Collect local time bounds and anti-repeat alert history for personal proactive scans.",
    )
    parser.add_argument("--profile", default="personal", help="Hermes profile name (default: personal).")
    parser.add_argument("--tz", default=DEFAULT_TZ, help="IANA timezone name (default: America/New_York).")
    parser.add_argument(
        "--window-days",
        type=int,
        default=DEFAULT_CALENDAR_WINDOW_DAYS,
        help="Forward calendar scan horizon in days (default: 21).",
    )
    parser.add_argument(
        "--history-days",
        type=float,
        default=DEFAULT_HISTORY_DAYS,
        help="Anti-repeat sent-alert lookback window in days (default: 7).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    print(
        build_dot_context(
            paths.state_root,
            paths.wiki_dir,
            profile=args.profile,
            tz_name=args.tz,
            calendar_window_days=args.window_days,
            history_days=args.history_days,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
