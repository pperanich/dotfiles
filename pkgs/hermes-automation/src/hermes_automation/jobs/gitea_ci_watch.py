"""Zero-token Gitea CI failure, queued-merge Kanban reconciler, and red-main circuit breaker."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths, env_csv, env_flag
from hermes_automation.gitea import GiteaClient
from hermes_automation.hermes_store import (
    load_board_repos,
    query_board_tasks,
    query_marked_kanban_tasks,
)
from hermes_automation.state import load_json_state, save_json_state

BAD_STATUSES = frozenset({"failure", "timed_out"})
FAILED_CI_STATES = frozenset({"failure", "error"})
QUEUED_MERGE_PREFIX = "<!-- hermes-queued-merge:"
RED_MAIN_PAUSE_PREFIX = "<!-- hermes-red-main-pause:"

_QUEUED_MERGE_RE = re.compile(
    r"<!--\s*hermes-queued-merge:\s*repo=([^\s]+)\s+pr=(\d+)\s+sha=([0-9a-fA-F]{7,40})(?:\s+implementer=([^\s]+))?\s*-->"
)
_RED_MAIN_PAUSE_RE = re.compile(r"<!--\s*hermes-red-main-pause:\s*repo=([^\s]+)(?:\s+sha=([^\s]+))?\s*-->")
_CI_FIX_TITLE_RE = re.compile(
    r"(?i)(?:^ci(?:\([^)]+\))?:|^fix\s*\(ci\):|\bfix\s+(?:ci|gitea|runner|workflow)\b|\bci\s+parity\b)"
)

DEFAULT_REPO_PROFILES: dict[str, str] = {
    "pperanich/ferro": "ferro",
    "pperanich/feed-me": "feedme",
    "pperanich/fuji-recipe-lab": "brightframe",
    "pperanich/passage": "passage",
}


def run_conclusion(run: Mapping[str, Any]) -> str:
    """Return normalized terminal conclusion or live status for a Gitea Actions run."""
    conclusion = str(run.get("conclusion") or "").strip().lower()
    if conclusion:
        return conclusion
    return str(run.get("status") or "").strip().lower()


def is_ci_fix_card_title(title: str) -> bool:
    return bool(_CI_FIX_TITLE_RE.search(title.strip()))


def parse_queued_merge_marker(text: str) -> dict[str, Any] | None:
    match = _QUEUED_MERGE_RE.search(text)
    if not match:
        return None
    return {
        "repo": match.group(1),
        "pr_number": int(match.group(2)),
        "sha": match.group(3),
        "implementer": match.group(4),
    }


def parse_red_main_pause_marker(text: str) -> dict[str, str] | None:
    match = _RED_MAIN_PAUSE_RE.search(text)
    if not match:
        return None
    return {"repo": match.group(1), "sha": match.group(2) or ""}


def default_kanban_runner(
    board: str, args: Sequence[str], *, state_root: Path | None = None
) -> tuple[bool, str]:
    """Run ``hermes kanban --board <board> <args...>`` via subprocess."""
    cmd = ["hermes", "kanban", "--board", board, *args]
    env = dict(os.environ)
    if state_root is not None:
        env["HERMES_HOME"] = str(state_root)
    for key in ("HERMES_PROFILE", "HERMES_GATEWAY_SESSION", "HERMES_TUI_GATEWAY_URL"):
        env.pop(key, None)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    detail = (proc.stderr or proc.stdout).strip()[:300]
    return proc.returncode == 0, detail


def fetch_repo(repo: str, client: GiteaClient | None = None) -> dict[str, Any]:
    """Fetch recent workflow runs, open PRs, and main branch health directly from Gitea."""
    api = client or GiteaClient.from_env()
    runs_raw = api.get_json(f"/api/v1/repos/{repo}/actions/runs?limit=8", timeout=15.0)
    pulls_raw = api.get_json(f"/api/v1/repos/{repo}/pulls?state=open&limit=20", timeout=15.0)
    runs = runs_raw.get("workflow_runs", []) if isinstance(runs_raw, dict) else runs_raw
    pulls = pulls_raw if isinstance(pulls_raw, list) else []

    main_health: dict[str, Any] = {"state": "unknown", "sha": "", "run_id": None, "run_url": ""}
    try:
        main_br = api.get_json(f"/api/v1/repos/{repo}/branches/main", timeout=15.0)
        main_sha = (
            str(((main_br or {}).get("commit") or {}).get("id") or "").strip()
            if isinstance(main_br, dict)
            else ""
        )
        main_health["sha"] = main_sha
        if main_sha:
            try:
                st = api.get_json(f"/api/v1/repos/{repo}/commits/{main_sha}/status", timeout=15.0)
                if isinstance(st, dict):
                    combined = str(st.get("state") or "").strip().lower()
                    statuses = [s for s in (st.get("statuses") or []) if isinstance(s, dict)]
                    any_failed = any(
                        str(s.get("status") or "").strip().lower() in FAILED_CI_STATES for s in statuses
                    )
                    if combined in FAILED_CI_STATES or any_failed:
                        main_health["state"] = "red"
                    elif combined == "success":
                        main_health["state"] = "green"
                    elif combined == "pending":
                        main_health["state"] = "pending"
            except Exception:
                pass
        if main_health["state"] == "unknown":
            main_runs_raw = api.get_json(
                f"/api/v1/repos/{repo}/actions/runs?limit=8&branch=main", timeout=15.0
            )
            main_runs = (
                main_runs_raw.get("workflow_runs", []) if isinstance(main_runs_raw, dict) else main_runs_raw
            )
            if isinstance(main_runs, list):
                for mr in main_runs:
                    if not isinstance(mr, dict):
                        continue
                    if str(mr.get("event") or "").lower() not in {"push", ""}:
                        continue
                    concl = run_conclusion(mr)
                    if concl == "cancelled":
                        continue
                    if concl in {"success", "failure", "timed_out"}:
                        main_health["state"] = "green" if concl == "success" else "red"
                        main_health["run_id"] = mr.get("id")
                        main_health["run_url"] = str(mr.get("html_url") or "")
                        if not main_health["sha"]:
                            main_health["sha"] = str(mr.get("head_sha") or "")
                        break
                    if (
                        concl in {"queued", "in_progress", "pending", "running"}
                        and main_health["state"] == "unknown"
                    ):
                        main_health["state"] = "pending"
                        main_health["run_id"] = mr.get("id")
                        main_health["run_url"] = str(mr.get("html_url") or "")
    except Exception:
        pass

    return {"runs": runs, "pulls": pulls, "main_health": main_health}


def fetch_pr_status(repo: str, pr_number: int, client: GiteaClient | None = None) -> dict[str, Any]:
    """Fetch PR merge/state metadata and combined commit CI status for queued-merge reconciliation."""
    api = client or GiteaClient.from_env()
    pr = api.get_json(f"/api/v1/repos/{repo}/pulls/{pr_number}", timeout=15.0)
    if not isinstance(pr, dict):
        raise RuntimeError(f"unexpected PR payload for {repo}#{pr_number}")
    head_sha = str((pr.get("head") or {}).get("sha") or "").strip()
    base_sha = str((pr.get("base") or {}).get("sha") or "").strip()
    ci_state = "unknown"
    failed_contexts: list[str] = []
    if head_sha:
        try:
            st = api.get_json(f"/api/v1/repos/{repo}/commits/{head_sha}/status", timeout=15.0)
            if isinstance(st, dict):
                ci_state = str(st.get("state") or "unknown").strip().lower() or "unknown"
                for item in st.get("statuses") or []:
                    if isinstance(item, dict) and str(item.get("status") or "").lower() in FAILED_CI_STATES:
                        ctx = str(item.get("context") or "").strip()
                        if ctx:
                            failed_contexts.append(ctx)
        except Exception:
            ci_state = "unknown"
    return {
        "repo": repo,
        "pr_number": pr_number,
        "state": str(pr.get("state") or "").strip().lower(),
        "merged": bool(pr.get("merged")),
        "mergeable": pr.get("mergeable"),
        "head_sha": head_sha,
        "base_sha": base_sha,
        "html_url": str(pr.get("html_url") or ""),
        "ci_state": ci_state,
        "failed_contexts": failed_contexts,
    }


def diff_repo_state(
    data: dict[str, Any],
    prev_repo_state: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Compare current failed runs and open PRs against stored per-repo state."""
    prev_failed = {str(x) for x in prev_repo_state.get("failed_run_ids", [])}
    prev_pulls: dict[str, str] = {str(k): str(v) for k, v in prev_repo_state.get("open_pulls", {}).items()}

    current_failed: list[str] = []
    new_failures: list[dict[str, Any]] = []
    for run in data.get("runs", []):
        if not isinstance(run, dict):
            continue
        run_id = str(run.get("id", ""))
        status = run_conclusion(run)
        if status in BAD_STATUSES and run_id:
            current_failed.append(run_id)
            if run_id not in prev_failed:
                new_failures.append(run)

    current_pulls: dict[str, str] = {}
    changed_pulls: list[dict[str, Any]] = []
    for pr in data.get("pulls", []):
        if not isinstance(pr, dict):
            continue
        num = str(pr.get("number") or pr.get("id") or "")
        updated = str(pr.get("updated_at") or "")
        if not num:
            continue
        current_pulls[num] = updated
        if prev_pulls.get(num) != updated:
            changed_pulls.append(pr)

    # Retain seen failure IDs while pruning unbounded growth.
    merged_failed = sorted(prev_failed.union(current_failed))[-100:]
    main_health = data.get("main_health") if isinstance(data.get("main_health"), dict) else {}
    next_state: dict[str, Any] = {
        "failed_run_ids": merged_failed,
        "open_pulls": current_pulls,
        "main_state": str(main_health.get("state") or prev_repo_state.get("main_state") or "unknown"),
        "main_sha": str(main_health.get("sha") or prev_repo_state.get("main_sha") or ""),
    }
    return next_state, new_failures, changed_pulls


