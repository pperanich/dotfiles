"""Shared test fixtures, stub builders, and helpers for dotfiles-installer tests."""

from __future__ import annotations

import io
import os
import shutil
import stat
import sys
from pathlib import Path

from dotfiles_installer.system import System
from dotfiles_installer.ui import UI


def find_repo_root() -> Path:
    env_root = os.environ.get("REPO_ROOT")
    if env_root:
        return Path(env_root)
    # Walk upwards from pkgs/dotfiles-installer/tests/helpers.py
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "templates").is_dir() and (parent / "sops").is_dir():
            return parent
    raise RuntimeError("could not locate repository root (set REPO_ROOT)")


REPO_ROOT = find_repo_root()


def write_stub(bin_dir: Path, name: str, body: str) -> Path:
    """Create an executable shell script stub inside bin_dir."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / name
    path.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def make_ui(
    *,
    assume_yes: bool = False,
    inputs: str | None = None,
    has_tty: bool = True,
) -> tuple[UI, io.StringIO, io.StringIO, io.StringIO]:
    """Build a UI backed by in-memory StringIO streams (never touches /dev/tty)."""
    out = io.StringIO()
    err = io.StringIO()
    tty_out = io.StringIO()
    tty_in = io.StringIO(inputs or "") if has_tty else None
    ui = UI(
        assume_yes=assume_yes,
        out=out,
        err=err,
        tty_in=tty_in,
        tty_out=tty_out if has_tty else None,
        env={"NO_COLOR": "1", "TERM": "dumb"},
        use_questionary=False,
    )
    if not has_tty:
        ui.have_tty = lambda: False  # type: ignore[method-assign]
    return ui, out, err, tty_out


def make_system(
    tmp: Path,
    *,
    os_name: str = "darwin",
    arch: str = "arm64",
    user: str = "pperanich",
    bin_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
    euid: int = 501,
) -> System:
    home = tmp / "home"
    etc = tmp / "etc"
    home.mkdir(parents=True, exist_ok=True)
    etc.mkdir(parents=True, exist_ok=True)
    rosetta = tmp / "rosetta"

    path_parts: list[str] = []
    if bin_dir is not None:
        bin_dir.mkdir(parents=True, exist_ok=True)
        path_parts.append(str(bin_dir))
    if os.environ.get("PATH"):
        path_parts.append(os.environ["PATH"])

    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USER"] = user
    env["PATH"] = ":".join(path_parts)
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    if extra_env:
        env.update(extra_env)

    return System(
        os_name=os_name,
        arch=arch,
        home=home,
        user=user,
        etc_dir=etc,
        rosetta_path=rosetta,
        no_default_paths=True,
        env=env,
        euid=euid,
    )


def copy_writable_file(src: Path, dst: Path) -> Path:
    """Copy a file (possibly from read-only /nix/store) and make it owner-writable."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    dst.chmod(0o644)
    return dst


def copy_writable_tree(src: Path, dst: Path) -> Path:
    """Copy a directory tree (possibly from read-only /nix/store) and make everything owner-writable."""
    shutil.copytree(src, dst)
    for root, dirs, files in os.walk(dst):
        root_p = Path(root)
        root_p.chmod(root_p.stat().st_mode | stat.S_IWUSR | stat.S_IXUSR)
        for d in dirs:
            dp = root_p / d
            dp.chmod(dp.stat().st_mode | stat.S_IWUSR | stat.S_IXUSR)
        for f in files:
            fp = root_p / f
            if not fp.is_symlink():
                fp.chmod(fp.stat().st_mode | stat.S_IWUSR)
    return dst


def ensure_sys_path() -> None:
    pkg_root = Path(__file__).resolve().parents[1]
    if str(pkg_root) not in sys.path:
        sys.path.insert(0, str(pkg_root))
