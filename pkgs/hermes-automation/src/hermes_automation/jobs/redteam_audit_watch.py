"""Zero-token watchdog opening ready deep architectural review & fix cards after N merges or LOC."""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_csv, env_flag, env_int
from hermes_automation.gitea import GiteaClient
from hermes_automation.hermes_store import ActiveKanbanTask, load_board_repos, query_active_kanban_tasks
from hermes_automation.jobs.gitea_ci_watch import DEFAULT_REPO_PROFILES, default_kanban_runner
from hermes_automation.state import load_json_state, save_json_state
from hermes_automation.timeutil import parse_timestamp, utc_now_ts

DEFAULT_REDTEAM_REPOS = (
    "pperanich/feed-me",
    "pperanich/ferro",
    "pperanich/fuji-recipe-lab",
    "pperanich/passage",
    "pperanich/golf-swing-coach",
)
DEFAULT_PR_THRESHOLD = 5
DEFAULT_LOC_THRESHOLD = 5000
OPEN_REVIEW_STATUSES: tuple[str, ...] = (
    "ready",
    "running",
    "todo",
    "scheduled",
    "blocked",
    "triage",
    "review",
)
ARCH_REVIEW_LABEL = "arch-review"
ARCH_REVIEW_TITLE_PREFIX = "chore(arch-review):"
ARCH_REVIEW_TITLE_TAG = "[arch-review]"
ARCH_REVIEW_MARKER_PREFIX = "<!-- hermes-arch-review:"

_ARCH_REVIEW_MARKER_RE = re.compile(r"<!--\s*hermes-arch-review:\s*repo=([^\s>]+)")
_REVIEW_CARD_TITLE_RE = re.compile(
    r"(?i)(?:\barch(?:itectural)?[- ]review\b|\bred[- ]?team\b|\bcrate[- ]seam audit\b)"
)


def _extract_label_names(raw_labels: Any) -> list[str]:
    if not isinstance(raw_labels, list | tuple):
        return []
    names: list[str] = []
    for item in raw_labels:
        name = str(item.get("name") or "").strip() if isinstance(item, Mapping) else str(item or "").strip()
        if name:
            names.append(name)
    return names


def _extract_base_sha(pr: Mapping[str, Any]) -> str:
    direct = str(pr.get("base_sha") or "").strip()
    if direct:
        return direct
    base = pr.get("base")
    if isinstance(base, Mapping):
        return str(base.get("sha") or "").strip()
    return ""


def is_arch_review_pr(pr: Mapping[str, Any]) -> bool:
    """Return True for arch-review cleanup PRs so they never self-trigger another review."""
    title_low = str(pr.get("title") or "").strip().lower()
    if title_low.startswith(ARCH_REVIEW_TITLE_PREFIX) or ARCH_REVIEW_TITLE_TAG in title_low:
        return True
    return any(lbl.lower() == ARCH_REVIEW_LABEL for lbl in _extract_label_names(pr.get("labels")))


def is_review_card_for_repo(task: ActiveKanbanTask, repo: str) -> bool:
    """Return True when *task* is an arch-review or legacy red-team card for *repo*."""
    repo_low = repo.strip().lower()
    if not repo_low:
        return False
    repo_slug = repo_low.replace("/", "-")
    idem_low = task.idempotency_key.strip().lower()
    if idem_low.startswith((f"arch-review-{repo_slug}-", f"redteam-{repo_slug}-")):
        return True
    for text in (task.body, *task.comments):
        match = _ARCH_REVIEW_MARKER_RE.search(text)
        if match and match.group(1).strip().lower() == repo_low:
            return True
    title_low = task.title.strip().lower()
    return bool(repo_low in title_low and _REVIEW_CARD_TITLE_RE.search(title_low))


def find_open_review_card(state_root: Path, board: str, repo: str) -> ActiveKanbanTask | None:
    """Inspect *board* read-only and return an active arch-review/red-team card for *repo*, if any."""
    for task in query_active_kanban_tasks(state_root, board=board, statuses=OPEN_REVIEW_STATUSES):
        if is_review_card_for_repo(task, repo):
            return task
    return None