def reconcile_queued_merges(
    state_root: Path,
    *,
    pr_fetcher: Callable[[str, int], dict[str, Any]] = fetch_pr_status,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    repo_profiles: Mapping[str, str] = DEFAULT_REPO_PROFILES,
) -> list[str]:
    """Reconcile Kanban cards parked in blocked/scheduled waiting on Gitea queued_for_ci merges."""
    runner = kanban_runner or (lambda b, a: default_kanban_runner(b, a, state_root=state_root))
    actions: list[str] = []
    marked = query_marked_kanban_tasks(
        state_root,
        statuses=("blocked", "scheduled"),
        marker_prefix=QUEUED_MERGE_PREFIX,
    )
    for task in marked:
        parsed = parse_queued_merge_marker(task.marker_text)
        if not parsed:
            continue
        repo = parsed["repo"]
        pr_num = parsed["pr_number"]
        marker_sha = parsed["sha"]
        try:
            info = pr_fetcher(repo, pr_num)
        except Exception as exc:
            actions.append(f"- `[{task.board}]` #{task.card_id} ({repo}#{pr_num}): lookup error ({exc})")
            continue

        sha7 = (info.get("head_sha") or marker_sha)[:7]
        if info.get("merged"):
            if task.status == "scheduled":
                ok_u, err_u = runner(
                    task.board, ["unblock", task.card_id, "--reason", f"Merged {repo}#{pr_num}"]
                )
                if not ok_u:
                    actions.append(
                        f"- `[{task.board}]` #{task.card_id}: failed unblock before complete ({err_u})"
                    )
                    continue
            cmd = [
                "complete",
                "--force",
                task.card_id,
                "--result",
                f"Merged PR #{pr_num} ({sha7}) on {repo}",
            ]
            ok_c, err_c = runner(task.board, cmd)
            if ok_c:
                actions.append(
                    f"- Completed `[{task.board}]` #{task.card_id}: `{repo}` PR #{pr_num} merged (`{sha7}`)"
                )
            else:
                actions.append(f"- Failed completing `[{task.board}]` #{task.card_id} after merge: {err_c}")
            continue

        if info.get("state") == "closed":
            runner(
                task.board,
                ["comment", task.card_id, f"Tracked PR #{pr_num} on {repo} was closed without merging."],
            )
            actions.append(f"- Alert `[{task.board}]` #{task.card_id}: `{repo}` PR #{pr_num} closed unmerged")
            continue

        ci_state = str(info.get("ci_state") or "unknown").lower()
        mergeable = info.get("mergeable")
        if ci_state in FAILED_CI_STATES or mergeable is False:
            implementer = (
                parsed.get("implementer") or task.implementer or repo_profiles.get(repo) or task.board
            )
            detail_parts: list[str] = []
            if mergeable is False:
                detail_parts.append("merge conflict")
            if ci_state in FAILED_CI_STATES:
                ctxs = ", ".join(info.get("failed_contexts") or []) or ci_state
                detail_parts.append(f"CI {ctxs}")
            reason = f"Reopened from queued_for_ci on {repo}#{pr_num} ({sha7}): {'; '.join(detail_parts)}"
            if implementer and implementer != task.assignee:
                runner(task.board, ["assign", task.card_id, implementer])
            ok_u, err_u = runner(task.board, ["unblock", task.card_id, "--reason", reason])
            if ok_u:
                actions.append(
                    f"- Reopened `[{task.board}]` #{task.card_id} -> `{implementer}`: `{repo}` PR #{pr_num} ({'; '.join(detail_parts)})"
                )
            else:
                actions.append(f"- Failed reopening `[{task.board}]` #{task.card_id}: {err_u}")
            continue

        # Pending CI: park blocked cards into scheduled so they stay out of the human blocked column.
        if task.status == "blocked":
            marker = f"<!-- hermes-queued-merge: repo={repo} pr={pr_num} sha={info.get('head_sha') or marker_sha} -->"
            ok_s, _ = runner(
                task.board,
                [
                    "schedule",
                    task.card_id,
                    f"Waiting on Gitea CI auto-merge for {repo}#{pr_num} ({sha7}) {marker}",
                ],
            )
            if ok_s:
                actions.append(
                    f"- Parked `[{task.board}]` #{task.card_id} in `scheduled` awaiting CI on `{repo}` PR #{pr_num}"
                )

    return actions


