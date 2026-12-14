"""Zero-token local hygiene watchdog for stuck Kanban cards, pending approvals, and Rex sessions."""

from __future__ import annotations

import argparse
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_float, env_int
from hermes_automation.hermes_store import query_waiting_kanban_cards, scan_pending_approvals
from hermes_automation.rex import list_sessions

IGNORED_REX_LABELS = frozenset({"hermes-cli"})
POLICY_MAX_SECTION_CHARS = 4000
_YAML_POLICY_FILE_RE = re.compile(r"^\s*(?:common_file|file)\s*:\s*['\"]?([^'\"#\n]+?)['\"]?\s*(?:#.*)?$")


def check_policy_budgets(
    wiki_dir: Path | None,
    *,
    max_chars: int = POLICY_MAX_SECTION_CHARS,
) -> list[dict[str, Any]]:
    """Return policy markdown files in <wiki_dir>/policies exceeding max_chars or missing."""
    if wiki_dir is None:
        return []
    pdir = wiki_dir / "policies"
    if not pdir.is_dir():
        return []
    names: list[str] = []
    roles_path = pdir / "roles.yaml"
    if roles_path.is_file():
        try:
            for line in roles_path.read_text(encoding="utf-8").splitlines():
                m = _YAML_POLICY_FILE_RE.match(line)
                if m:
                    fname = m.group(1).strip()
                    if fname and fname not in names:
                        names.append(fname)
        except OSError:
            pass
    if not names:
        names = [p.name for p in sorted(pdir.glob("*.md")) if p.name != "README.md"]

    violations: list[dict[str, Any]] = []
    for fname in names:
        target = pdir / fname
        if not target.is_file():
            violations.append({"file": fname, "chars": 0, "max_chars": max_chars, "issue": "missing"})
            continue
        try:
            length = len(target.read_text(encoding="utf-8").strip())
        except OSError:
            violations.append({"file": fname, "chars": 0, "max_chars": max_chars, "issue": "unreadable"})
            continue
        if length > max_chars:
            violations.append(
                {"file": fname, "chars": length, "max_chars": max_chars, "issue": "exceeds_budget"}
            )
    return violations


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
    wiki_dir: Path | None = None,
    stale_hours: float = 24.0,
    pending_threshold: int = 5,
    max_rex_sessions: int = 4,
    policy_max_chars: int = POLICY_MAX_SECTION_CHARS,
    now_ts: float | None = None,
    rex_lister: Callable[[], list[dict[str, Any]]] = list_sessions,
) -> str:
    stuck = scan_stuck_kanban_cards(state_root, stale_hours=stale_hours, now_ts=now_ts)
    pending = scan_pending_approvals(state_root, threshold=pending_threshold)
    policy_violations = check_policy_budgets(wiki_dir, max_chars=policy_max_chars)
    rex_sessions = [
        s for s in rex_lister() if isinstance(s, dict) and s.get("label") not in IGNORED_REX_LABELS
    ]
    too_many_rex = len(rex_sessions) > max_rex_sessions

    if not stuck and not pending and not too_many_rex and not policy_violations:
        return ""

    lines = ["### Hermes Hygiene Alert", ""]
    if policy_violations:
        lines.append(f"**Policy section budget violations (max {policy_max_chars} chars):**")
        for item in policy_violations:
            if item["issue"] == "exceeds_budget":
                lines.append(
                    f"- `{item['file']}`: {item['chars']}/{item['max_chars']} chars (will truncate live prompts!)"
                )
            else:
                lines.append(f"- `{item['file']}`: {item['issue']}")
        lines.append("")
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
        description="Check for stuck Kanban cards, pending approval backlogs, policy budgets, and lingering Rex sessions.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    out = run_hygiene(
        state_root=paths.state_root,
        wiki_dir=paths.wiki_dir,
        stale_hours=env_float("HERMES_KANBAN_STALE_HOURS", 24.0),
        pending_threshold=env_int("HERMES_PENDING_WARN_COUNT", 5),
        max_rex_sessions=env_int("HERMES_MAX_REX_SESSIONS", 4),
    )
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
