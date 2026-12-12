#!/usr/bin/env python3
"""Multi-host disk watchdog and idle worktree target/ cleaner for Hermes workers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

GIB = 1024**3


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        proc = subprocess.run(
            ["du", "-sk", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return int(proc.stdout.split()[0]) * 1024
    except Exception:
        pass
    return 0


def _active_rex_text(server: str | None = None) -> str:
    cmd = ["rex", "--autostart=false"]
    if server:
        cmd.extend(["-S", server])
    cmd.extend(["ls", "--json"])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        return proc.stdout if proc.returncode == 0 else ""
    except Exception:
        return ""


def _active_cargo_processes() -> str:
    try:
        proc = subprocess.run(
            ["ps", "-eo", "args"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.stdout if proc.returncode == 0 else ""
    except Exception:
        return ""


def _worktree_latest_mtime(wt: Path) -> float:
    latest = 0.0
    try:
        latest = wt.stat().st_mtime
    except OSError:
        return 0.0
    # Check .git file and top-level entries to avoid full recursive walks.
    for entry in wt.iterdir():
        if entry.name in ("target", "node_modules", ".build"):
            continue
        try:
            mt = entry.stat().st_mtime
            if mt > latest:
                latest = mt
        except OSError:
            continue
    return latest


def _worktree_git_info(wt: Path) -> tuple[str, int]:
    branch = "?"
    dirty = 0
    try:
        p_br = subprocess.run(
            ["git", "-C", str(wt), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if p_br.returncode == 0:
            branch = p_br.stdout.strip() or "?"
        p_st = subprocess.run(
            ["git", "-C", str(wt), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if p_st.returncode == 0:
            dirty = len([ln for ln in p_st.stdout.splitlines() if ln.strip()])
    except Exception:
        pass
    return branch, dirty


def clean_idle_worktree_targets(
    worktrees_dir: Path,
    auto_clean_days: float,
    active_rex_blob: str,
    active_ps_blob: str,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Remove regenerable Rust target/ dirs inside idle worktrees older than auto_clean_days."""
    if auto_clean_days <= 0 or not worktrees_dir.is_dir():
        return []
    now = time.time() if now_ts is None else now_ts
    cutoff = now - (auto_clean_days * 86400.0)
    cleaned: list[dict[str, Any]] = []
    for wt in sorted(worktrees_dir.iterdir()):
        if not wt.is_dir():
            continue
        if wt.name in active_rex_blob or str(wt) in active_rex_blob:
            continue
        if wt.name in active_ps_blob or str(wt) in active_ps_blob:
            continue
        mtime = _worktree_latest_mtime(wt)
        if mtime <= 0 or mtime > cutoff:
            continue
        target_dir = wt / "target"
        if not target_dir.is_dir():
            continue
        # Only wipe genuine Cargo target dirs (CACHEDIR.TAG or debug/release subdirs).
        if not (
            (target_dir / "CACHEDIR.TAG").is_file()
            or (target_dir / "debug").is_dir()
            or (target_dir / "release").is_dir()
        ):
            continue
        size_b = _dir_size_bytes(target_dir)
        try:
            shutil.rmtree(target_dir)
            cleaned.append(
                {
                    "worktree": wt.name,
                    "path": str(target_dir),
                    "reclaimed_gib": round(size_b / GIB, 2),
                }
            )
        except OSError:
            continue
    return cleaned


