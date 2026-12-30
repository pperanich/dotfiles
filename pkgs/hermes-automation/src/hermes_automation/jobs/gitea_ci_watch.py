"""Zero-token Gitea CI failure, queued-merge Kanban reconciler, and red-main circuit breaker."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from hermes_automation.config import HermesPaths, env_csv, env_flag
from hermes_automation.gitea import GiteaClient
from hermes_automation.hermes_store import (
    load_board_repos,
    open_sqlite_ro,
    query_active_kanban_tasks,
    query_board_tasks,
    query_marked_kanban_tasks,
)
from hermes_automation.state import load_json_state, save_json_state

BAD_STATUSES = frozenset({"failure", "timed_out"})
FAILED_CI_STATES = frozenset({"failure", "error"})
QUEUED_MERGE_PREFIX = "<!-- hermes-queued-merge:"
TRACKS_MARKER_PREFIX = "<!-- hermes-tracks:"
RED_MAIN_PAUSE_PREFIX = "<!-- hermes-red-main-pause:"
DEFAULT_GITEA_BASE_URL = "https://gitea.prestonperanich.com"
MAX_STATE_ENTRIES = 500
MAX_OUTDATED_REFRESHES = 3
OPEN_PR_PRIORITY_FLOOR = 150
_DRAFT_TITLE_PREFIXES = ("wip:", "[wip]", "draft:")

_QUEUED_MERGE_RE = re.compile(
    r"<!--\s*hermes-queued-merge:\s*repo=([^\s]+)\s+pr=(\d+)\s+sha=([0-9a-fA-F]{7,40})(?:\s+implementer=([^\s]+))?\s*-->"
)
_TRACKS_MARKER_RE = re.compile(r"<!--\s*hermes-tracks:\s*([^>]+?)\s*-->")
_KV_RE = re.compile(r"([a-z_]+)=([^\s]+)")
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_TASK_ID_RE = re.compile(r"\b(t_[0-9a-f]{8})\b")
_RED_MAIN_PAUSE_RE = re.compile(r"<!--\s*hermes-red-main-pause:\s*repo=([^\s]+)(?:\s+sha=([^\s]+))?\s*-->")
_CI_FIX_TITLE_RE = re.compile(
    r"(?i)(?:^ci(?:\([^)]+\))?:|^fix\s*\(ci\):|\bfix\s+(?:ci|gitea|runner|workflow)\b|\bci\s+parity\b)"
)

DEFAULT_REPO_PROFILES: dict[str, str] = {
    "pperanich/ferro": "ferro",
    "pperanich/feed-me": "feedme",
    "pperanich/fuji-recipe-lab": "brightframe",
    "pperanich/passage": "passage",
    "pperanich/golf-swing-coach": "golfcoach",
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


def _resolve_gitea_base_url(gitea_base_url: str | None = None) -> str:
    raw = (gitea_base_url or os.environ.get("HERMES_GITEA_URL") or DEFAULT_GITEA_BASE_URL).strip()
    return raw.rstrip("/")


def canonical_pr_url(repo: str, pr_number: int, gitea_base_url: str | None = None) -> str:
    """Build and validate a canonical first-party Gitea PR URL."""
    if not _REPO_SLUG_RE.match(repo):
        raise ValueError(f"invalid repository slug: {repo!r}")
    if pr_number <= 0:
        raise ValueError(f"invalid PR number: {pr_number!r}")
    base = _resolve_gitea_base_url(gitea_base_url)
    return f"{base}/{repo}/pulls/{pr_number}"


def parse_tracks_markers(text: str) -> list[dict[str, Any]]:
    """Parse all ``<!-- hermes-tracks: ... -->`` markers in *text*."""
    results: list[dict[str, Any]] = []
    for match in _TRACKS_MARKER_RE.finditer(text):
        pairs = dict(_KV_RE.findall(match.group(1)))
        repo = pairs.get("repo", "").strip()
        if not _REPO_SLUG_RE.match(repo):
            continue
        pr_raw = pairs.get("pr", "").strip()
        pr_num: int | None = None
        if pr_raw.isdigit() and int(pr_raw) > 0:
            pr_num = int(pr_raw)
        commit = pairs.get("commit", "").strip().lower()
        if commit and not re.fullmatch(r"[0-9a-f]{7,40}", commit):
            commit = ""
        if pr_num is None and not commit:
            continue
        auto_complete = pairs.get("auto_complete", "").strip().lower() in {"1", "true", "yes"}
        results.append(
            {
                "repo": repo,
                "pr_number": pr_num,
                "commit": commit,
                "auto_complete": auto_complete,
            }
        )
    return results


def extract_canonical_pr_urls(text: str, gitea_base_url: str | None = None) -> list[tuple[str, int]]:
    """Extract canonical first-party Gitea ``(repo, pr_number)`` pairs from *text*."""
    base = _resolve_gitea_base_url(gitea_base_url)
    host = urlparse(base).hostname or ""
    if not host:
        return []
    pattern = re.compile(
        rf"https?://{re.escape(host)}(?::\d+)?/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pulls/(\d+)\b",
        re.IGNORECASE,
    )
    found: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for match in pattern.finditer(text):
        pair = (match.group(1), int(match.group(2)))
        if pair[1] > 0 and pair not in seen:
            seen.add(pair)
            found.append(pair)
    return found


def _is_contract_rejection(error_text: str, completion_contract: str) -> bool:
    low = error_text.lower()
    if any(tok in low for tok in ("pr acceptance", "published_pr", "completion contract")):
        return True
    contract = completion_contract.strip().lower()
    return bool(contract and contract not in {"local-only", "none"})


def _prune_state_map(mapping: dict[str, Any], max_entries: int = MAX_STATE_ENTRIES) -> dict[str, Any]:
    if len(mapping) <= max_entries:
        return mapping
    items = sorted(mapping.items(), key=lambda kv: str(kv[1]))
    return dict(items[-max_entries:])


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

    main_commits: list[dict[str, str]] = []
    try:
        commits_raw = api.get_json(f"/api/v1/repos/{repo}/commits?sha=main&limit=20", timeout=15.0)
        if isinstance(commits_raw, list):
            for entry in commits_raw:
                if not isinstance(entry, dict):
                    continue
                sha = str(entry.get("sha") or "").strip()
                commit_obj = entry.get("commit") if isinstance(entry.get("commit"), dict) else {}
                msg = str(commit_obj.get("message") or entry.get("message") or "").strip()
                if sha:
                    main_commits.append(
                        {
                            "sha": sha,
                            "message": msg,
                            "html_url": str(entry.get("html_url") or ""),
                        }
                    )
    except Exception:
        pass

    return {"runs": runs, "pulls": pulls, "main_health": main_health, "main_commits": main_commits}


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
        "base_ref": str((pr.get("base") or {}).get("ref") or "main").strip(),
        "merge_base": str(pr.get("merge_base") or "").strip(),
        "title": str(pr.get("title") or "").strip(),
        "merge_commit_sha": str(pr.get("merge_commit_sha") or "").strip(),
        "html_url": str(pr.get("html_url") or ""),
        "ci_state": ci_state,
        "failed_contexts": failed_contexts,
    }


def refresh_outdated_queued_pr(
    repo: str,
    pr_number: int,
    *,
    title: str | None = None,
    client: GiteaClient | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    mergeable_poll_attempts: int = 5,
    mergeable_poll_delay: float = 1.5,
) -> dict[str, Any]:
    """Cancel stale auto-merge, merge base into an outdated PR branch, and re-queue auto-merge."""
    api = client or GiteaClient.from_env()
    try:
        api.delete(f"/api/v1/repos/{repo}/pulls/{pr_number}/merge", ignore_not_found=True, timeout=20.0)
        api.post_empty(f"/api/v1/repos/{repo}/pulls/{pr_number}/update?style=merge", timeout=30.0)
        pr = api.get_json(f"/api/v1/repos/{repo}/pulls/{pr_number}", timeout=15.0)
    except Exception as exc:
        return {"ok": False, "conflict": "conflict" in str(exc).lower(), "error": str(exc)}
    if not isinstance(pr, dict):
        return {"ok": False, "conflict": False, "error": f"unexpected PR payload for {repo}#{pr_number}"}

    # Gitea recalculates mergeability asynchronously after POST /update; poll before treating False as a conflict.
    attempts = max(1, int(mergeable_poll_attempts))
    for _ in range(attempts - 1):
        if pr.get("mergeable") is True:
            break
        if mergeable_poll_delay > 0:
            sleep_fn(mergeable_poll_delay)
        try:
            polled = api.get_json(f"/api/v1/repos/{repo}/pulls/{pr_number}", timeout=15.0)
        except Exception as exc:
            return {"ok": False, "conflict": False, "error": str(exc)}
        if isinstance(polled, dict):
            pr = polled

    new_sha = str((pr.get("head") or {}).get("sha") or "").strip()
    if pr.get("mergeable") is not True:
        return {
            "ok": False,
            "conflict": False,
            "head_sha": new_sha,
            "error": f"Gitea mergeability still pending after updating {repo}#{pr_number} onto base",
        }
    if not new_sha:
        return {"ok": False, "conflict": False, "error": "refreshed PR missing head sha"}
    payload: dict[str, Any] = {
        "Do": "squash",
        "head_commit_id": new_sha,
        "merge_when_checks_succeed": True,
        "delete_branch_after_merge": True,
        "force_merge": False,
    }
    clean_title = str(title or pr.get("title") or "").strip()
    if clean_title:
        payload["MergeTitleField"] = clean_title
    try:
        api.post_json(f"/api/v1/repos/{repo}/pulls/{pr_number}/merge", payload, timeout=30.0)
    except Exception as exc:
        return {"ok": False, "conflict": False, "head_sha": new_sha, "error": str(exc)}
    return {"ok": True, "head_sha": new_sha}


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


def _complete_merged_card(
    runner: Callable[[str, Sequence[str]], tuple[bool, str]],
    *,
    board: str,
    card_id: str,
    status: str,
    repo: str,
    pr_num: int,
    sha7: str,
    merged_sha: str,
    completion_contract: str,
    contract_blocked_state: dict[str, Any] | None,
    gitea_base_url: str | None,
    now_ts: float,
) -> str | None:
    """Attempt contract-aware completion for a merged Gitea PR; fail closed on rejection."""
    try:
        pr_url = canonical_pr_url(repo, pr_num, gitea_base_url)
    except ValueError as exc:
        return f"- `[{board}]` #{card_id}: refused invalid PR URL ({exc})"
    block_key = f"{board}:{card_id}:{repo}#{pr_num}:{sha7}"
    if contract_blocked_state is not None and block_key in contract_blocked_state:
        return None
    if status == "scheduled":
        ok_u, err_u = runner(board, ["unblock", card_id, "--reason", f"Merged {repo}#{pr_num}"])
        if not ok_u:
            return f"- `[{board}]` #{card_id}: failed unblock before complete ({err_u})"
    metadata_json = json.dumps(
        {"published_pr": pr_url, "merged_sha": merged_sha or sha7},
        sort_keys=True,
    )
    cmd = [
        "complete",
        "--force",
        card_id,
        "--metadata",
        metadata_json,
        "--result",
        f"Merged PR #{pr_num} ({sha7}) on {repo}",
    ]
    ok_c, err_c = runner(board, cmd)
    if ok_c:
        if contract_blocked_state is not None:
            for key in [k for k in contract_blocked_state if k.startswith(f"{board}:{card_id}:")]:
                contract_blocked_state.pop(key, None)
        return f"- Completed `[{board}]` #{card_id}: `{repo}` PR #{pr_num} merged (`{sha7}`)"
    if _is_contract_rejection(err_c, completion_contract):
        if contract_blocked_state is not None:
            contract_blocked_state[block_key] = int(now_ts)
        runner(
            board,
            [
                "comment",
                card_id,
                (
                    f"Merged PR #{pr_num} ({sha7}) on {repo} ({pr_url}), but completion failed closed "
                    f"under the PR acceptance contract ({err_c}). Native Gitea PR acceptance "
                    "(hermes card t_89c4140d) or manual operator closure is required."
                ),
            ],
        )
        return (
            f"- Contract-blocked `[{board}]` #{card_id}: `{repo}` PR #{pr_num} merged (`{sha7}`), "
            f"failed closed awaiting native Gitea PR acceptance (`{err_c}`)"
        )
    return f"- Failed completing `[{board}]` #{card_id} after merge: {err_c}"


def _reopen_queued_card(
    runner: Callable[[str, Sequence[str]], tuple[bool, str]],
    *,
    board: str,
    card_id: str,
    status: str,
    assignee: str,
    implementer: str,
    reason: str,
) -> tuple[bool, str]:
    """Return a queued-merge card to its implementer in ready (never resuming review)."""
    if implementer and implementer != assignee:
        runner(board, ["assign", card_id, implementer])
    if status == "blocked":
        # promote moves blocked -> ready directly; unblock resumes 'review' and crashes implementers on sdlc-review.
        ok, err = runner(board, ["promote", card_id, reason])
        if ok:
            return True, err
        if "unsatisfied parent" not in err.lower():
            return False, err
    return runner(board, ["unblock", card_id, "--reason", reason])


def reconcile_queued_merges(
    state_root: Path,
    *,
    pr_fetcher: Callable[[str, int], dict[str, Any]] = fetch_pr_status,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    repo_profiles: Mapping[str, str] = DEFAULT_REPO_PROFILES,
    contract_blocked_state: dict[str, Any] | None = None,
    noticed_state: dict[str, Any] | None = None,
    main_shas_by_repo: Mapping[str, str] | None = None,
    branch_refresher: Callable[..., dict[str, Any]] | None = None,
    refresh_counts_state: dict[str, Any] | None = None,
    max_outdated_refreshes: int = MAX_OUTDATED_REFRESHES,
    gitea_base_url: str | None = None,
    now_ts: float | None = None,
) -> list[str]:
    """Reconcile Kanban cards parked in blocked/scheduled waiting on Gitea queued_for_ci merges."""
    now = time.time() if now_ts is None else now_ts
    runner = kanban_runner or (lambda b, a: default_kanban_runner(b, a, state_root=state_root))
    refresher = branch_refresher or refresh_outdated_queued_pr
    refreshes = refresh_counts_state if refresh_counts_state is not None else {}
    noticed = noticed_state if noticed_state is not None else {}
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
            refreshes.pop(f"{repo}#{pr_num}", None)
            msg = _complete_merged_card(
                runner,
                board=task.board,
                card_id=task.card_id,
                status=task.status,
                repo=repo,
                pr_num=pr_num,
                sha7=sha7,
                merged_sha=str(info.get("merge_commit_sha") or info.get("head_sha") or marker_sha),
                completion_contract=task.completion_contract,
                contract_blocked_state=contract_blocked_state,
                gitea_base_url=gitea_base_url,
                now_ts=now,
            )
            if msg:
                actions.append(msg)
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
            ok_u, err_u = _reopen_queued_card(
                runner,
                board=task.board,
                card_id=task.card_id,
                status=task.status,
                assignee=task.assignee,
                implementer=implementer,
                reason=reason,
            )
            if ok_u:
                actions.append(
                    f"- Reopened `[{task.board}]` #{task.card_id} -> `{implementer}`: `{repo}` PR #{pr_num} ({'; '.join(detail_parts)})"
                )
            else:
                actions.append(f"- Failed reopening `[{task.board}]` #{task.card_id}: {err_u}")
            continue

        # Auto-refresh green queued PRs held behind main by block_on_outdated_branch=true.
        merge_base = str(info.get("merge_base") or "").strip().lower()
        main_tip = str((main_shas_by_repo or {}).get(repo) or info.get("base_sha") or "").strip().lower()
        if (
            ci_state == "success"
            and mergeable is not False
            and merge_base
            and main_tip
            and not (merge_base.startswith(main_tip[:12]) or main_tip.startswith(merge_base[:12]))
        ):
            refresh_key = f"{repo}#{pr_num}"
            prior_refreshes = int(refreshes.get(refresh_key) or 0)
            implementer = (
                parsed.get("implementer") or task.implementer or repo_profiles.get(repo) or task.board
            )
            if prior_refreshes >= max_outdated_refreshes:
                reason = (
                    f"Reopened from queued_for_ci on {repo}#{pr_num} ({sha7}): branch stayed outdated "
                    f"behind main after {prior_refreshes} automatic refresh(es)"
                )
                ok_u, err_u = _reopen_queued_card(
                    runner,
                    board=task.board,
                    card_id=task.card_id,
                    status=task.status,
                    assignee=task.assignee,
                    implementer=implementer,
                    reason=reason,
                )
                if ok_u:
                    actions.append(
                        f"- Reopened `[{task.board}]` #{task.card_id} -> `{implementer}`: "
                        f"`{repo}` PR #{pr_num} exceeded {max_outdated_refreshes} outdated-branch refreshes"
                    )
                else:
                    actions.append(f"- Failed reopening `[{task.board}]` #{task.card_id}: {err_u}")
                continue

            res = refresher(repo, pr_num, title=info.get("title"))
            if res.get("ok") and res.get("head_sha"):
                new_sha = str(res["head_sha"]).strip()
                new_sha7 = new_sha[:7]
                refreshes[refresh_key] = prior_refreshes + 1
                impl_part = f" implementer={implementer}" if implementer else ""
                marker = f"<!-- hermes-queued-merge: repo={repo} pr={pr_num} sha={new_sha}{impl_part} -->"
                runner(
                    task.board,
                    [
                        "comment",
                        task.card_id,
                        (
                            f"Auto-updated outdated queued PR #{pr_num} on {repo} onto main "
                            f"({sha7} -> {new_sha7}, refresh {prior_refreshes + 1}/{max_outdated_refreshes}) "
                            f"and re-queued auto-merge. {marker}"
                        ),
                    ],
                )
                if task.status == "blocked":
                    runner(
                        task.board,
                        [
                            "schedule",
                            task.card_id,
                            f"Waiting on Gitea CI auto-merge for {repo}#{pr_num} ({new_sha7}) {marker}",
                        ],
                    )
                actions.append(
                    f"- Refreshed outdated queued PR `[{task.board}]` #{task.card_id}: "
                    f"`{repo}` PR #{pr_num} ({sha7} -> `{new_sha7}`)"
                )
                continue

            err_detail = str(res.get("error") or "branch update failed")
            if res.get("conflict"):
                reason = f"Reopened from queued_for_ci on {repo}#{pr_num} ({sha7}): {err_detail}"
                ok_u, err_u = _reopen_queued_card(
                    runner,
                    board=task.board,
                    card_id=task.card_id,
                    status=task.status,
                    assignee=task.assignee,
                    implementer=implementer,
                    reason=reason,
                )
                if ok_u:
                    actions.append(
                        f"- Reopened `[{task.board}]` #{task.card_id} -> `{implementer}`: "
                        f"`{repo}` PR #{pr_num} (branch refresh conflict)"
                    )
                else:
                    actions.append(f"- Failed reopening `[{task.board}]` #{task.card_id}: {err_u}")
                continue
            actions.append(
                f"- Refresh failed for outdated queued PR `[{task.board}]` #{task.card_id} "
                f"(`{repo}`#{pr_num}): {err_detail}"
            )
            continue

        # Pending CI: park blocked cards into scheduled so they stay out of the human blocked column.
        if task.status == "blocked":
            impl_part = f" implementer={parsed['implementer']}" if parsed.get("implementer") else ""
            marker = (
                f"<!-- hermes-queued-merge: repo={repo} pr={pr_num} "
                f"sha={info.get('head_sha') or marker_sha}{impl_part} -->"
            )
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

    # Alert once when a triage-demoted card's queued PR has merged so children are not stranded in todo.
    for task in query_marked_kanban_tasks(
        state_root,
        statuses=("triage",),
        marker_prefix=QUEUED_MERGE_PREFIX,
    ):
        parsed = parse_queued_merge_marker(task.marker_text)
        if not parsed:
            continue
        repo = parsed["repo"]
        pr_num = parsed["pr_number"]
        nkey = f"triage-merged:{task.board}:{task.card_id}:{repo}#{pr_num}"
        if nkey in noticed:
            continue
        try:
            info = pr_fetcher(repo, pr_num)
        except Exception:
            continue
        if not info or not info.get("merged"):
            continue
        noticed[nkey] = int(now)
        sha7 = str(info.get("merge_commit_sha") or info.get("head_sha") or parsed["sha"])[:7] or "merged"
        pr_url = canonical_pr_url(repo, pr_num, gitea_base_url)
        runner(
            task.board,
            [
                "comment",
                task.card_id,
                (
                    f"Queued PR #{pr_num} on {repo} merged ({sha7}, {pr_url}), but this card was demoted "
                    "to triage and cannot auto-complete. Move out of triage and close to unblock dependent cards."
                ),
            ],
        )
        actions.append(
            f"- Alert `[{task.board}]` #{task.card_id} (`triage`): queued `{repo}` PR #{pr_num} merged (`{sha7}`); "
            "close manually to unblock children"
        )

    return actions


def reconcile_tracked_cards(
    state_root: Path,
    *,
    watched_repos_commits: Mapping[str, Sequence[Mapping[str, Any]]] = (),  # type: ignore[assignment]
    pr_fetcher: Callable[[str, int], dict[str, Any]] = fetch_pr_status,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    noticed_state: dict[str, Any] | None = None,
    contract_blocked_state: dict[str, Any] | None = None,
    gitea_base_url: str | None = None,
    now_ts: float | None = None,
) -> list[str]:
    """Reconcile active Kanban cards referencing merged Gitea PRs or main commits."""
    now = time.time() if now_ts is None else now_ts
    commits_map = dict(watched_repos_commits) if isinstance(watched_repos_commits, Mapping) else {}
    runner = kanban_runner or (lambda b, a: default_kanban_runner(b, a, state_root=state_root))
    noticed = noticed_state if noticed_state is not None else {}
    actions: list[str] = []
    pr_cache: dict[tuple[str, int], dict[str, Any] | None] = {}

    def _get_pr(repo: str, pr_num: int) -> dict[str, Any] | None:
        key = (repo, pr_num)
        if key not in pr_cache:
            try:
                pr_cache[key] = pr_fetcher(repo, pr_num)
            except Exception:
                pr_cache[key] = None
        return pr_cache[key]

    queued_pairs: set[tuple[str, str, str, int]] = set()
    for qtask in query_marked_kanban_tasks(
        state_root, statuses=("blocked", "scheduled"), marker_prefix=QUEUED_MERGE_PREFIX
    ):
        parsed_q = parse_queued_merge_marker(qtask.marker_text)
        if parsed_q:
            queued_pairs.add((qtask.board, qtask.card_id, parsed_q["repo"], parsed_q["pr_number"]))

    active_tasks = query_active_kanban_tasks(state_root)
    tasks_by_id: dict[str, list[Any]] = {}
    for task in active_tasks:
        tasks_by_id.setdefault(task.card_id, []).append(task)
        combined_text = "\n".join([task.body, task.result, *task.comments])
        handled_prs: set[tuple[str, int]] = set()

        for marker in parse_tracks_markers(combined_text):
            repo = marker["repo"]
            pr_num = marker["pr_number"]
            commit_prefix = marker["commit"]
            auto_complete = bool(marker["auto_complete"])

            if pr_num is not None:
                if (task.board, task.card_id, repo, pr_num) in queued_pairs:
                    handled_prs.add((repo, pr_num))
                    continue
                handled_prs.add((repo, pr_num))
                info = _get_pr(repo, pr_num)
                if not info or not info.get("merged"):
                    continue
                sha7 = str(info.get("merge_commit_sha") or info.get("head_sha") or "")[:7] or "merged"
                if auto_complete:
                    msg = _complete_merged_card(
                        runner,
                        board=task.board,
                        card_id=task.card_id,
                        status=task.status,
                        repo=repo,
                        pr_num=pr_num,
                        sha7=sha7,
                        merged_sha=str(info.get("merge_commit_sha") or info.get("head_sha") or ""),
                        completion_contract=task.completion_contract,
                        contract_blocked_state=contract_blocked_state,
                        gitea_base_url=gitea_base_url,
                        now_ts=now,
                    )
                    if msg:
                        actions.append(msg)
                else:
                    nkey = f"pr:{task.board}:{task.card_id}:{repo}#{pr_num}"
                    if nkey not in noticed:
                        noticed[nkey] = int(now)
                        pr_url = canonical_pr_url(repo, pr_num, gitea_base_url)
                        runner(
                            task.board,
                            [
                                "comment",
                                task.card_id,
                                (
                                    f"Tracked PR #{pr_num} on {repo} is merged ({sha7}, {pr_url}). "
                                    "Verify whether this card can be closed or updated."
                                ),
                            ],
                        )
                        actions.append(
                            f"- Reconcile `[{task.board}]` #{task.card_id}: tracked `{repo}` PR #{pr_num} merged (`{sha7}`)"
                        )

            if commit_prefix:
                matched_commit = next(
                    (
                        c
                        for c in commits_map.get(repo, ())
                        if isinstance(c, Mapping)
                        and str(c.get("sha") or "").lower().startswith(commit_prefix)
                    ),
                    None,
                )
                if matched_commit is None:
                    continue
                csha7 = str(matched_commit.get("sha") or commit_prefix)[:7]
                nkey = f"commit:{task.board}:{task.card_id}:{repo}@{csha7}"
                if auto_complete:
                    if task.status == "scheduled":
                        runner(
                            task.board,
                            ["unblock", task.card_id, "--reason", f"Commit {csha7} landed on {repo} main"],
                        )
                    ok_c, err_c = runner(
                        task.board,
                        [
                            "complete",
                            "--force",
                            task.card_id,
                            "--result",
                            f"Landed commit {csha7} on {repo} main",
                        ],
                    )
                    if ok_c:
                        actions.append(
                            f"- Completed `[{task.board}]` #{task.card_id}: `{repo}` commit `{csha7}` landed on `main`"
                        )
                    elif nkey not in noticed:
                        noticed[nkey] = int(now)
                        actions.append(
                            f"- Failed completing `[{task.board}]` #{task.card_id} for commit `{csha7}`: {err_c}"
                        )
                elif nkey not in noticed:
                    noticed[nkey] = int(now)
                    runner(
                        task.board,
                        [
                            "comment",
                            task.card_id,
                            (
                                f"Tracked commit {csha7} landed on {repo} main. "
                                "Verify whether this card can be closed or updated."
                            ),
                        ],
                    )
                    actions.append(
                        f"- Reconcile `[{task.board}]` #{task.card_id}: tracked `{repo}` commit `{csha7}` landed on `main`"
                    )

        for repo, pr_num in extract_canonical_pr_urls(combined_text, gitea_base_url):
            if (repo, pr_num) in handled_prs or (task.board, task.card_id, repo, pr_num) in queued_pairs:
                continue
            info = _get_pr(repo, pr_num)
            if not info or not info.get("merged"):
                continue
            sha7 = str(info.get("merge_commit_sha") or info.get("head_sha") or "")[:7] or "merged"
            nkey = f"pr:{task.board}:{task.card_id}:{repo}#{pr_num}"
            if nkey in noticed:
                continue
            noticed[nkey] = int(now)
            pr_url = canonical_pr_url(repo, pr_num, gitea_base_url)
            runner(
                task.board,
                [
                    "comment",
                    task.card_id,
                    (
                        f"Referenced PR #{pr_num} on {repo} is merged ({sha7}, {pr_url}). "
                        "Verify whether this card is complete or still waiting on verification/deploy."
                    ),
                ],
            )
            actions.append(
                f"- Reconcile `[{task.board}]` #{task.card_id}: referenced `{repo}` PR #{pr_num} merged (`{sha7}`)"
            )

    for repo, commits in sorted(commits_map.items()):
        for entry in commits:
            if not isinstance(entry, Mapping):
                continue
            sha = str(entry.get("sha") or "").strip()
            msg = str(entry.get("message") or "").strip()
            if not sha or not msg:
                continue
            sha7 = sha[:7]
            first_line = msg.splitlines()[0][:140]
            for tid in sorted(set(_TASK_ID_RE.findall(msg))):
                for task in tasks_by_id.get(tid, ()):
                    nkey = f"commit:{task.board}:{task.card_id}:{repo}@{sha7}"
                    if nkey in noticed:
                        continue
                    noticed[nkey] = int(now)
                    runner(
                        task.board,
                        [
                            "comment",
                            task.card_id,
                            (
                                f"Commit {sha7} on {repo} main references {task.card_id}: "
                                f'"{first_line}". Verify and close or update this card.'
                            ),
                        ],
                    )
                    actions.append(
                        f"- Reconcile `[{task.board}]` #{task.card_id}: commit `{sha7}` on `{repo}` `main` references `{task.card_id}`"
                    )

    return actions


def _is_non_draft_open_pr(pr: Mapping[str, Any]) -> bool:
    if pr.get("draft"):
        return False
    title = str(pr.get("title") or "").strip().lower()
    if title.startswith(_DRAFT_TITLE_PREFIXES):
        return False
    try:
        return int(pr.get("number") or 0) > 0
    except (TypeError, ValueError):
        return False


def _summarize_non_draft_open_prs(pulls: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for pr in pulls:
        if not isinstance(pr, Mapping) or not _is_non_draft_open_pr(pr):
            continue
        items.append(
            {
                "number": int(pr["number"]),
                "title": str(pr.get("title") or "").strip(),
                "branch": str((pr.get("head") or {}).get("ref") or "").strip(),
            }
        )
    items.sort(key=lambda item: item["number"])
    return items


def _extract_pr_num_from_payload(raw: Any, repo: str) -> int | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    sources = [data]
    if isinstance(data.get("metadata"), dict):
        sources.insert(0, data["metadata"])
    for src in sources:
        src_repo = str(src.get("repo") or "").strip()
        if src_repo and src_repo.lower() != repo.lower():
            continue
        raw_num = src.get("pr_number") or src.get("pr")
        try:
            num = int(raw_num) if raw_num is not None else 0
        except (TypeError, ValueError):
            num = 0
        if num > 0:
            return num
    return None


def reconcile_open_pr_priorities(
    state_root: Path,
    open_pulls_by_repo: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    board_repos: Mapping[str, str] | None = None,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    gitea_base_url: str | None = None,
    priority_floor: int = OPEN_PR_PRIORITY_FLOOR,
) -> list[str]:
    """Ensure ready cards with open non-draft PRs outrank fresh work in the dispatcher queue."""
    runner = kanban_runner or (lambda b, a: default_kanban_runner(b, a, state_root=state_root))
    mapping = dict(board_repos) if board_repos is not None else load_board_repos(state_root)
    actions: list[str] = []

    for repo, pulls in sorted(open_pulls_by_repo.items()):
        board = mapping.get(repo)
        if not board:
            continue
        non_draft = _summarize_non_draft_open_prs(pulls)
        if not non_draft:
            continue
        open_pr_nums = {int(item["number"]) for item in non_draft}
        branch_to_pr = {
            str(item["branch"]): int(item["number"])
            for item in non_draft
            if item["branch"] and item["branch"] not in {"main", "master"}
        }
        db_path = state_root / "kanban" / "boards" / board / "kanban.db"
        if not db_path.is_file():
            continue

        to_boost: list[tuple[str, int, int]] = []
        try:
            with open_sqlite_ro(db_path) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "tasks" not in tables:
                    continue
                tcols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
                if not {"id", "status", "priority"}.issubset(tcols):
                    continue
                br_expr = "branch_name" if "branch_name" in tcols else "''"
                res_expr = "result" if "result" in tcols else "''"
                meta_expr = "metadata" if "metadata" in tcols else "NULL"
                rows = conn.execute(
                    f"SELECT id, priority, {br_expr}, {res_expr}, {meta_expr} "
                    "FROM tasks WHERE status = 'ready' ORDER BY id ASC"
                ).fetchall()

                has_comments = "task_comments" in tables
                comment_body_col = ""
                comment_author_col = ""
                if has_comments:
                    ccols = {row[1] for row in conn.execute("PRAGMA table_info(task_comments)")}
                    comment_body_col = (
                        "body" if "body" in ccols else ("content" if "content" in ccols else "")
                    )
                    comment_author_col = "author" if "author" in ccols else ""

                has_events = "task_events" in tables
                ev_kind_col = ""
                ev_payload_col = ""
                if has_events:
                    ecols = {row[1] for row in conn.execute("PRAGMA table_info(task_events)")}
                    ev_kind_col = (
                        "kind" if "kind" in ecols else ("event_type" if "event_type" in ecols else "")
                    )
                    ev_payload_col = "payload" if "payload" in ecols else ("data" if "data" in ecols else "")

                for tid_raw, pri_raw, br_raw, res_raw, meta_raw in rows:
                    tid = str(tid_raw)
                    try:
                        cur_pri = int(pri_raw) if pri_raw is not None else 0
                    except (TypeError, ValueError):
                        cur_pri = 0
                    if cur_pri >= priority_floor:
                        continue

                    matched_pr: int | None = None
                    br = str(br_raw or "").strip()
                    if br and not br.startswith("wt/") and br in branch_to_pr:
                        matched_pr = branch_to_pr[br]

                    if matched_pr is None:
                        meta_pr = _extract_pr_num_from_payload(meta_raw, repo)
                        if meta_pr in open_pr_nums:
                            matched_pr = meta_pr

                    if matched_pr is None and has_events and ev_kind_col and ev_payload_col:
                        ev_rows = conn.execute(
                            f"SELECT {ev_payload_col} FROM task_events "
                            f"WHERE task_id = ? AND lower({ev_kind_col}) IN ('review_requested', 'changes_requested') "
                            "ORDER BY rowid DESC LIMIT 6",
                            (tid,),
                        ).fetchall()
                        for (payload_raw,) in ev_rows:
                            ev_pr = _extract_pr_num_from_payload(payload_raw, repo)
                            if ev_pr in open_pr_nums:
                                matched_pr = ev_pr
                                break

                    if matched_pr is None:
                        signal_texts: list[str] = [str(res_raw or "")]
                        if has_comments and comment_body_col:
                            author_expr = comment_author_col if comment_author_col else "''"
                            crows = conn.execute(
                                f"SELECT {author_expr}, {comment_body_col} FROM task_comments "
                                "WHERE task_id = ? ORDER BY rowid DESC LIMIT 12",
                                (tid,),
                            ).fetchall()
                            for author_raw, body_raw in crows:
                                author = str(author_raw or "").strip().lower()
                                body = str(body_raw or "")
                                if (
                                    author in {"critic", "ops"}
                                    or QUEUED_MERGE_PREFIX in body
                                    or TRACKS_MARKER_PREFIX in body
                                ):
                                    signal_texts.append(body)
                        combined = "\n".join(signal_texts)
                        for marker in parse_tracks_markers(combined):
                            if marker["repo"] == repo and marker["pr_number"] in open_pr_nums:
                                matched_pr = int(marker["pr_number"])
                                break
                        if matched_pr is None:
                            for url_repo, pr_num in extract_canonical_pr_urls(combined, gitea_base_url):
                                if url_repo == repo and pr_num in open_pr_nums:
                                    matched_pr = pr_num
                                    break

                    if matched_pr is not None:
                        to_boost.append((tid, cur_pri, matched_pr))
        except sqlite3.Error:
            continue

        for tid, cur_pri, matched_pr in to_boost:
            ok_e, err_e = runner(board, ["edit", tid, "--priority", str(priority_floor)])
            if ok_e:
                actions.append(
                    f"- Boosted `[{board}]` #{tid} (`{repo}` PR #{matched_pr}) priority "
                    f"`{cur_pri} -> {priority_floor}` so open-PR rework runs before new cards"
                )
            else:
                actions.append(f"- Failed boosting priority on `[{board}]` #{tid}: {err_e}")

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
        non_draft_prs = _summarize_non_draft_open_prs(open_pulls_by_repo.get(repo, ()))
        persisted_repos[repo] = {
            "state": str(info.get("state") or "unknown"),
            "sha": str(info.get("sha") or ""),
            "run_id": info.get("run_id"),
            "run_url": str(info.get("run_url") or ""),
            "open_non_draft_pr_count": len(non_draft_prs),
            "open_non_draft_prs": non_draft_prs,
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
            # Release only cards whose active scheduled wait is a live red-main circuit-breaker pause.
            paused_cards = query_marked_kanban_tasks(
                state_root,
                statuses=("scheduled",),
                marker_prefix=RED_MAIN_PAUSE_PREFIX,
                current_wait_only=True,
            )
            released_ids: list[str] = []
            for card in paused_cards:
                if card.board != board:
                    continue
                if card.scheduled_until or QUEUED_MERGE_PREFIX in card.marker_text:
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
    report_open_prs: bool = False,
    state_root: Path | None = None,
    health_path: Path | None = None,
    pr_status_fetcher: Callable[[str, int], dict[str, Any]] = fetch_pr_status,
    kanban_runner: Callable[[str, Sequence[str]], tuple[bool, str]] | None = None,
    board_repos: Mapping[str, str] | None = None,
    gitea_base_url: str | None = None,
    now_ts: float | None = None,
) -> str:
    if not repos:
        return ""

    loaded, ok = load_json_state(state_path)
    first_run = not (ok and loaded is not None and isinstance(loaded.get("repos"), dict))
    next_repos: dict[str, Any] = dict(loaded["repos"]) if not first_run and loaded else {}
    contract_blocked: dict[str, Any] = (
        dict(loaded["contract_blocked"])
        if ok and loaded and isinstance(loaded.get("contract_blocked"), dict)
        else {}
    )
    reconciled_notices: dict[str, Any] = (
        dict(loaded["reconciled_notices"])
        if ok and loaded and isinstance(loaded.get("reconciled_notices"), dict)
        else {}
    )
    queued_merge_refreshes: dict[str, Any] = (
        dict(loaded["queued_merge_refreshes"])
        if ok and loaded and isinstance(loaded.get("queued_merge_refreshes"), dict)
        else {}
    )
    failures_by_repo: dict[str, list[dict[str, Any]]] = {}
    pulls_by_repo: dict[str, list[dict[str, Any]]] = {}
    errors_by_repo: dict[str, str] = {}
    repos_health: dict[str, dict[str, Any]] = {}
    prev_main_states: dict[str, str] = {}
    open_pulls_by_repo: dict[str, list[dict[str, Any]]] = {}
    main_commits_by_repo: dict[str, list[dict[str, Any]]] = {}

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
        main_commits_by_repo[repo] = [c for c in (data.get("main_commits") or []) if isinstance(c, dict)]
        if new_failures:
            failures_by_repo[repo] = new_failures
        if changed_pulls:
            pulls_by_repo[repo] = changed_pulls

    reconcile_actions: list[str] = []
    if state_root is not None:
        main_shas = {
            repo: str(info.get("sha") or "").strip()
            for repo, info in repos_health.items()
            if str(info.get("sha") or "").strip()
        }
        reconcile_actions.extend(
            reconcile_queued_merges(
                state_root,
                pr_fetcher=pr_status_fetcher,
                kanban_runner=kanban_runner,
                contract_blocked_state=contract_blocked,
                noticed_state=reconciled_notices,
                main_shas_by_repo=main_shas,
                refresh_counts_state=queued_merge_refreshes,
                gitea_base_url=gitea_base_url,
                now_ts=now_ts,
            )
        )
        reconcile_actions.extend(
            reconcile_tracked_cards(
                state_root,
                watched_repos_commits=main_commits_by_repo,
                pr_fetcher=pr_status_fetcher,
                kanban_runner=kanban_runner,
                noticed_state=reconciled_notices,
                contract_blocked_state=contract_blocked,
                gitea_base_url=gitea_base_url,
                now_ts=now_ts,
            )
        )
        if open_pulls_by_repo:
            reconcile_actions.extend(
                reconcile_open_pr_priorities(
                    state_root,
                    open_pulls_by_repo,
                    board_repos=board_repos,
                    kanban_runner=kanban_runner,
                    gitea_base_url=gitea_base_url,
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

    save_json_state(
        state_path,
        {
            "repos": next_repos,
            "contract_blocked": _prune_state_map(contract_blocked),
            "reconciled_notices": _prune_state_map(reconciled_notices),
            "queued_merge_refreshes": _prune_state_map(queued_merge_refreshes),
        },
    )

    if first_run and not report_initial and not errors_by_repo and not reconcile_actions:
        return ""
    return format_report(
        failures_by_repo,
        pulls_by_repo if report_open_prs else {},
        errors_by_repo,
        reconcile_actions=reconcile_actions,
    )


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
        report_open_prs=env_flag("HERMES_CI_WATCH_REPORT_OPEN_PRS"),
        state_root=paths.state_root,
        health_path=paths.state_root / "state" / "gitea-main-health.json",
    )
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
