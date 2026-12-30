"""Zero-token daily and on-demand throughput telemetry (Worker vs Critic vs CI vs Queue dwell)."""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import sqlite3
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hermes_automation.config import HermesPaths
from hermes_automation.gitea import GiteaClient
from hermes_automation.hermes_store import open_sqlite_ro
from hermes_automation.timeutil import parse_timestamp

DEFAULT_WINDOW_HOURS = 24.0
DEFAULT_JOB_SAMPLE_RUNS = 8
DEFAULT_BOARDS: tuple[tuple[str, str], ...] = (
    ("ferro", "pperanich/ferro"),
    ("feed-me", "pperanich/feed-me"),
    ("golf-swing-coach", "pperanich/golf-swing-coach"),
)

_DWELL_STATES = frozenset({"scheduled", "ready", "running", "review", "blocked"})


@dataclass(frozen=True, slots=True)
class BoardKanbanMetrics:
    board: str
    worker_runs: int
    worker_median_min: float
    worker_avg_min: float
    worker_total_min: float
    critic_runs: int
    critic_median_min: float
    critic_total_min: float
    critic_rework_count: int
    crashed_runs: int
    completed_cards: int
    dwell_min: dict[str, float]


@dataclass(frozen=True, slots=True)
class RepoGiteaMetrics:
    repo: str
    merged_prs: int
    merged_median_open_min: float
    open_non_draft_prs: int
    ci_runs: int
    ci_failed_runs: int
    ci_median_min: float
    ci_p90_min: float
    slowest_jobs: tuple[tuple[str, float, float], ...]  # (name, med_queue_min, med_exec_min)
    error: str = ""


def _parse_iso_ts(raw: Any) -> float | None:
    if not raw or not isinstance(raw, str) or raw.startswith("0001-"):
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.timestamp()


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(pct * (len(ordered) - 1)))))
    return float(ordered[idx])


def _event_target_state(kind: str, raw_payload: Any) -> str | None:
    kl = kind.strip().lower()
    if kl == "created":
        if isinstance(raw_payload, str) and raw_payload.strip():
            try:
                val = json.loads(raw_payload).get("status")
                return str(val).strip().lower() or None if val else None
            except (json.JSONDecodeError, AttributeError):
                return None
        return None
    if kl in {"promoted", "unblocked", "changes_requested", "reopened", "review_reopened"}:
        return "ready"
    if kl in {"claimed", "spawned", "owner_admitted"}:
        return "running"
    if kl == "review_requested":
        return "review"
    if kl == "scheduled":
        return "scheduled"
    if kl in {"blocked", "gave_up", "block_loop_detected"}:
        return "blocked"
    if kl == "completed":
        return "done"
    if kl == "archived":
        return "archived"
    return None


