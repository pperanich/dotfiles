"""Zero-token local hygiene watchdog for stuck Kanban cards, pending approvals, and Rex sessions."""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_float, env_int
from hermes_automation.hermes_store import query_waiting_kanban_cards, scan_pending_approvals
from hermes_automation.rex import list_sessions

IGNORED_REX_LABELS = frozenset({"hermes-cli"})


def scan_stuck_kanban_cards(
    state_root: Path,
    *,
    stale_hours: float = 24.0,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    now = time.time() if now_ts is None else now_ts
    cutoff = now - stale_hours * 3600.0
    stuck: list[dict[str, Any]] = []
    for card in query_waiting_kanban_cards(state_root):
        if card.updated_ts is not None and card.updated_ts <= cutoff:
            stuck.append(
                {
                    "board": card.board,
                    "id": card.card_id,
                    "title": card.title,
                    "status": card.status,
                    "assignee": card.assignee,
                    "age_hours": round((now - card.updated_ts) / 3600.0, 1),
                }
            )
    return stuck


def run_hygiene(
    state_root: Path,
    *,
    stale_hours: float = 24.0,
    pending_threshold: int = 5,
    max_rex_sessions: int = 4,
    now_ts: float | None = None,
    rex_lister: Callable[[], list[dict[str, Any]]] = list_sessions,
) -> str:
    stuck = scan_stuck_kanban_cards(state_root, stale_hours=stale_hours, now_ts=now_ts)
    pending = scan_pending_approvals(state_root, threshold=pending_threshold)
    rex_sessions = [
        s for s in rex_lister() if isinstance(s, dict) and s.get("label") not in IGNORED_REX_LABELS
    ]
    too_many_rex = len(rex_sessions) > max_rex_sessions

    if not stuck and not pending and not too_many_rex:
        return ""

    lines = ["### Hermes Hygiene Alert", ""]
    if stuck:
        lines.append(f"**Stuck Kanban cards (>{int(stale_hours)}h in `blocked`/`review`):**")
        for card in stuck:
            lines.append(
                f"- `[{card['board']}]` #{card['id']} (`{card['status']}`, "
                f"`{card['assignee']}`, {card['age_hours']}h): {card['title']}"
            )
        lines.append("")
    if pending:
        lines.append(f"**Pending approval queue buildup (>{pending_threshold} items):**")
        for item in pending:
            lines.append(
                f"- `{item.profile}`: {item.total} pending ({item.memory} memory, {item.skills} skills)"
            )
        lines.append("")
    if too_many_rex:
        labels = ", ".join(f"`{s.get('label') or s.get('session_id')}`" for s in rex_sessions)
        lines.append(
            f"**Lingering Rex worker sessions ({len(rex_sessions)} > {max_rex_sessions}):** {labels}"
        )
        lines.append("")
    return "\n".join(lines).strip()


def _build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="hermes-hygiene-watch",
        description="Check for stuck Kanban cards, pending approval backlogs, and lingering Rex sessions.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    out = run_hygiene(
        state_root=paths.state_root,
        stale_hours=env_float("HERMES_KANBAN_STALE_HOURS", 24.0),
        pending_threshold=env_int("HERMES_PENDING_WARN_COUNT", 5),
        max_rex_sessions=env_int("HERMES_MAX_REX_SESSIONS", 4),
    )
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