def inspect_local_host(
    host_label: str,
    disk_path: Path,
    worktrees_dir: Path,
    extra_dirs: dict[str, Path],
    auto_clean_days: float = 7.0,
    now_ts: float | None = None,
) -> dict[str, Any]:
    now = time.time() if now_ts is None else now_ts
    active_rex = _active_rex_text(None)
    active_ps = _active_cargo_processes()
    cleaned = clean_idle_worktree_targets(
        worktrees_dir, auto_clean_days, active_rex, active_ps, now_ts=now
    )

    usage = shutil.disk_usage(disk_path)
    used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0
    used_gib = round(usage.used / GIB, 1)
    avail_gib = round(usage.free / GIB, 1)
    total_gib = round(usage.total / GIB, 1)

    worktrees: list[dict[str, Any]] = []
    wt_total_b = 0
    if worktrees_dir.is_dir():
        for wt in sorted(worktrees_dir.iterdir()):
            if not wt.is_dir():
                continue
            sz = _dir_size_bytes(wt)
            wt_total_b += sz
            age_d = round((now - _worktree_latest_mtime(wt)) / 86400.0, 1)
            branch, dirty = _worktree_git_info(wt)
            worktrees.append(
                {
                    "name": wt.name,
                    "size_gib": round(sz / GIB, 2),
                    "age_days": age_d,
                    "branch": branch,
                    "dirty_files": dirty,
                }
            )
    worktrees.sort(key=lambda item: item["size_gib"], reverse=True)

    extras: dict[str, float] = {}
    for label, path in extra_dirs.items():
        if path.exists():
            extras[label] = round(_dir_size_bytes(path) / GIB, 2)

    return {
        "host": host_label,
        "used_pct": used_pct,
        "used_gib": used_gib,
        "avail_gib": avail_gib,
        "total_gib": total_gib,
        "worktrees_gib": round(wt_total_b / GIB, 2),
        "worktrees": worktrees,
        "extras_gib": extras,
        "cleaned_targets": cleaned,
    }


def _discover_remote_rex_servers() -> list[tuple[str, str, str]]:
    raw = os.environ.get("REX_COCKPIT_HOSTS", "")
    if not raw.strip():
        return []
    try:
        hosts = json.loads(raw)
    except Exception:
        return []
    out: list[tuple[str, str, str]] = []
    for item in hosts:
        if not isinstance(item, dict) or not item.get("enabled", True):
            continue
        srv = item.get("server")
        if isinstance(srv, str) and srv.strip():
            out.append(
                (
                    str(item.get("id") or "remote"),
                    srv.strip(),
                    str(item.get("worktree_root") or "/home/hermes/repos/.worktrees"),
                )
            )
    return out