def query_board_kanban_metrics(
    state_root: Path,
    board: str,
    *,
    cutoff_ts: float,
    now_ts: float,
) -> BoardKanbanMetrics:
    """Aggregate worker/critic run durations, rework rate, crashes, and state dwell for *board*."""
    db_path = state_root / "kanban" / "boards" / board / "kanban.db"
    if not db_path.is_file():
        return BoardKanbanMetrics(board, 0, 0.0, 0.0, 0.0, 0, 0.0, 0.0, 0, 0, 0, {})

    worker_durs: list[float] = []
    critic_durs: list[float] = []
    critic_rework = 0
    crashed = 0
    completed_cards = 0
    dwell_min: dict[str, float] = {}

    try:
        with open_sqlite_ro(db_path) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

            if "task_runs" in tables:
                rcols = {row[1] for row in conn.execute("PRAGMA table_info(task_runs)")}
                start_col = "started_at" if "started_at" in rcols else "created_at"
                end_col = (
                    "ended_at" if "ended_at" in rcols else ("finished_at" if "finished_at" in rcols else "")
                )
                prof_col = "profile" if "profile" in rcols else ("assignee" if "assignee" in rcols else "")
                out_col = "outcome" if "outcome" in rcols else "status"
                if start_col in rcols and prof_col:
                    end_expr = end_col if end_col else "NULL"
                    rows = conn.execute(
                        f"SELECT {prof_col}, {out_col}, {start_col}, {end_expr} "
                        f"FROM task_runs WHERE {start_col} >= ? ORDER BY {start_col} ASC",
                        (cutoff_ts,),
                    ).fetchall()
                    for prof_raw, out_raw, st_raw, en_raw in rows:
                        st = parse_timestamp(st_raw)
                        if st is None:
                            continue
                        en = parse_timestamp(en_raw) if en_raw is not None else now_ts
                        if en is None:
                            en = now_ts
                        dur_min = (en - st) / 60.0
                        if dur_min < 0.0 or dur_min > 600.0:
                            continue
                        is_critic = str(prof_raw or "").strip().lower() == "critic"
                        out = str(out_raw or "").strip().lower()
                        if is_critic:
                            critic_durs.append(dur_min)
                            if out == "changes_requested":
                                critic_rework += 1
                        else:
                            worker_durs.append(dur_min)
                        if out == "crashed":
                            crashed += 1

            if "task_events" in tables:
                ecols = {row[1] for row in conn.execute("PRAGMA table_info(task_events)")}
                kind_col = "kind" if "kind" in ecols else ("event_type" if "event_type" in ecols else "")
                pay_col = "payload" if "payload" in ecols else ("data" if "data" in ecols else "")
                if kind_col and "created_at" in ecols:
                    pay_expr = pay_col if pay_col else "NULL"
                    completed_row = conn.execute(
                        f"SELECT COUNT(DISTINCT task_id) FROM task_events "
                        f"WHERE lower({kind_col}) = 'completed' AND created_at >= ?",
                        (cutoff_ts,),
                    ).fetchone()
                    completed_cards = int(completed_row[0] or 0) if completed_row else 0

                    active_tids = [
                        str(row[0])
                        for row in conn.execute(
                            "SELECT DISTINCT task_id FROM task_events WHERE created_at >= ?",
                            (cutoff_ts,),
                        ).fetchall()
                    ]
                    state_totals: collections.Counter[str] = collections.Counter()
                    for tid in active_tids:
                        evs = conn.execute(
                            f"SELECT {kind_col}, {pay_expr}, created_at FROM task_events "
                            "WHERE task_id = ? ORDER BY created_at ASC, rowid ASC",
                            (tid,),
                        ).fetchall()
                        cur_state: str | None = None
                        cur_ts: float | None = None
                        for raw_kind, raw_pay, raw_ts in evs:
                            ts = parse_timestamp(raw_ts)
                            if ts is None:
                                continue
                            nxt = _event_target_state(str(raw_kind or ""), raw_pay)
                            if nxt is None or nxt == cur_state:
                                continue
                            if cur_state in _DWELL_STATES and cur_ts is not None and ts >= cutoff_ts:
                                state_totals[cur_state] += max(0.0, (ts - max(cur_ts, cutoff_ts)) / 60.0)
                            cur_state = nxt
                            cur_ts = ts
                        if cur_state in _DWELL_STATES and cur_ts is not None:
                            state_totals[cur_state] += max(0.0, (now_ts - max(cur_ts, cutoff_ts)) / 60.0)
                    dwell_min = dict(state_totals)
    except sqlite3.Error:
        pass

    return BoardKanbanMetrics(
        board=board,
        worker_runs=len(worker_durs),
        worker_median_min=statistics.median(worker_durs) if worker_durs else 0.0,
        worker_avg_min=statistics.mean(worker_durs) if worker_durs else 0.0,
        worker_total_min=sum(worker_durs),
        critic_runs=len(critic_durs),
        critic_median_min=statistics.median(critic_durs) if critic_durs else 0.0,
        critic_total_min=sum(critic_durs),
        critic_rework_count=critic_rework,
        crashed_runs=crashed,
        completed_cards=completed_cards,
        dwell_min=dwell_min,
    )


