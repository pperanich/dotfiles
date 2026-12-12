"""Atomic JSON state persistence for Hermes cron jobs."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def load_json_state(path: Path) -> tuple[dict[str, Any] | None, bool]:
    """Load a JSON object from *path*. Returns ``(data, loaded_ok)``."""
    if not path.is_file():
        return None, False
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None, False
    if not isinstance(parsed, dict):
        return None, False
    return parsed, True


def save_json_state(path: Path, data: dict[str, Any]) -> None:
    """Atomically write *data* as sorted, indented UTF-8 JSON with owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