def compute_commit_range(ordered_prs: Sequence[Mapping[str, Any]]) -> str | None:
    """Build a ``base..head`` commit range from merged PR metadata when SHAs are available."""
    base_sha = next((sha for pr in ordered_prs if (sha := _extract_base_sha(pr))), "")
    merge_shas = [sha for pr in ordered_prs if (sha := str(pr.get("merge_commit_sha") or "").strip())]
    if base_sha and merge_shas:
        end_sha = merge_shas[-1]
        if base_sha[:12] == end_sha[:12]:
            return f"{end_sha[:12]}~1..{end_sha[:12]}"
        return f"{base_sha[:12]}..{end_sha[:12]}"
    if merge_shas:
        return f"{merge_shas[0][:12]}~1..{merge_shas[-1][:12]}"
    if base_sha:
        return f"{base_sha[:12]}..HEAD"
    return None


def build_review_card_body(
    repo: str,
    ordered_prs: Sequence[Mapping[str, Any]],
    changed_loc: int,
    max_pr: int,
) -> str:
    """Render the Kanban card body for a deep architectural review & fix cycle."""
    pr_count = len(ordered_prs)
    commit_range = compute_commit_range(ordered_prs)
    lines = [
        f"Triggered by redteam-audit-watch ({pr_count} merged PRs, {changed_loc} changed LOC since last review).",
    ]
    if commit_range:
        lines.append(f"Commit range: `{commit_range}`")
    lines.append("")
    lines.append("Merged PRs:")
    for pr in ordered_prs[:20]:
        num = int(pr["number"])
        clean_title = " ".join(str(pr.get("title") or "(untitled)").split())[:120]
        merge_sha = str(pr.get("merge_commit_sha") or "").strip()
        adds = int(pr.get("additions") or 0)
        dels = int(pr.get("deletions") or 0)
        sha_part = f"`{merge_sha[:7]}`, " if merge_sha else ""
        lines.append(f"- #{num}: {clean_title} ({sha_part}+{adds}/-{dels})")
    if pr_count > 20:
        lines.append(f"- ... and {pr_count - 20} more PR(s)")

    lines.extend(
        [
            "",
            "Review Protocol:",
            (
                "1. **Worker & Model:** Launch a `rex-cockpit` ACP worker in a fresh worktree using "
                "`agy` highest-tier (`gemini-pro-orchestrator-neon` / `Gemini Neon (XHigh)`). "
                "Fall back to `claude` (`opus`, `effort=xhigh`) if `agy` weekly quota is exhausted."
            ),
            (
                "2. **Deep Audit Scope:** Inspect both the combined diff of the recent PRs above and "
                "surrounding module/crate seams for poor design, anti-patterns, duplicated logic, "
                "leaking abstractions, and security or error-path defects."
            ),
            (
                "3. **Tactical Fixes (max 1 PR):** Land at most 1 small, focused, behavior-preserving "
                "cleanup PR titled `chore(arch-review): ...` (optionally labeled `arch-review`) that "
                "passes repo verification (`mise run verify:agent` and CI) and goes through normal "
                "**Critic + CI** merge gates (never force-merge or bypass Critic/CI)."
            ),
            (
                "4. **Structural Refactors (`--triage` cards):** Do not attempt large speculative "
                "rewrites here; file separate `--triage` Kanban cards with concrete file/line citations "
                "and a proposed plan."
            ),
            (
                "5. **Ratchet Learnings:** Promote recurring anti-patterns into deterministic static "
                "checks or `wiki/learnings/` notes where appropriate."
            ),
            "",
            f"{ARCH_REVIEW_MARKER_PREFIX} repo={repo} max_pr={max_pr} -->",
        ]
    )
    return "\n".join(lines) + "\n"


def fetch_pr_loc(repo: str, pr_number: int, client: GiteaClient | None = None) -> tuple[int, int]:
    """Fetch additions and deletions from Gitea's single-PR endpoint (list omits them)."""
    api = client or GiteaClient.from_env()
    pr = api.get_json(f"/api/v1/repos/{repo}/pulls/{pr_number}", timeout=15.0)
    if not isinstance(pr, dict):
        return 0, 0
    return int(pr.get("additions") or 0), int(pr.get("deletions") or 0)