def fetch_repo_gitea_metrics(
    repo: str,
    *,
    cutoff_ts: float,
    client: GiteaClient | None = None,
    job_sample_runs: int = DEFAULT_JOB_SAMPLE_RUNS,
) -> RepoGiteaMetrics:
    """Fetch recent merged PR throughput and CI queue/exec timings for *repo* from Gitea."""
    api = client or GiteaClient.from_env()
    try:
        open_raw = api.get_json(f"/api/v1/repos/{repo}/pulls?state=open&limit=30", timeout=15.0)
        closed_raw = api.get_json(
            f"/api/v1/repos/{repo}/pulls?state=closed&sort=recentupdate&limit=30", timeout=15.0
        )
        runs_raw = api.get_json(f"/api/v1/repos/{repo}/actions/runs?limit=40", timeout=15.0)
    except Exception as exc:
        return RepoGiteaMetrics(repo, 0, 0.0, 0, 0, 0, 0.0, 0.0, (), error=str(exc))

    open_non_draft = 0
    if isinstance(open_raw, list):
        for pr in open_raw:
            if not isinstance(pr, Mapping) or pr.get("draft"):
                continue
            title = str(pr.get("title") or "").strip().lower()
            if title.startswith(("wip:", "[wip]", "draft:")):
                continue
            open_non_draft += 1

    merged_open_mins: list[float] = []
    if isinstance(closed_raw, list):
        for pr in closed_raw:
            if not isinstance(pr, Mapping) or not pr.get("merged"):
                continue
            mt = _parse_iso_ts(pr.get("merged_at"))
            ct = _parse_iso_ts(pr.get("created_at"))
            if mt is not None and mt >= cutoff_ts:
                if ct is not None and mt >= ct:
                    merged_open_mins.append((mt - ct) / 60.0)
                else:
                    merged_open_mins.append(0.0)

    runs = runs_raw.get("workflow_runs", []) if isinstance(runs_raw, Mapping) else runs_raw
    ci_wall_mins: list[float] = []
    ci_failed = 0
    recent_completed: list[Mapping[str, Any]] = []
    if isinstance(runs, list):
        for run in runs:
            if not isinstance(run, Mapping):
                continue
            if str(run.get("status") or "").lower() != "completed":
                continue
            ct = _parse_iso_ts(run.get("created_at"))
            ut = _parse_iso_ts(run.get("updated_at") or run.get("completed_at"))
            if ct is None or ct < cutoff_ts or ut is None or ut < ct:
                continue
            ci_wall_mins.append((ut - ct) / 60.0)
            concl = str(run.get("conclusion") or "").lower()
            if concl and concl != "success":
                ci_failed += 1
            recent_completed.append(run)

    job_timings: dict[str, list[tuple[float, float]]] = collections.defaultdict(list)
    for run in recent_completed[:job_sample_runs]:
        rid = run.get("id")
        rc = _parse_iso_ts(run.get("created_at"))
        if not rid or rc is None:
            continue
        try:
            jobs_raw = api.get_json(f"/api/v1/repos/{repo}/actions/runs/{rid}/jobs", timeout=15.0)
        except Exception:
            continue
        jobs = jobs_raw.get("jobs", []) if isinstance(jobs_raw, Mapping) else jobs_raw
        if not isinstance(jobs, list):
            continue
        for job in jobs:
            if not isinstance(job, Mapping):
                continue
            js = _parse_iso_ts(job.get("started_at"))
            jc = _parse_iso_ts(job.get("completed_at"))
            if js is None or jc is None or js < rc or jc < js:
                continue
            name = str(job.get("name") or "?").strip()
            job_timings[name].append(((js - rc) / 60.0, (jc - js) / 60.0))

    slowest: list[tuple[str, float, float]] = []
    for name, pairs in job_timings.items():
        med_q = statistics.median(q for q, _x in pairs)
        med_x = statistics.median(x for _q, x in pairs)
        slowest.append((name, med_q, med_x))
    slowest.sort(key=lambda item: -(item[1] + item[2]))

    return RepoGiteaMetrics(
        repo=repo,
        merged_prs=len(merged_open_mins),
        merged_median_open_min=statistics.median(merged_open_mins) if merged_open_mins else 0.0,
        open_non_draft_prs=open_non_draft,
        ci_runs=len(ci_wall_mins),
        ci_failed_runs=ci_failed,
        ci_median_min=statistics.median(ci_wall_mins) if ci_wall_mins else 0.0,
        ci_p90_min=_percentile(ci_wall_mins, 0.9),
        slowest_jobs=tuple(slowest[:2]),
    )


