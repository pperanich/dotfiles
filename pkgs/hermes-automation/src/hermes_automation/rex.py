"""Rex CLI wrappers for session inspection and ephemeral remote command execution."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


class RexError(RuntimeError):
    """Raised when a Rex session operation fails."""


@dataclass(frozen=True, slots=True)
class RexHost:
    host_id: str
    server: str
    worktree_root: str


def _base_cmd(server: str | None) -> list[str]:
    cmd = ["rex", "--autostart=false"]
    if server:
        cmd.extend(["-S", server])
    return cmd


def active_sessions_blob(server: str | None = None, *, timeout: int = 10) -> str:
    """Return raw ``rex ls --json`` output for substring safety checks, or ``""`` on failure."""
    cmd = [*_base_cmd(server), "ls", "--json"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def list_sessions(server: str | None = None, *, timeout: int = 10) -> list[dict[str, Any]]:
    raw = active_sessions_blob(server, timeout=timeout)
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    sessions = data.get("sessions", []) if isinstance(data, dict) else []
    return [s for s in sessions if isinstance(s, dict)]


def discover_remote_hosts(env: Mapping[str, str] | None = None) -> list[RexHost]:
    """Parse ``REX_COCKPIT_HOSTS`` JSON into enabled remote Rex hosts."""
    source = os.environ if env is None else env
    raw = source.get("REX_COCKPIT_HOSTS", "").strip()
    if not raw:
        return []
    try:
        hosts = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(hosts, list):
        return []
    discovered: list[RexHost] = []
    for item in hosts:
        if not isinstance(item, dict) or not item.get("enabled", True):
            continue
        server = item.get("server")
        if isinstance(server, str) and server.strip():
            discovered.append(
                RexHost(
                    host_id=str(item.get("id") or "remote"),
                    server=server.strip(),
                    worktree_root=str(item.get("worktree_root") or "/home/hermes/repos/.worktrees"),
                )
            )
    return discovered


def run_ephemeral_command(
    server: str,
    label: str,
    command: Sequence[str],
    *,
    timeout: int = 90,
) -> str:
    """Create an ephemeral Rex session on *server*, run *command*, capture stdout, and kill it."""
    sid = ""
    base = _base_cmd(server)
    try:
        new_proc = subprocess.run(
            [*base, "new", label, "--json"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if new_proc.returncode != 0:
            detail = (new_proc.stderr or new_proc.stdout).strip()[:300]
            raise RexError(f"rex new failed: {detail}")
        sid = str(json.loads(new_proc.stdout)["session_id"])

        run_proc = subprocess.run(
            [
                *base,
                "run",
                "-s",
                sid,
                "--focus=false",
                "--keep-open",
                "--wait",
                "--json",
                "--",
                *command,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if run_proc.returncode != 0:
            detail = (run_proc.stderr or run_proc.stdout).strip()[:300]
            raise RexError(f"rex run failed (rc={run_proc.returncode}): {detail}")
        bid = str(json.loads(run_proc.stdout)["block_ids"][0])

        cap_proc = subprocess.run(
            [*base, "capture", "-s", sid, "-b", bid, "--trim", "--unwrap"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if cap_proc.returncode != 0:
            detail = (cap_proc.stderr or cap_proc.stdout).strip()[:300]
            raise RexError(f"rex capture failed: {detail}")
        return cap_proc.stdout
    except (OSError, subprocess.SubprocessError, KeyError, IndexError, json.JSONDecodeError) as exc:
        raise RexError(str(exc)[:300]) from exc
    finally:
        if sid:
            subprocess.run(
                [*base, "kill", sid],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