def fetch_merged_prs_since(repo: str, client: GiteaClient | None = None) -> list[dict[str, Any]]:
    """Fetch recently closed PRs for *repo* and return merged entries with LOC, labels, and SHAs."""
    api = client or GiteaClient.from_env()
    raw = api.get_json(f"/api/v1/repos/{repo}/pulls?state=closed&sort=recentupdate&limit=50", timeout=15.0)
    if not isinstance(raw, list):
        return []
    merged: list[dict[str, Any]] = []
    for pr in raw:
        if not isinstance(pr, dict) or not pr.get("merged"):
            continue
        num = pr.get("number")
        if not isinstance(num, int) or num <= 0:
            continue
        merged_ts = parse_timestamp(pr.get("merged_at")) or 0.0
        merged.append(
            {
                "number": num,
                "title": str(pr.get("title") or "(untitled)").strip(),
                "merged_at": merged_ts,
                "additions": int(pr.get("additions") or 0),
                "deletions": int(pr.get("deletions") or 0),
                "loc_known": ("additions" in pr or "deletions" in pr),
                "html_url": str(pr.get("html_url") or ""),
                "labels": _extract_label_names(pr.get("labels")),
                "merge_commit_sha": str(pr.get("merge_commit_sha") or "").strip(),
                "base_sha": _extract_base_sha(pr),
            }
        )
    return merged