def format_throughput_digest(
    board_metrics: Sequence[BoardKanbanMetrics],
    repo_metrics: Mapping[str, RepoGiteaMetrics],
    *,
    window_hours: float,
) -> str:
    """Format a compact Markdown throughput digest comparing Worker vs Critic vs CI vs Queue."""
    tot_worker = sum(m.worker_total_min for m in board_metrics)
    tot_critic = sum(m.critic_total_min for m in board_metrics)
    tot_compute = tot_worker + tot_critic
    tot_merged = sum(r.merged_prs for r in repo_metrics.values())
    tot_done = sum(m.completed_cards for m in board_metrics)
    tot_crashed = sum(m.crashed_runs for m in board_metrics)
    tot_rework = sum(m.critic_rework_count for m in board_metrics)
    tot_critic_runs = sum(m.critic_runs for m in board_metrics)
    tot_review_dwell = sum(m.dwell_min.get("review", 0.0) for m in board_metrics)

    worker_pct = (100.0 * tot_worker / tot_compute) if tot_compute > 0 else 0.0
    critic_pct = (100.0 * tot_critic / tot_compute) if tot_compute > 0 else 0.0
    rework_pct = (100.0 * tot_rework / tot_critic_runs) if tot_critic_runs > 0 else 0.0

    lines = [
        f"### Fleet Throughput Telemetry (last {window_hours:g}h)",
        (
            f"- **Totals:** {tot_merged} PR(s) merged, {tot_done} card(s) completed, "
            f"{tot_crashed} crashed run(s)"
        ),
        (
            f"- **Active Compute:** Workers {tot_worker:.0f}m ({worker_pct:.0f}%) vs "
            f"Critic {tot_critic:.0f}m ({critic_pct:.0f}%, rework {tot_rework}/{tot_critic_runs} = {rework_pct:.0f}%)"
        ),
        f"- **Review Wait vs Run:** {tot_review_dwell:.0f}m review dwell for {tot_critic:.0f}m critic compute",
        "",
    ]

    for bm in board_metrics:
        rm = repo_metrics.get(bm.board)
        pr_part = "Gitea unavailable"
        ci_part = ""
        if rm is not None:
            if rm.error:
                pr_part = f"Gitea error: {rm.error[:80]}"
            else:
                med_open = f", med {rm.merged_median_open_min:.0f}m" if rm.merged_prs else ""
                pr_part = f"{rm.merged_prs} merged{med_open}, {rm.open_non_draft_prs} open"
                if rm.ci_runs:
                    ci_part = (
                        f"CI {rm.ci_runs} runs ({rm.ci_failed_runs} fail): "
                        f"med {rm.ci_median_min:.1f}m / p90 {rm.ci_p90_min:.1f}m"
                    )
                    if rm.slowest_jobs:
                        top_txt = "; ".join(
                            f"{name} ({q:.1f}m q + {x:.1f}m exec)" for name, q, x in rm.slowest_jobs
                        )
                        ci_part += f" | slowest: {top_txt}"
                else:
                    ci_part = "CI 0 completed runs"

        dwell_tot = sum(bm.dwell_min.values())
        if dwell_tot > 0:
            top_dwell = sorted(bm.dwell_min.items(), key=lambda kv: -kv[1])[:4]
            dwell_txt = ", ".join(
                f"{st} {100.0 * mins / dwell_tot:.0f}% ({mins:.0f}m)" for st, mins in top_dwell
            )
        else:
            dwell_txt = "no active dwell"

        lines.append(f"**{bm.board}** ({pr_part}; {bm.completed_cards} done, {bm.crashed_runs} crashed)")
        lines.append(
            f"- Compute: worker {bm.worker_runs}x (med {bm.worker_median_min:.1f}m, total {bm.worker_total_min:.0f}m) "
            f"| critic {bm.critic_runs}x (med {bm.critic_median_min:.1f}m, total {bm.critic_total_min:.0f}m, "
            f"rework {bm.critic_rework_count})"
        )
        lines.append(f"- Dwell: {dwell_txt}")
        if ci_part:
            lines.append(f"- {ci_part}")

    return "\n".join(lines).strip()


def run_throughput_digest(
    state_root: Path,
    *,
    boards: Sequence[tuple[str, str]] = DEFAULT_BOARDS,
    window_hours: float = DEFAULT_WINDOW_HOURS,
    repo_fetcher: Callable[[str, float], RepoGiteaMetrics] | None = None,
    now_ts: float | None = None,
) -> str:
    """Collect Kanban and Gitea metrics across *boards* and format a Markdown report."""
    now = time.time() if now_ts is None else now_ts
    cutoff = now - max(0.25, float(window_hours)) * 3600.0
    fetcher = repo_fetcher or (lambda repo, cut: fetch_repo_gitea_metrics(repo, cutoff_ts=cut))

    board_metrics: list[BoardKanbanMetrics] = []
    repo_metrics: dict[str, RepoGiteaMetrics] = {}
    for board, repo in boards:
        board_metrics.append(query_board_kanban_metrics(state_root, board, cutoff_ts=cutoff, now_ts=now))
        repo_metrics[board] = fetcher(repo, cutoff)

    return format_throughput_digest(board_metrics, repo_metrics, window_hours=window_hours)


def _parse_boards_arg(raw: str | None) -> tuple[tuple[str, str], ...]:
    if not raw or not raw.strip():
        return DEFAULT_BOARDS
    pairs: list[tuple[str, str]] = []
    for item in raw.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        if "=" not in cleaned:
            raise ValueError(f"Invalid --boards entry {cleaned!r}; expected board=owner/repo")
        board, repo = cleaned.split("=", 1)
        pairs.append((board.strip(), repo.strip()))
    return tuple(pairs) if pairs else DEFAULT_BOARDS


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fleet-throughput-digest",
        description="Zero-token Worker vs Critic vs CI vs Queue throughput telemetry across project boards.",
    )
    parser.add_argument(
        "--hours",
        type=float,
        default=DEFAULT_WINDOW_HOURS,
        help=f"Lookback window in hours (default: {DEFAULT_WINDOW_HOURS:g}).",
    )
    parser.add_argument(
        "--boards",
        default=None,
        help="Optional comma-separated board=owner/repo pairs (defaults to ferro, feed-me, golf-swing-coach).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    boards = _parse_boards_arg(args.boards)
    print(run_throughput_digest(paths.state_root, boards=boards, window_hours=args.hours))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
