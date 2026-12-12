"""Pre-filter script for the Hermes wiki/Honcho gardener cron job."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path

from hermes_automation.config import HermesPaths
from hermes_automation.hermes_store import count_recent_sessions, list_pending_wiki_reviews
from hermes_automation.state import load_json_state, save_json_state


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
            check=False,
        )
    except Exception as exc:
        return False, f"validate_wiki.py failed to execute: {exc}"
    if proc.returncode == 0:
        return True, ""
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return False, output[:2000]


def run_check(
    wiki_dir: Path,
    state_root: Path,
    state_path: Path,
    *,
    now_ts: float | None = None,
) -> str:
    now = time.time() if now_ts is None else now_ts
    loaded, ok = load_json_state(state_path)
    if ok and loaded is not None:
        try:
            last_check = float(loaded.get("last_check_ts", 0.0))
        except (TypeError, ValueError):
            last_check = 0.0
    else:
        # First run scans the past 24 hours instead of the entire archive.
        last_check = now - 86400.0

    valid_ok, valid_err = validate_wiki(wiki_dir)
    reviews = list_pending_wiki_reviews(wiki_dir)
    sessions = count_recent_sessions(state_root, last_check)

    save_json_state(state_path, {"last_check_ts": now})

    if valid_ok and not reviews and not sessions:
        return "wakeAgent=false"

    lines = [
        f"Wiki directory: {wiki_dir}",
        f"Validation: {'ok' if valid_ok else 'FAILED'}",
    ]
    if not valid_ok and valid_err:
        lines.append(f"Validation output:\n```\n{valid_err}\n```")
    lines.append("Pending Silver review files (`review/`): " + (", ".join(reviews) if reviews else "none"))
    if sessions:
        summary = ", ".join(f"{item['profile']}={item['count']}" for item in sessions)
        lines.append(f"Profiles with new active sessions since last check: {summary}")
    else:
        lines.append("Profiles with new active sessions since last check: none")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="wiki-garden-check",
        description="Pre-filter for the Hermes wiki/Honcho gardener cron job.",
    )


def main(argv: Sequence[str] | None = None) -> int:
    _build_parser().parse_args(argv)
    paths = HermesPaths.from_env()
    print(run_check(paths.wiki_dir, paths.state_root, paths.state_file("wiki-garden.json")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
