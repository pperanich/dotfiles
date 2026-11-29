"""Standalone home-manager switching and architecture guard."""

from __future__ import annotations

import tempfile
from pathlib import Path

from .system import System
from .ui import UI, InstallError


def switch_home_manager(sys: System, ui: UI, flake_dir: Path, user: str) -> None:
    want = sys.nix_eval_raw(f"{flake_dir}#homeConfigurations.{user}.pkgs.stdenv.hostPlatform.system")
    have = sys.current_system()
    if want and have and want != have:
        raise InstallError(
            f"homeConfigurations.{user} is built for {want}, this machine is {have}; "
            "adjust the pinned system in modules/flake-parts/home.nix"
        )

    hm = sys.resolve_cmd("home-manager")
    if hm:
        ui.step(f"Switching home-manager for {user}")
        sys.run([hm, "switch", "--flake", f"{flake_dir}#{user}"], check=True)
        return

    sys.bootstrapped = True
    ui.step(f"Bootstrapping home-manager for {user} (first run)")
    nix_bin = sys.nix_bin()
    with tempfile.TemporaryDirectory(prefix="dotfiles-hm-") as td:
        out = Path(td) / "home-manager"
        sys.run(
            [
                nix_bin,
                "build",
                "--out-link",
                str(out),
                f"{flake_dir}#homeConfigurations.{user}.activationPackage",
            ],
            check=True,
        )
        sys.run([str(out / "activate")], check=True)
