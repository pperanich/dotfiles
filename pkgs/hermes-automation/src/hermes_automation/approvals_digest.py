"""Zero-token deduplicated digest for pending Hermes approvals and Silver wiki reviews."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths
from hermes_automation.hermes_store import (
    collect_pending_approvals_digest,
    list_pending_wiki_review_details,
)


def build_approvals_digest(
    state_root: Path,
    wiki_dir: Path | None = None,
    *,
    profile: str | None = None,
    include_wiki: bool = True,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Collect deduplicated pending memory/skill proposals and optional Silver wiki reviews."""
    now = time.time() if now_ts is None else now_ts
    report = collect_pending_approvals_digest(state_root, profile=profile)
    wiki_items = list_pending_wiki_review_details(wiki_dir) if (include_wiki and wiki_dir is not None) else []
    groups = [
        {
            "profile": g.profile,
            "subsystem": g.subsystem,
            "target": g.target,
            "action": g.action,
            "file_count": g.file_count,
            "op_count": g.op_count,
            "latest_summary": g.latest_summary,
            "oldest_ts": g.oldest_ts,
            "newest_ts": g.newest_ts,
            "sample_ids": list(g.sample_ids),
        }
        for g in report.groups
    ]
    profiles = [
        {"profile": p.profile, "memory": p.memory, "skills": p.skills, "total": p.total}
        for p in report.profile_counts
    ]
    reviews = [
        {
            "filename": r.filename,
            "title": r.title,
            "age_days": round(max(0.0, (now - r.mtime) / 86400.0), 1) if r.mtime > 0 else None,
        }
        for r in wiki_items
    ]
    return {
        "raw_memory": report.raw_memory,
        "raw_skills": report.raw_skills,
        "raw_total": report.raw_total,
        "group_count": len(groups),
        "profiles": profiles,
        "groups": groups,
        "wiki_reviews": reviews,
    }


def format_approvals_digest(
    data: Mapping[str, Any],
    *,
    silent_when_empty: bool = False,
) -> str:
    """Render a zero-em-dash Markdown triage summary for pending approvals and wiki reviews."""
    raw_memory = int(data.get("raw_memory") or 0)
    raw_skills = int(data.get("raw_skills") or 0)
    raw_total = int(data.get("raw_total") or (raw_memory + raw_skills))
    groups = list(data.get("groups") or [])
    profiles = list(data.get("profiles") or [])
    wiki_reviews = list(data.get("wiki_reviews") or [])

    if raw_total == 0 and not wiki_reviews:
        return "" if silent_when_empty else "No pending approvals or Silver wiki reviews."

    lines = [
        "### Pending Approvals & Silver Wiki Review Digest",
        "",
        f"Raw pending files: **{raw_total}** ({raw_memory} memory, {raw_skills} skills), "
        f"collapsed into **{len(groups)}** deduplicated group(s). "
        f"Silver wiki reviews: **{len(wiki_reviews)}**.",
    ]
    if profiles:
        breakdown = ", ".join(
            f"`{p['profile']}`={p['total']} ({p['memory']}m/{p['skills']}s)" for p in profiles
        )
        lines.append(f"By profile: {breakdown}")

    memory_groups = [g for g in groups if g["subsystem"] == "memory"]
    skill_groups = [g for g in groups if g["subsystem"] == "skills"]

    if memory_groups:
        lines.append("")
        lines.append(f"**Pending Memory Proposals ({len(memory_groups)} group(s)):**")
        for grp in memory_groups[:25]:
            summary = str(grp["latest_summary"] or grp["target"])[:160]
            ids = ", ".join(f"`{sid}`" for sid in grp["sample_ids"][:2])
            lines.append(
                f"- `{grp['profile']}` ({grp['file_count']} file(s), `{grp['action']}`): {summary} [{ids}]"
            )
        if len(memory_groups) > 25:
            lines.append(f"- ... {len(memory_groups) - 25} more memory group(s) omitted (use `--json`).")

    if skill_groups:
        lines.append("")
        lines.append(f"**Pending Skill Proposals ({len(skill_groups)} group(s)):**")
        for grp in skill_groups[:25]:
            summary = str(grp["latest_summary"] or "")[:120]
            ids = ", ".join(f"`{sid}`" for sid in grp["sample_ids"][:2])
            summary_part = f": {summary}" if summary else ""
            lines.append(
                f"- `{grp['profile']}` `{grp['target']}` (`{grp['action']}`, "
                f"{grp['file_count']} file(s), {grp['op_count']} op(s)){summary_part} [{ids}]"
            )
        if len(skill_groups) > 25:
            lines.append(f"- ... {len(skill_groups) - 25} more skill group(s) omitted (use `--json`).")

    if wiki_reviews:
        lines.append("")
        lines.append(f"**Pending Silver Wiki Reviews ({len(wiki_reviews)}):**")
        for item in wiki_reviews:
            age_txt = f"{item['age_days']}d" if item.get("age_days") is not None else "age unknown"
            lines.append(f"- `{item['filename']}` ({age_txt}): {item['title']}")

    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="approvals-digest",
        description="Zero-token deduplicated digest for pending Hermes approvals and Silver wiki reviews.",
    )
    parser.add_argument("--profile", default=None, help="Filter pending approvals to one profile.")
    parser.add_argument("--state-root", type=Path, default=None, help="Override Hermes root state dir.")
    parser.add_argument("--wiki-dir", type=Path, default=None, help="Override Hermes wiki dir.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output instead of Markdown.")
    parser.add_argument("--no-wiki", action="store_true", help="Skip scanning wiki/review/.")
    parser.add_argument(
        "--show-empty",
        action="store_true",
        help="Print a message even when there are no pending approvals or wiki reviews.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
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
        return 0
    out = format_approvals_digest(data, silent_when_empty=not args.show_empty)
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