def reconcile_main_circuit_breaker(
    state_root: Path,
    health_path: Path,
    repos_health: Mapping[str, Mapping[str, Any]],
    prev_main_states: Mapping[str, str],
    open_pulls_by_repo: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    board_repos: Mapping[str, str] | None = None,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    repo_profiles: Mapping[str, str] = DEFAULT_REPO_PROFILES,
    now_ts: float | None = None,
) -> list[str]:
    """Persist main health, pause non-CI feature cards when main is red, and drain serially on recovery."""
    now = time.time() if now_ts is None else now_ts
    runner = kanban_runner or (lambda b, a: default_kanban_runner(b, a, state_root=state_root))
    mapping = dict(board_repos) if board_repos is not None else load_board_repos(state_root)

    profile_repos = {prof: repo for repo, prof in repo_profiles.items()}
    persisted_repos: dict[str, dict[str, Any]] = {}
    for repo, info in sorted(repos_health.items()):
        persisted_repos[repo] = {
            "state": str(info.get("state") or "unknown"),
            "sha": str(info.get("sha") or ""),
            "run_id": info.get("run_id"),
            "run_url": str(info.get("run_url") or ""),
            "updated_at": int(now),
        }
    save_json_state(
        health_path, {"repos": persisted_repos, "profile_repos": profile_repos, "updated_at": int(now)}
    )

    actions: list[str] = []
    for repo, info in sorted(repos_health.items()):
        board = mapping.get(repo)
        if not board:
            continue
        cur_state = str(info.get("state") or "unknown").lower()
        prev_state = str(prev_main_states.get(repo) or "unknown").lower()
        main_sha = str(info.get("sha") or "")
        sha7 = main_sha[:7] or "unknown"

        if cur_state == "red":
            todo_cards = query_board_tasks(state_root, board, statuses=("todo", "ready"))
            paused_ids: list[str] = []
            for card in todo_cards:
                if is_ci_fix_card_title(card.title):
                    continue
                marker = f"<!-- hermes-red-main-pause: repo={repo} sha={main_sha or 'unknown'} -->"
                ok_s, _ = runner(
                    board,
                    [
                        "schedule",
                        card.card_id,
                        f"Paused by red-main circuit breaker on {repo} ({sha7}) {marker}",
                    ],
                )
                if ok_s:
                    paused_ids.append(f"#{card.card_id}")
            if paused_ids:
                actions.append(
                    f"- Red-`main` circuit breaker paused {len(paused_ids)} feature card(s) on `[{board}]` "
                    f"({', '.join(paused_ids[:6])}) until `{repo}` `main` turns green"
                )

        elif cur_state == "green":
            # Always release any cards previously paused by the red-main circuit breaker for this repo.
            paused_cards = query_marked_kanban_tasks(
                state_root,
                statuses=("scheduled",),
                marker_prefix=RED_MAIN_PAUSE_PREFIX,
            )
            released_ids: list[str] = []
            for card in paused_cards:
                if card.board != board:
                    continue
                parsed = parse_red_main_pause_marker(card.marker_text)
                if not parsed or parsed["repo"] != repo:
                    continue
                ok_u, _ = runner(
                    board,
                    ["unblock", card.card_id, "--reason", f"{repo} main CI is green again ({sha7})"],
                )
                if ok_u:
                    released_ids.append(f"#{card.card_id}")
            if released_ids:
                actions.append(
                    f"- Green-`main` recovery unblocked {len(released_ids)} paused card(s) on `[{board}]` "
                    f"({', '.join(released_ids[:6])})"
                )

            # On red -> green transition, pick at most 1 oldest stale open non-draft PR to rebase/retest serially.
            if prev_state == "red":
                candidates = [
                    pr
                    for pr in open_pulls_by_repo.get(repo, ())
                    if isinstance(pr, Mapping)
                    and not pr.get("draft")
                    and str((pr.get("base") or {}).get("sha") or "").strip().lower() != main_sha.lower()
                ]
                candidates.sort(key=lambda pr: int(pr.get("number") or 0))
                if candidates:
                    oldest = candidates[0]
                    pr_num = oldest.get("number")
                    title = str(oldest.get("title") or "(untitled)")
                    actions.append(
                        f"- [POST-RECOVERY DRAIN] `{repo}` `main` is green (`{sha7}`); "
                        f"drain oldest open PR #{pr_num} first (1 at a time): {title}"
                    )

    return actions


