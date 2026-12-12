"""Timestamp parsing utilities normalized to UTC epoch seconds."""

from __future__ import annotations

import datetime
from typing import Any


def utc_now_ts() -> float:
    return datetime.datetime.now(datetime.UTC).timestamp()


def parse_timestamp(raw: Any) -> float | None:
    """Parse an epoch int/float, numeric string, or ISO-8601 string into UTC epoch seconds."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        dt = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.UTC)
    return dt.timestamp()


def parse_systemd_timestamp(raw: str) -> float:
    """Parse ``systemctl --timestamp=unix`` values like ``@1797050438`` into epoch seconds."""
    text = raw.strip()
    if text.startswith("@"):
        text = text[1:]
    try:
        val = float(text)
    except ValueError:
        return 0.0
    return val if val > 0 else 0.0
