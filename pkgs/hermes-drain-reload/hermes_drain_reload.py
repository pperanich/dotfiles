#!/usr/bin/env python3
"""Graceful drain-and-reload coordinator for Hermes gateway and Rex upgrades."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from typing import Callable

MAX_SPAWN_RE = re.compile(r"(?m)^([ \t]*max_spawn:[ \t]*)(\d+)([ \t]*)$")
BOOT_SEC_RE = re.compile(r"\bsec\s*=\s*(\d+)\b")


@dataclass
class Ops:
    run: Callable[[list[str]], subprocess.CompletedProcess[str]]
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    boot_time: Callable[[], float | None] | None = None


def default_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def default_boot_time(run: Callable[[list[str]], subprocess.CompletedProcess[str]]) -> float | None:
    res = run(["/usr/sbin/sysctl", "-n", "kern.boottime"])
    if res.returncode != 0:
        return None
    m = BOOT_SEC_RE.search(res.stdout or "")
    return float(m.group(1)) if m else None


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    print(f"[{ts}] hermes-drain-reload: {msg}", flush=True)


def read_text(path: pathlib.Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def atomic_write(
    path: pathlib.Path,
    content: str,
    *,
    mode: int = 0o644,
    uid: int | None = None,
    gid: int | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_name, mode)
        if os.geteuid() == 0 and uid is not None and gid is not None:
            os.chown(tmp_name, uid, gid)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def list_running_kanban_tasks(hermes_home: pathlib.Path) -> list[tuple[str, str, str]]:
    dbs: list[tuple[str, pathlib.Path]] = [("default", hermes_home / "kanban.db")]
    boards_dir = hermes_home / "kanban" / "boards"
    if boards_dir.is_dir():
        for board in sorted(boards_dir.iterdir()):
            if board.is_dir():
                dbs.append((board.name, board / "kanban.db"))
    running: list[tuple[str, str, str]] = []
    for board_name, db_path in dbs:
        if not db_path.is_file():
            continue
        conn = None
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            for tid, title in conn.execute(
                "SELECT id, title FROM tasks WHERE status = 'running'"
            ).fetchall():
                running.append((board_name, str(tid), str(title or "")))
        except sqlite3.Error:
            continue
        finally:
            if conn is not None:
                conn.close()
    return running


def list_active_rex_sessions(
    rex_bin: str | None,
    *,
    user: str | None,
    ops: Ops,
) -> tuple[bool, list[str]]:
    if not rex_bin:
        return True, []
    argv = [rex_bin, "--autostart=false", "ls", "--json"]
    if os.geteuid() == 0 and user:
        argv = ["/usr/bin/sudo", "-Hu", user, *argv]
    res = ops.run(argv)
    if res.returncode != 0:
        return False, []
    try:
        payload = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        return False, []
    sessions = [
        str(s.get("label") or s.get("session_id") or "")
        for s in (payload.get("sessions") or [])
        if (s.get("label") or "") != "hermes-cli"
    ]
    return True, sessions


def read_max_spawn(hermes_home: pathlib.Path) -> str:
    cfg = hermes_home / "config.yaml"
    if not cfg.is_file():
        return "?"
    m = MAX_SPAWN_RE.search(cfg.read_text(encoding="utf-8", errors="replace"))
    return m.group(2) if m else "?"


def drain_kanban(
    hermes_home: pathlib.Path,
    *,
    uid: int | None = None,
    gid: int | None = None,
) -> tuple[bool, str]:
    cfg = hermes_home / "config.yaml"
    stamp = hermes_home / ".pre-drain-max-spawn"
    if not cfg.is_file():
        return False, f"no config at {cfg}; skipping kanban drain"
    txt = cfg.read_text(encoding="utf-8")
    m = MAX_SPAWN_RE.search(txt)
    if not m:
        return False, "kanban.max_spawn not found in config.yaml; skipping kanban drain"
    cur = int(m.group(2))
    if not stamp.is_file() and cur > 0:
        atomic_write(stamp, f"{cur}\n", mode=0o600, uid=uid, gid=gid)
    if cur == 0:
        return True, "kanban.max_spawn already 0"
    new_txt = txt[: m.start()] + f"{m.group(1)}0{m.group(3)}" + txt[m.end() :]
    cfg_mode = cfg.stat().st_mode & 0o777
    atomic_write(cfg, new_txt, mode=cfg_mode, uid=uid, gid=gid)
    return True, f"drained kanban.max_spawn ({cur} -> 0)"


def resume_kanban(
    hermes_home: pathlib.Path,
    *,
    uid: int | None = None,
    gid: int | None = None,
) -> tuple[bool, str]:
    cfg = hermes_home / "config.yaml"
    stamp = hermes_home / ".pre-drain-max-spawn"
    if not stamp.is_file():
        return False, f"no drain stamp; kanban.max_spawn remains {read_max_spawn(hermes_home)}"
    prev_raw = read_text(stamp)
    if not cfg.is_file() or not prev_raw.isdigit():
        stamp.unlink(missing_ok=True)
        return False, "cleared invalid drain stamp"
    txt = cfg.read_text(encoding="utf-8")
    m = MAX_SPAWN_RE.search(txt)
    if not m:
        stamp.unlink(missing_ok=True)
        return False, "kanban.max_spawn missing; cleared drain stamp"
    new_txt = txt[: m.start()] + f"{m.group(1)}{int(prev_raw)}{m.group(3)}" + txt[m.end() :]
    cfg_mode = cfg.stat().st_mode & 0o777
    atomic_write(cfg, new_txt, mode=cfg_mode, uid=uid, gid=gid)
    stamp.unlink(missing_ok=True)
    return True, f"restored kanban.max_spawn -> {int(prev_raw)}"


def is_drain_active(hermes_home: pathlib.Path) -> bool:
    lock_path = hermes_home / ".drain-reload.lock"
    if not lock_path.exists():
        return False
    try:
        fd = os.open(lock_path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
    finally:
        os.close(fd)


def _clear_if_stale_marker(
    pending_file: pathlib.Path,
    active_file: pathlib.Path,
    desired_file: pathlib.Path,
    *,
    boot_ts: float | None,
    label: str,
) -> bool:
    """Return True if reload is still pending, False if absent or cleared as stale."""
    if not pending_file.is_file():
        return False
    if boot_ts is not None:
        try:
            if pending_file.stat().st_mtime < boot_ts:
                pending_file.unlink(missing_ok=True)
                log(f"{label}: cleared reload marker predating last boot")
                return False
        except OSError:
            pass
    active = read_text(active_file)
    desired = read_text(desired_file)
    if active and desired and active == desired:
        pending_file.unlink(missing_ok=True)
        log(f"{label}: active state already matches desired; cleared pending marker")
        return False
    return True


def _reload_gateway(
    hermes_home: pathlib.Path,
    *,
    gateway_label: str,
    uid: int | None,
    gid: int | None,
    ops: Ops,
) -> bool:
    desired_file = hermes_home / ".gateway-desired-hash"
    active_file = hermes_home / ".gateway-active-hash"
    pending_file = hermes_home / ".gateway-reload-pending"

    probe = ops.run(["/bin/launchctl", "print", f"system/{gateway_label}"])
    if probe.returncode != 0:
        log(f"{gateway_label}: not loaded in system domain; skipping kickstart")
        return False
    res = ops.run(["/bin/launchctl", "kickstart", "-k", f"system/{gateway_label}"])
    if res.returncode != 0:
        log(f"{gateway_label}: kickstart failed (rc={res.returncode}): {res.stderr.strip()}")
        return False
    desired = read_text(desired_file)
    if desired:
        atomic_write(active_file, f"{desired}\n", mode=0o600, uid=uid, gid=gid)
    pending_file.unlink(missing_ok=True)
    log(f"{gateway_label}: kickstarted onto new generation")
    return True


def _reload_rex(
    rex_state_dir: pathlib.Path,
    *,
    rex_plist: pathlib.Path,
    rex_label: str,
    uid: int,
    gid: int,
    ops: Ops,
) -> bool:
    desired_file = rex_state_dir / ".desired-rex-bin"
    active_file = rex_state_dir / ".active-rex-bin"
    pending_file = rex_state_dir / ".reload-pending"

    gui_target = f"gui/{uid}"
    if ops.run(["/bin/launchctl", "print", gui_target]).returncode != 0:
        log(f"{rex_label}: {gui_target} inactive; keeping pending marker")
        return False

    svc_target = f"{gui_target}/{rex_label}"
    if ops.run(["/bin/launchctl", "print", svc_target]).returncode == 0:
        ops.run(["/bin/launchctl", "bootout", svc_target])
        for _ in range(40):
            if ops.run(["/bin/launchctl", "print", svc_target]).returncode != 0:
                break
            ops.sleep(0.5)

    bootstrapped = False
    last_err = ""
    for _ in range(10):
        res = ops.run(["/bin/launchctl", "bootstrap", gui_target, str(rex_plist)])
        if res.returncode == 0:
            bootstrapped = True
            break
        last_err = res.stderr.strip()
        ops.sleep(0.5)
    if not bootstrapped:
        log(f"{rex_label}: bootstrap failed: {last_err}")
        return False

    desired = read_text(desired_file)
    if desired:
        atomic_write(active_file, f"{desired}\n", mode=0o644, uid=uid, gid=gid)
    pending_file.unlink(missing_ok=True)
    log(f"{rex_label}: reloaded {svc_target}")
    return True


def drain_and_reload(
    *,
    hermes_home: pathlib.Path,
    gateway_label: str,
    rex_state_dir: pathlib.Path | None,
    rex_plist: pathlib.Path | None,
    rex_bin: str | None,
    rex_label: str,
    user: str | None,
    uid: int | None,
    gid: int | None,
    poll_seconds: float,
    timeout_seconds: float,
    ops: Ops,
) -> int:
    lock_path = hermes_home / ".drain-reload.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    if os.geteuid() == 0 and uid is not None and gid is not None:
        os.fchown(lock_fd, uid, gid)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("another drain-reload instance holds lock; exiting")
            return 0

        gw_pending_file = hermes_home / ".gateway-reload-pending"
        gw_active_file = hermes_home / ".gateway-active-hash"
        gw_desired_file = hermes_home / ".gateway-desired-hash"
        rex_pending_file = rex_state_dir / ".reload-pending" if rex_state_dir is not None else None

        if not gw_pending_file.is_file() and not (rex_pending_file and rex_pending_file.is_file()):
            restored, msg = resume_kanban(hermes_home, uid=uid, gid=gid)
            if restored:
                log(f"no reload pending; {msg}")
            return 0

        boot_ts = (ops.boot_time or (lambda: default_boot_time(ops.run)))()

        gw_pending = _clear_if_stale_marker(
            gw_pending_file,
            gw_active_file,
            gw_desired_file,
            boot_ts=boot_ts,
            label=gateway_label,
        )

        rex_pending = False
        if rex_state_dir is not None and rex_pending_file is not None:
            rex_pending = _clear_if_stale_marker(
                rex_pending_file,
                rex_state_dir / ".active-rex-bin",
                rex_state_dir / ".desired-rex-bin",
                boot_ts=boot_ts,
                label=rex_label,
            )

        if not gw_pending and not rex_pending:
            restored, msg = resume_kanban(hermes_home, uid=uid, gid=gid)
            if restored:
                log(f"no reload pending; {msg}")
            return 0

        _, drain_msg = drain_kanban(hermes_home, uid=uid, gid=gid)
        log(drain_msg)
        deadline = ops.monotonic() + timeout_seconds
        timed_out = False

        try:
            while gw_pending_file.is_file():
                if not _clear_if_stale_marker(
                    gw_pending_file,
                    gw_active_file,
                    gw_desired_file,
                    boot_ts=boot_ts,
                    label=gateway_label,
                ):
                    break
                running = list_running_kanban_tasks(hermes_home)
                if not running:
                    _reload_gateway(
                        hermes_home,
                        gateway_label=gateway_label,
                        uid=uid,
                        gid=gid,
                        ops=ops,
                    )
                    break
                if ops.monotonic() >= deadline:
                    log(
                        f"timed out after {int(timeout_seconds)}s with {len(running)} running Kanban task(s); leaving {gateway_label} reload pending"
                    )
                    timed_out = True
                    break
                log(f"waiting for {len(running)} running Kanban task(s) before reloading {gateway_label}")
                ops.sleep(poll_seconds)

            if (
                not timed_out
                and rex_state_dir is not None
                and rex_plist is not None
                and uid is not None
                and gid is not None
            ):
                rex_pending_file = rex_state_dir / ".reload-pending"
                while rex_pending_file.is_file():
                    if not _clear_if_stale_marker(
                        rex_pending_file,
                        rex_state_dir / ".active-rex-bin",
                        rex_state_dir / ".desired-rex-bin",
                        boot_ts=boot_ts,
                        label=rex_label,
                    ):
                        break
                    ok, sessions = list_active_rex_sessions(rex_bin, user=user, ops=ops)
                    if ok and not sessions:
                        _reload_rex(
                            rex_state_dir,
                            rex_plist=rex_plist,
                            rex_label=rex_label,
                            uid=uid,
                            gid=gid,
                            ops=ops,
                        )
                        break
                    if ops.monotonic() >= deadline:
                        label_count = len(sessions) if ok else "unknown"
                        log(
                            f"timed out after {int(timeout_seconds)}s with {label_count} active Rex session(s); leaving {rex_label} reload pending"
                        )
                        break
                    log(f"waiting for {len(sessions) if ok else 'unknown'} active Rex session(s) before reloading {rex_label}")
                    ops.sleep(poll_seconds)
        finally:
            _, resume_msg = resume_kanban(hermes_home, uid=uid, gid=gid)
            log(resume_msg)
        return 0
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def cmd_status(args: argparse.Namespace, ops: Ops) -> int:
    hermes_home = pathlib.Path(args.hermes_home)
    rex_state_dir = pathlib.Path(args.rex_state_dir) if args.rex_state_dir else None
    running = list_running_kanban_tasks(hermes_home)
    rex_ok, sessions = list_active_rex_sessions(args.rex_bin, user=args.user, ops=ops)
    if not rex_ok:
        sessions = ["<rex-ls-error>"]
    max_spawn = read_max_spawn(hermes_home)
    gw_pending = (hermes_home / ".gateway-reload-pending").is_file()
    rex_pending = bool(rex_state_dir and (rex_state_dir / ".reload-pending").is_file())
    draining = is_drain_active(hermes_home)

    suffix = f" ({', '.join(sessions)})" if sessions else ""
    print(f"active_rex_workers={len(sessions)}{suffix}")
    print(f"running_kanban_tasks={len(running)}")
    for board, tid, title in running:
        print(f"  - {board}/{tid}: {title[:60]}")
    print(f"kanban_max_spawn={max_spawn}")
    print(f"gateway_reload_pending={'true' if gw_pending else 'false'}")
    print(f"rex_reload_pending={'true' if rex_pending else 'false'}")
    print(f"drain_active={'true' if draining else 'false'}")
    return 0 if (not sessions and not running) else 10


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hermes-drain-reload")
    sub = parser.add_subparsers(dest="command", required=True)

    p_count = sub.add_parser("running-kanban-count")
    p_count.add_argument("--hermes-home", required=True)

    p_drain = sub.add_parser("drain-kanban")
    p_drain.add_argument("--hermes-home", required=True)
    p_drain.add_argument("--uid", type=int)
    p_drain.add_argument("--gid", type=int)

    p_resume = sub.add_parser("resume-kanban")
    p_resume.add_argument("--hermes-home", required=True)
    p_resume.add_argument("--uid", type=int)
    p_resume.add_argument("--gid", type=int)

    p_status = sub.add_parser("status")
    p_status.add_argument("--hermes-home", required=True)
    p_status.add_argument("--rex-state-dir")
    p_status.add_argument("--rex-bin")
    p_status.add_argument("--user")

    p_run = sub.add_parser("drain-and-reload")
    p_run.add_argument("--hermes-home", required=True)
    p_run.add_argument("--gateway-label", default="ai.hermes.gateway")
    p_run.add_argument("--rex-state-dir")
    p_run.add_argument("--rex-plist")
    p_run.add_argument("--rex-bin")
    p_run.add_argument("--rex-label", default="org.nixos.hermes-rex")
    p_run.add_argument("--user")
    p_run.add_argument("--uid", type=int)
    p_run.add_argument("--gid", type=int)
    p_run.add_argument("--poll-seconds", type=float, default=10.0)
    p_run.add_argument("--timeout-seconds", type=float, default=7200.0)

    return parser


def main(argv: list[str] | None = None, ops: Ops | None = None) -> int:
    args = build_parser().parse_args(argv)
    run_ops = ops or Ops(run=default_run)
    if args.command == "running-kanban-count":
        print(len(list_running_kanban_tasks(pathlib.Path(args.hermes_home))))
        return 0
    if args.command == "drain-kanban":
        _, msg = drain_kanban(pathlib.Path(args.hermes_home), uid=args.uid, gid=args.gid)
        print(msg)
        return 0
    if args.command == "resume-kanban":
        _, msg = resume_kanban(pathlib.Path(args.hermes_home), uid=args.uid, gid=args.gid)
        print(msg)
        return 0
    if args.command == "status":
        return cmd_status(args, run_ops)
    if args.command == "drain-and-reload":
        return drain_and_reload(
            hermes_home=pathlib.Path(args.hermes_home),
            gateway_label=args.gateway_label,
            rex_state_dir=pathlib.Path(args.rex_state_dir) if args.rex_state_dir else None,
            rex_plist=pathlib.Path(args.rex_plist) if args.rex_plist else None,
            rex_bin=args.rex_bin,
            rex_label=args.rex_label,
            user=args.user,
            uid=args.uid,
            gid=args.gid,
            poll_seconds=args.poll_seconds,
            timeout_seconds=args.timeout_seconds,
            ops=run_ops,
        )
    return 2


if __name__ == "__main__":
    sys.exit(main())