def format_report(
    failures_by_repo: dict[str, list[dict[str, Any]]],
    pulls_by_repo: dict[str, list[dict[str, Any]]],
    errors_by_repo: dict[str, str],
    reconcile_actions: Sequence[str] = (),
) -> str:
    lines: list[str] = []
    if reconcile_actions:
        lines.append("### Kanban Merge Queue & Circuit Breaker Actions")
        lines.extend(reconcile_actions)
    if failures_by_repo:
        if lines:
            lines.append("")
        lines.append("### New Gitea CI Failures")
        for repo, runs in sorted(failures_by_repo.items()):
            for run in runs:
                rid = run.get("id", "?")
                status = run_conclusion(run) or "failed"
                title = run.get("display_title") or run.get("title") or "(untitled)"
                branch = run.get("head_branch") or "?"
                sha = str(run.get("head_sha") or "")[:7]
                url = run.get("html_url") or ""
                lines.append(
                    f"- **{repo}** run #{rid} (`{status}` on `{branch}` @ `{sha}`): {title}"
                    + (f" ({url})" if url else "")
                )
    if pulls_by_repo:
        if lines:
            lines.append("")
        lines.append("### New or Updated Open PRs")
        for repo, prs in sorted(pulls_by_repo.items()):
            for pr in prs:
                num = pr.get("number") or pr.get("id") or "?"
                title = pr.get("title") or "(untitled)"
                user = (pr.get("user") or {}).get("login") or "?"
                url = pr.get("html_url") or ""
                lines.append(f"- **{repo}** PR #{num} by `{user}`: {title}" + (f" ({url})" if url else ""))
    if errors_by_repo:
        if lines:
            lines.append("")
        lines.append("### Gitea Watch Errors")
        for repo, err in sorted(errors_by_repo.items()):
            lines.append(f"- **{repo}**: {err}")
    return "\n".join(lines).strip()