def run_redteam_check(
    repos: Sequence[str],
    state_path: Path,
    *,
    state_root: Path | None = None,
    pr_threshold: int = DEFAULT_PR_THRESHOLD,
    loc_threshold: int = DEFAULT_LOC_THRESHOLD,
    auto_open: bool = True,
    dry_run: bool = False,
    fetcher: Callable[[str], list[dict[str, Any]]] = fetch_merged_prs_since,
    loc_fetcher: Callable[[str, int], tuple[int, int]] | None = None,
    board_repos: Mapping[str, str] | None = None,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    open_review_checker: Callable[[str, str], str | bool | None] | None = None,
    repo_profiles: Mapping[str, str] = DEFAULT_REPO_PROFILES,
    now_ts: float | None = None,
) -> str:
    """Evaluate merged PR/LOC watermarks and open ready deep architectural review cards."""
    if not repos:
        return ""
    now = utc_now_ts() if now_ts is None else now_ts
    loaded, ok = load_json_state(state_path)
    prev_repos: dict[str, Any] = (
        dict(loaded["repos"]) if ok and loaded and isinstance(loaded.get("repos"), dict) else {}
    )
    next_repos: dict[str, Any] = dict(prev_repos)

    mapping = (
        dict(board_repos)
        if board_repos is not None
        else (load_board_repos(state_root) if state_root is not None else {})
    )
    runner = kanban_runner or (
        (lambda b, a: default_kanban_runner(b, a, state_root=state_root)) if state_root is not None else None
    )

    def _default_open_checker(board_name: str, repo_slug: str) -> str | None:
        if state_root is None:
            return None
        card = find_open_review_card(state_root, board_name, repo_slug)
        return f"#{card.card_id} ({card.status})" if card is not None else None

    checker = (
        open_review_checker
        if open_review_checker is not None
        else (_default_open_checker if state_root is not None else None)
    )

    effective_loc_fetcher = (
        loc_fetcher
        if loc_fetcher is not None
        else (fetch_pr_loc if fetcher is fetch_merged_prs_since else None)
    )

    notices: list[str] = []
    errors: list[str] = []

    for repo in repos:
        try:
            prs = fetcher(repo)
        except Exception as exc:
            errors.append(f"- **{repo}**: {exc}")
            continue

        all_nums = sorted({int(p["number"]) for p in prs if isinstance(p, Mapping) and p.get("number")})
        if repo not in prev_repos or not isinstance(prev_repos.get(repo), dict):
            next_repos[repo] = {
                "last_audit_ts": int(now),
                "seen_pr_numbers": all_nums[-100:],
                "last_triggered_pr": all_nums[-1] if all_nums else 0,
            }
            continue

        prev = prev_repos[repo]
        seen = {int(n) for n in (prev.get("seen_pr_numbers") or []) if str(n).isdigit()}
        last_ts = float(prev.get("last_audit_ts") or 0.0)
        raw_new_prs = [
            p
            for p in prs
            if isinstance(p, Mapping)
            and p.get("number")
            and int(p["number"]) not in seen
            and (last_ts == 0.0 or float(p.get("merged_at") or 0.0) >= last_ts)
            and not is_arch_review_pr(p)
        ]
        new_prs: list[dict[str, Any]] = []
        for p in raw_new_prs:
            enriched = dict(p)
            needs_loc = enriched.get("loc_known") is False or (
                "additions" not in enriched and "deletions" not in enriched
            )
            if needs_loc and effective_loc_fetcher is not None:
                try:
                    adds, dels = effective_loc_fetcher(repo, int(enriched["number"]))
                    enriched["additions"] = adds
                    enriched["deletions"] = dels
                    enriched["loc_known"] = True
                except Exception:
                    pass
            new_prs.append(enriched)
        pr_count = len(new_prs)
        changed_loc = sum(int(p.get("additions") or 0) + int(p.get("deletions") or 0) for p in new_prs)
        if pr_count < pr_threshold and changed_loc < loc_threshold:
            continue

        new_prs.sort(key=lambda p: (float(p.get("merged_at") or 0.0), int(p["number"])))
        new_nums = [int(p["number"]) for p in new_prs]
        max_pr = max(new_nums)
        pr_list_txt = ", ".join(f"#{n}" for n in new_nums[:20])
        board = mapping.get(repo) or repo_profiles.get(repo) or repo.rsplit("/", 1)[-1]
        assignee = repo_profiles.get(repo) or "ops"

        # Enforce max 1 open review card per repo without advancing the watermark.
        if checker is not None and board:
            existing = checker(board, repo)
            if existing:
                if dry_run:
                    desc = existing if isinstance(existing, str) else "active review card"
                    notices.append(
                        f"- **{repo}**: {pr_count} merged PR(s) ({pr_list_txt}), {changed_loc} LOC "
                        f"-> skipped (open review card {desc} on `[{board}]`)"
                    )
                continue

        title = f"Deep Architectural Review ({repo}, {pr_count} PRs / {changed_loc} LOC)"
        brief = build_review_card_body(repo, new_prs, changed_loc, max_pr)
        idem_key = f"arch-review-{repo.replace('/', '-')}-{max_pr}"
        opened_note = "proposed only"
        advance_watermark = True
        if auto_open and not dry_run and runner is not None and board:
            # Omitting --triage and --parent creates the card directly in `ready` status (Hermes v1.0.8).
            ok_c, detail = runner(
                board,
                [
                    "create",
                    title,
                    "--assignee",
                    assignee,
                    "--body",
                    brief,
                    "--idempotency-key",
                    idem_key,
                ],
            )
            if ok_c:
                opened_note = f"opened in `[{board}]` ready (assigned to `{assignee}`)"
            else:
                opened_note = f"card create failed ({detail})"
                advance_watermark = False
        elif dry_run:
            opened_note = f"dry-run (would open in `[{board}]` ready for `{assignee}`)"

        notices.append(
            f"- **{repo}**: {pr_count} merged PR(s) ({pr_list_txt}), {changed_loc} LOC -> {opened_note}"
        )
        if not dry_run and advance_watermark:
            next_repos[repo] = {
                "last_audit_ts": int(now),
                "seen_pr_numbers": sorted(seen.union(all_nums))[-100:],
                "last_triggered_pr": max_pr,
            }

    if not dry_run:
        save_json_state(state_path, {"repos": next_repos})

    if not notices and not errors:
        return ""
    lines = ["### Architectural Review Watch", ""]
    lines.extend(notices)
    if errors:
        if notices:
            lines.append("")
        lines.append("**Fetch errors:**")
        lines.extend(errors)
    return "\n".join(lines).strip()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="redteam-audit-watch",
        description="Track merged PRs and LOC per repo and open ready deep architectural review cards.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Evaluate thresholds without opening Kanban cards or advancing state.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    repos = env_csv("HERMES_REDTEAM_REPOS", DEFAULT_REDTEAM_REPOS)
    auto_open_raw = os.environ.get("HERMES_REDTEAM_AUTO_OPEN", "true").strip().lower()
    auto_open = auto_open_raw not in {"0", "false", "no"}
    out = run_redteam_check(
        repos=repos,
        state_path=paths.state_file("redteam-audit-watch.json"),
        state_root=paths.state_root,
        pr_threshold=env_int("HERMES_REDTEAM_PR_THRESHOLD", DEFAULT_PR_THRESHOLD),
        loc_threshold=env_int("HERMES_REDTEAM_LOC_THRESHOLD", DEFAULT_LOC_THRESHOLD),
        auto_open=auto_open and not env_flag("HERMES_REDTEAM_PROPOSE_ONLY"),
        dry_run=args.dry_run,
    )
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
