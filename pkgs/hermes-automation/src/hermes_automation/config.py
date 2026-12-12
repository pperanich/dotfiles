"""Environment parsing and Hermes filesystem layout helpers."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class HermesPaths:
    """Resolved Hermes home, profile root, state directory, wiki, and worktrees."""

    hermes_home: Path
    state_root: Path
    state_dir: Path
    wiki_dir: Path
    user_home: Path

    @property
    def worktrees_dir(self) -> Path:
        return self.user_home / "repos" / ".worktrees"

    def state_file(self, filename: str) -> Path:
        return self.state_dir / filename

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> HermesPaths:
        source = os.environ if env is None else env
        user_home = Path(source.get("HOME", os.path.expanduser("~")))
        raw_hermes = source.get("HERMES_HOME")
        hermes_home = Path(raw_hermes) if raw_hermes else user_home / ".hermes"
        # Profile homes live under <root>/profiles/<name>.
        default_root = hermes_home.parent.parent if hermes_home.parent.name == "profiles" else hermes_home
        state_root = Path(source.get("HERMES_STATE_ROOT", str(default_root)))
        wiki_dir = Path(source.get("HERMES_WIKI_DIR", "/Users/hermes/wiki"))
        return cls(
            hermes_home=hermes_home,
            state_root=state_root,
            state_dir=hermes_home / "state",
            wiki_dir=wiki_dir,
            user_home=user_home,
        )


def env_csv(
    name: str,
    default: Sequence[str] = (),
    *,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Parse a comma-separated environment variable into trimmed non-empty strings."""
    source = os.environ if env is None else env
    raw = source.get(name, "").strip()
    if not raw:
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def env_float(name: str, default: float, *, env: Mapping[str, str] | None = None) -> float:
    source = os.environ if env is None else env
    raw = source.get(name, "").strip()
    return float(raw) if raw else default


def env_int(name: str, default: int, *, env: Mapping[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    raw = source.get(name, "").strip()
    return int(raw) if raw else default


def env_flag(name: str, *, env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return source.get(name, "").strip().lower() in {"1", "true", "yes"}