def inspect_remote_rex_host(
    host_id: str, server: str, worktree_root: str, auto_clean_days: float = 7.0
) -> dict[str, Any]:
    """Probe a remote Rex worker via an ephemeral session (always destroyed in finally)."""
    sid = ""
    try:
        new_p = subprocess.run(
            ["rex", "--autostart=false", "-S", server, "new", "disk-probe", "--json"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if new_p.returncode != 0:
            return {"host": host_id, "error": (new_p.stderr or new_p.stdout).strip()[:300]}
        sid = json.loads(new_p.stdout)["session_id"]

        probe_py = (
            "import json, os, shutil, subprocess, time\n"
            "from pathlib import Path\n"
            f"wt_root = Path({worktree_root!r})\n"
            f"clean_days = {float(auto_clean_days)}\n"
            "GIB = 1024**3\n"
            "def du_b(p):\n"
            "  if not p.exists(): return 0\n"
            "  r = subprocess.run(['du','-sk',str(p)], capture_output=True, text=True)\n"
            "  return int(r.stdout.split()[0])*1024 if r.returncode==0 and r.stdout.strip() else 0\n"
            "cleaned = []\n"
            "now = time.time()\n"
            "ps = subprocess.run(['ps','-eo','args'], capture_output=True, text=True).stdout\n"
            "if clean_days > 0 and wt_root.is_dir():\n"
            "  for wt in sorted(wt_root.iterdir()):\n"
            "    if not wt.is_dir() or wt.name in ps: continue\n"
            "    mt = wt.stat().st_mtime\n"
            "    td = wt / 'target'\n"
            "    if mt < now - clean_days*86400 and td.is_dir() and ((td/'CACHEDIR.TAG').is_file() or (td/'debug').is_dir() or (td/'release').is_dir()):\n"
            "      sz = du_b(td)\n"
            "      shutil.rmtree(td, ignore_errors=True)\n"
            "      cleaned.append({'worktree': wt.name, 'reclaimed_gib': round(sz/GIB, 2)})\n"
            "u = shutil.disk_usage('/')\n"
            "wts = []\n"
            "wt_tot = 0\n"
            "if wt_root.is_dir():\n"
            "  for wt in sorted(wt_root.iterdir()):\n"
            "    if not wt.is_dir(): continue\n"
            "    sz = du_b(wt); wt_tot += sz\n"
            "    wts.append({'name': wt.name, 'size_gib': round(sz/GIB, 2), 'age_days': round((now - wt.stat().st_mtime)/86400, 1)})\n"
            "wts.sort(key=lambda x: x['size_gib'], reverse=True)\n"
            "extras = {}\n"
            "for lbl, path in [('sccache', Path('/var/cache/feedme-sccache')), ('cargo', Path.home()/'.cargo')]:\n"
            "  if path.exists(): extras[lbl] = round(du_b(path)/GIB, 2)\n"
            "print('__DISK_JSON__' + json.dumps({\n"
            f"  'host': {host_id!r},\n"
            "  'used_pct': round((u.used/u.total)*100, 1),\n"
            "  'used_gib': round(u.used/GIB, 1),\n"
            "  'avail_gib': round(u.free/GIB, 1),\n"
            "  'total_gib': round(u.total/GIB, 1),\n"
            "  'worktrees_gib': round(wt_tot/GIB, 2),\n"
            "  'worktrees': wts[:10],\n"
            "  'extras_gib': extras,\n"
            "  'cleaned_targets': cleaned,\n"
            "}))\n"
        )
        run_p = subprocess.run(
            [
                "rex",
                "--autostart=false",
                "-S",
                server,
                "run",
                "-s",
                sid,
                "--focus=false",
                "--keep-open",
                "--wait",
                "--json",
                "--",
                "python3",
                "-c",
                probe_py,
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        bid = json.loads(run_p.stdout)["block_ids"][0]
        cap_p = subprocess.run(
            [
                "rex",
                "--autostart=false",
                "-S",
                server,
                "capture",
                "-s",
                sid,
                "-b",
                bid,
                "--trim",
                "--unwrap",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        for line in cap_p.stdout.splitlines():
            if "__DISK_JSON__" in line:
                return json.loads(line.split("__DISK_JSON__", 1)[1])
        return {"host": host_id, "error": "remote probe returned no JSON output"}
    except Exception as exc:
        return {"host": host_id, "error": str(exc)[:300]}
    finally:
        if sid:
            subprocess.run(
                ["rex", "--autostart=false", "-S", server, "kill", sid],
                capture_output=True,
                text=True,
                timeout=10,
            )


def evaluate_and_format(
    reports: list[dict[str, Any]],
    state_path: Path,
    warn_pct: float = 70.0,
    urgent_pct: float = 85.0,
    min_avail_gib: float = 150.0,
    warn_worktrees_gib: float = 40.0,
    growth_warn_gib: float = 30.0,
) -> str:
    prev_state: dict[str, Any] = {}
    if state_path.is_file():
        try:
            prev_state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            prev_state = {}
    prev_used = prev_state.get("used_gib") or {}

    alerts: list[str] = []
    severity = "OK"
    next_used: dict[str, float] = dict(prev_used)
    reclaimed_total = 0.0

    for rep in reports:
        host = rep.get("host", "unknown")
        if rep.get("error"):
            alerts.append(f"- **{host}**: probe error — {rep['error']}")
            if severity == "OK":
                severity = "WARN"
            continue
        used_pct = float(rep.get("used_pct", 0.0))
        used_gib = float(rep.get("used_gib", 0.0))
        avail_gib = float(rep.get("avail_gib", 0.0))
        wt_gib = float(rep.get("worktrees_gib", 0.0))
        next_used[host] = used_gib

        reclaimed_host = sum(float(c.get("reclaimed_gib", 0.0)) for c in rep.get("cleaned_targets") or [])
        reclaimed_total += reclaimed_host

        host_flags: list[str] = []
        if used_pct >= urgent_pct or avail_gib < (min_avail_gib / 2.0):
            severity = "URGENT"
            host_flags.append(f"disk urgent ({used_pct}% used, {avail_gib} GiB free)")
        elif used_pct >= warn_pct or avail_gib < min_avail_gib:
            if severity == "OK":
                severity = "WARN"
            host_flags.append(f"disk high ({used_pct}% used, {avail_gib} GiB free)")

        if wt_gib >= warn_worktrees_gib:
            if severity == "OK":
                severity = "WARN"
            host_flags.append(f"worktrees={wt_gib} GiB (>= {warn_worktrees_gib} GiB)")

        if host in prev_used:
            delta = round(used_gib - float(prev_used[host]), 1)
            if delta >= growth_warn_gib:
                if severity == "OK":
                    severity = "WARN"
                host_flags.append(f"grew +{delta} GiB since last check")

        if reclaimed_host >= 1.0:
            if severity == "OK":
                severity = "CLEANED"
            host_flags.append(f"auto-reclaimed {round(reclaimed_host, 1)} GiB from idle target/ dirs")

        if host_flags:
            alerts.append(f"- **{host}**: " + "; ".join(host_flags))

    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"used_gib": next_used}, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, state_path)

    if not alerts:
        return "wakeAgent=false"

    lines = [f"### Worker/CI Disk Watch ({severity})", "", *alerts, ""]
    for rep in reports:
        host = rep.get("host", "unknown")
        if rep.get("error"):
            continue
        lines.append(
            f"#### {host}: {rep['used_gib']}/{rep['total_gib']} GiB ({rep['used_pct']}% used, {rep['avail_gib']} GiB free)"
        )
        if rep.get("cleaned_targets"):
            items = ", ".join(
                f"`{c['worktree']}` ({c['reclaimed_gib']} GiB)" for c in rep["cleaned_targets"]
            )
            lines.append(f"- Auto-cleaned idle `target/` dirs: {items}")
        if rep.get("worktrees"):
            lines.append(f"- Worktrees total: `{rep['worktrees_gib']} GiB`")
            for wt in rep["worktrees"][:6]:
                dirty_note = f", dirty={wt['dirty_files']}" if wt.get("dirty_files") else ", clean"
                br_note = f", branch=`{wt['branch']}`" if wt.get("branch") else ""
                lines.append(
                    f"  - `{wt['name']}`: {wt['size_gib']} GiB (age {wt['age_days']}d{br_note}{dirty_note})"
                )
        if rep.get("extras_gib"):
            ext = ", ".join(f"{k}={v} GiB" for k, v in sorted(rep["extras_gib"].items()))
            lines.append(f"- Caches: {ext}")
        lines.append("")
    return "\n".join(lines).strip()


def main() -> int:
    hermes_home = Path(os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")))
    state_path = hermes_home / "state" / "worker-disk-watch.json"
    auto_clean_days = float(os.environ.get("HERMES_AUTO_CLEAN_TARGET_DAYS", "7"))
    warn_pct = float(os.environ.get("HERMES_DISK_WARN_PCT", "70"))
    urgent_pct = float(os.environ.get("HERMES_DISK_URGENT_PCT", "85"))
    min_avail_gib = float(os.environ.get("HERMES_DISK_MIN_AVAIL_GIB", "150"))
    warn_wt_gib = float(os.environ.get("HERMES_WORKTREES_WARN_GIB", "40"))
    growth_gib = float(os.environ.get("HERMES_DISK_GROWTH_WARN_GIB", "30"))

    user_home = Path(os.environ.get("HOME", "/Users/hermes"))
    reports = [
        inspect_local_host(
            host_label="pp-ms1",
            disk_path=Path("/"),
            worktrees_dir=user_home / "repos" / ".worktrees",
            extra_dirs={
                "colima": user_home / ".colima",
                "cargo": user_home / ".cargo",
                "cache": user_home / ".cache",
            },
            auto_clean_days=auto_clean_days,
        )
    ]
    for host_id, server, wt_root in _discover_remote_rex_servers():
        reports.append(inspect_remote_rex_host(host_id, server, wt_root, auto_clean_days))

    out = evaluate_and_format(
        reports,
        state_path,
        warn_pct=warn_pct,
        urgent_pct=urgent_pct,
        min_avail_gib=min_avail_gib,
        warn_worktrees_gib=warn_wt_gib,
        growth_warn_gib=growth_gib,
    )
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
