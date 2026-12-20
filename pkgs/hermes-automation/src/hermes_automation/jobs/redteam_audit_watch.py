"""Zero-token counter proposing read-only Red-Team & Crate-Seam Audit cards after N merges or LOC."""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_csv, env_flag, env_int
from hermes_automation.gitea import GiteaClient
from hermes_automation.hermes_store import load_board_repos
from hermes_automation.jobs.gitea_ci_watch import DEFAULT_REPO_PROFILES, default_kanban_runner
from hermes_automation.state import load_json_state, save_json_state
from hermes_automation.timeutil import parse_timestamp, utc_now_ts

DEFAULT_REDTEAM_REPOS = (
    "pperanich/feed-me",
    "pperanich/ferro",
    "pperanich/fuji-recipe-lab",
    "pperanich/passage",
)
DEFAULT_PR_THRESHOLD = 6
DEFAULT_LOC_THRESHOLD = 5000


def fetch_merged_prs_since(repo: str, client: GiteaClient | None = None) -> list[dict[str, Any]]:
    """Fetch recently closed PRs for *repo* and return merged entries with LOC stats."""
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
                "html_url": str(pr.get("html_url") or ""),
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
    board_repos: Mapping[str, str] | None = None,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    repo_profiles: Mapping[str, str] = DEFAULT_REPO_PROFILES,
    now_ts: float | None = None,
) -> str:
    """Evaluate merged PR/LOC watermarks and propose read-only red-team audit cards."""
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
        new_prs = [
            p
            for p in prs
            if int(p["number"]) not in seen
            and (last_ts == 0.0 or float(p.get("merged_at") or 0.0) >= last_ts)
        ]
        pr_count = len(new_prs)
        changed_loc = sum(int(p.get("additions") or 0) + int(p.get("deletions") or 0) for p in new_prs)
        if pr_count < pr_threshold and changed_loc < loc_threshold:
            continue

        new_prs.sort(key=lambda p: int(p["number"]))
        new_nums = [int(p["number"]) for p in new_prs]
        max_pr = new_nums[-1]
        pr_list_txt = ", ".join(f"#{n}" for n in new_nums[:20])
        board = mapping.get(repo) or repo_profiles.get(repo) or repo.rsplit("/", 1)[-1]
        assignee = repo_profiles.get(repo) or "ops"
        title = f"Read-only Red-Team & Crate-Seam Audit ({repo}, {pr_count} PRs / {changed_loc} LOC)"
        brief = (
            f"Triggered by redteam-audit-watch ({pr_count} merged PRs, {changed_loc} changed LOC since last audit).\n"
            f"Merged PRs: {pr_list_txt}\n\n"
            "Scope (read-only audit, propose fixes as separate cards/PRs):\n"
            "1. Review crate/module seams, error paths, and security/permission boundaries across recent changes.\n"
            "2. Identify recurring critic or review findings suitable for deterministic static checks.\n"
            "3. Verify `mise run verify:agent` covers pre-PR verification cleanly.\n"
        )
        idem_key = f"redteam-{repo.replace('/', '-')}-{max_pr}"
        opened_note = "proposed only"
        if auto_open and not dry_run and runner is not None and board:
            ok_c, detail = runner(
                board,
                [
                    "create",
                    title,
                    "--triage",
                    "--assignee",
                    assignee,
                    "--body",
                    brief,
                    "--idempotency-key",
                    idem_key,
                ],
            )
            opened_note = f"opened in `[{board}]` triage" if ok_c else f"card create failed ({detail})"
        elif dry_run:
            opened_note = f"dry-run (would open in `[{board}]` triage)"

        notices.append(
            f"- **{repo}**: {pr_count} merged PR(s) ({pr_list_txt}), {changed_loc} LOC -> {opened_note}"
        )
        if not dry_run:
            next_repos[repo] = {
                "last_audit_ts": int(now),
                "seen_pr_numbers": sorted(seen.union(all_nums))[-100:],
                "last_triggered_pr": max_pr,
            }

    if not dry_run:
        save_json_state(state_path, {"repos": next_repos})

    if not notices and not errors:
        return ""
    lines = ["### Red-Team & Crate-Seam Audit Check", ""]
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
        description="Track merged PRs and LOC per repo and propose periodic read-only red-team audits.",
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
