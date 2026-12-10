#!/usr/bin/env python3
"""Pre-filter script for the Hermes wiki/Honcho gardener cron job."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any


def validate_wiki(wiki_dir: Path) -> tuple[bool, str]:
    script = wiki_dir / "scripts" / "validate_wiki.py"
    if not script.is_file() or shutil.which("uv") is None:
        return True, ""
    try:
        proc = subprocess.run(
            ["uv", "run", "--with", "pyyaml", "python", "scripts/validate_wiki.py", "--no-manifest"],
            cwd=str(wiki_dir),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception as exc:
        return False, f"validate_wiki.py failed to execute: {exc}"
    if proc.returncode == 0:
        return True, ""
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return False, output[:2000]


def list_pending_reviews(wiki_dir: Path) -> list[str]:
    review_dir = wiki_dir / "review"
    if not review_dir.is_dir():
        return []
    items = [
        p.name
        for p in sorted(review_dir.glob("*.md"))
        if p.name not in ("README.md",)
    ]
    return items


def count_recent_sessions(state_root: Path, since_ts: float) -> list[dict[str, Any]]:
    dbs: list[tuple[str, Path]] = []
    root_db = state_root / "state.db"
    if root_db.is_file():
        dbs.append(("default", root_db))
    profiles_dir = state_root / "profiles"
    if profiles_dir.is_dir():
        for prof in sorted(profiles_dir.iterdir()):
            db = prof / "state.db"
            if db.is_file():
                dbs.append((prof.name, db))

    results: list[dict[str, Any]] = []
    for name, db_path in dbs:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            try:
                cur = conn.execute(
                    """
                    SELECT count(*)
                    FROM sessions
                    WHERE COALESCE(last_activity_at, started_at) > ?
                      AND COALESCE(hidden, 0) = 0
                      AND COALESCE(message_count, 0) > 0
                    """,
                    (since_ts,),
                )
                count = int(cur.fetchone()[0])
            finally:
                conn.close()
        except Exception:
            continue
        if count > 0:
            results.append({"profile": name, "count": count})
    return results


def run_check(wiki_dir: Path, state_root: Path, state_path: Path, now_ts: float | None = None) -> str:
    now = time.time() if now_ts is None else now_ts
    last_check = 0.0
    if state_path.is_file():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            last_check = float(data.get("last_check_ts", 0.0))
        except Exception:
            last_check = 0.0
    else:
        # First run scans the past 24 hours instead of the entire archive.
        last_check = now - 86400.0

    valid_ok, valid_err = validate_wiki(wiki_dir)
    reviews = list_pending_reviews(wiki_dir)
    sessions = count_recent_sessions(state_root, last_check)

    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"last_check_ts": now}, indent=2), encoding="utf-8")
    os.replace(tmp, state_path)

    if valid_ok and not reviews and not sessions:
        return "wakeAgent=false"

    lines = [
        f"Wiki directory: {wiki_dir}",
        f"Validation: {'ok' if valid_ok else 'FAILED'}",
    ]
    if not valid_ok and valid_err:
        lines.append(f"Validation output:\n```\n{valid_err}\n```")
    if reviews:
        lines.append("Pending Silver review files (`review/`): " + ", ".join(reviews))
    else:
        lines.append("Pending Silver review files (`review/`): none")
    if sessions:
        summary = ", ".join(f"{item['profile']}={item['count']}" for item in sessions)
        lines.append(f"Profiles with new active sessions since last check: {summary}")
    else:
        lines.append("Profiles with new active sessions since last check: none")
    return "\n".join(lines)


def main() -> int:
    wiki_dir = Path(os.environ.get("HERMES_WIKI_DIR", "/Users/hermes/wiki"))
    hermes_home = Path(os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")))
    # Profile homes live at <root>/profiles/<name>; resolve root state dir from HERMES_HOME.
    default_root = hermes_home.parent.parent if hermes_home.parent.name == "profiles" else hermes_home
    state_root = Path(os.environ.get("HERMES_STATE_ROOT", str(default_root)))
    state_path = hermes_home / "state" / "wiki-garden.json"
    print(run_check(wiki_dir, state_root, state_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