def run_watch(
    repos: Sequence[str],
    state_path: Path,
    fetcher: Callable[[str], dict[str, Any]] = fetch_repo,
    report_initial: bool = False,
    *,
    state_root: Path | None = None,
    health_path: Path | None = None,
    pr_status_fetcher: Callable[[str, int], dict[str, Any]] = fetch_pr_status,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    board_repos: Mapping[str, str] | None = None,
    now_ts: float | None = None,
) -> str:
    if not repos:
        return ""

    loaded, ok = load_json_state(state_path)
    first_run = not (ok and loaded is not None and isinstance(loaded.get("repos"), dict))
    next_repos: dict[str, Any] = dict(loaded["repos"]) if not first_run and loaded else {}
    failures_by_repo: dict[str, list[dict[str, Any]]] = {}
    pulls_by_repo: dict[str, list[dict[str, Any]]] = {}
    errors_by_repo: dict[str, str] = {}
    repos_health: dict[str, dict[str, Any]] = {}
    prev_main_states: dict[str, str] = {}
    open_pulls_by_repo: dict[str, list[dict[str, Any]]] = {}

    for repo in repos:
        try:
            data = fetcher(repo)
        except Exception as exc:
            errors_by_repo[repo] = str(exc)
            continue
        prev = next_repos.get(repo, {})
        prev_main_states[repo] = str(prev.get("main_state") or "unknown")
        updated_state, new_failures, changed_pulls = diff_repo_state(data, prev)
        next_repos[repo] = updated_state
        if isinstance(data.get("main_health"), dict):
            repos_health[repo] = data["main_health"]
        open_pulls_by_repo[repo] = [p for p in (data.get("pulls") or []) if isinstance(p, dict)]
        if new_failures:
            failures_by_repo[repo] = new_failures
        if changed_pulls:
            pulls_by_repo[repo] = changed_pulls

    save_json_state(state_path, {"repos": next_repos})

    reconcile_actions: list[str] = []
    if state_root is not None:
        reconcile_actions.extend(
            reconcile_queued_merges(
                state_root,
                pr_fetcher=pr_status_fetcher,
                kanban_runner=kanban_runner,
            )
        )
        effective_health = health_path or (state_root / "state" / "gitea-main-health.json")
        if repos_health:
            reconcile_actions.extend(
                reconcile_main_circuit_breaker(
                    state_root,
                    effective_health,
                    repos_health,
                    prev_main_states,
                    open_pulls_by_repo,
                    board_repos=board_repos,
                    kanban_runner=kanban_runner,
                    now_ts=now_ts,
                )
            )

    if first_run and not report_initial and not errors_by_repo and not reconcile_actions:
        return ""
    return format_report(failures_by_repo, pulls_by_repo, errors_by_repo, reconcile_actions=reconcile_actions)


def _build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="gitea-ci-watch",
        description="Watch Gitea Actions failures, reconcile queued-for-CI Kanban cards, and enforce red-main circuit breaking.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    repos = env_csv("HERMES_GITEA_WATCH_REPOS")
    out = run_watch(
        repos=repos,
        state_path=paths.state_file("gitea-ci-watch.json"),
        report_initial=env_flag("HERMES_CI_WATCH_REPORT_INITIAL"),
        state_root=paths.state_root,
        health_path=paths.state_root / "state" / "gitea-main-health.json",
    )
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
