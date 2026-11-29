"""NixOS switching and nixos-anywhere --extra-files host key staging."""

from __future__ import annotations

import os
from pathlib import Path

from .system import System, expand_tilde
from .ui import UI, InstallError


def prepare_nixos_anywhere_extra_files(
    sys: System,
    ui: UI,
    raw_dir: str,
    *,
    host: str | None = None,
    dry_run: bool = False,
) -> str | None:
    """Create <dir>/etc/ssh/ssh_host_ed25519_key (0600) and print its age1 recipient to stdout."""
    target = expand_tilde(raw_dir, sys.home)
    if not sys.which("ssh-keygen"):
        raise InstallError("ssh-keygen not found; cannot generate SSH host key")
    ssh_to_age = sys.resolve_cmd("ssh-to-age")
    if not ssh_to_age:
        raise InstallError("ssh-to-age not found on PATH")

    ssh_dir = target / "etc" / "ssh"
    key = ssh_dir / "ssh_host_ed25519_key"
    pub = Path(f"{key}.pub")
    comment = f"root@{host or 'nixos'}"

    if dry_run:
        ui.info(f"dry run: would create {key} (0600) and derive age1 recipient")
        return None

    ssh_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(target / "etc", 0o755)
    os.chmod(ssh_dir, 0o755)

    if key.exists():
        ui.info(f"reusing existing host key at {key}")
    else:
        ui.step(f"Generating ephemeral SSH host key at {key}")
        sys.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(key), "-q"],
            check=True,
        )
    os.chmod(key, 0o600)
    if pub.exists():
        os.chmod(pub, 0o644)

    res = sys.run([ssh_to_age, "-i", str(pub)], capture=True)
    recipient = res.stdout.strip()
    if res.returncode != 0 or not recipient.startswith("age1"):
        raise InstallError(f"could not derive an age recipient from {pub}")

    host_label = host or "<host>"
    ui.info(f"SSH public key: {pub.read_text(encoding='utf-8').strip()}")
    ui.info(f"Age recipient:  {recipient}")
    ui.info("Next steps for nixos-anywhere:")
    ui.info(f"  1. Add '&{host_label} {recipient}' to sops/.sops.yaml")
    ui.info(f"  2. sops --config sops/.sops.yaml updatekeys sops/machines/{host_label}.yaml")
    ui.info(
        f'  3. nix run github:nix-community/nixos-anywhere -- --extra-files "{target}" '
        f"--flake .#{host_label} root@<target-ip>"
    )
    ui.info(f'  4. shred -u "{key}" && rm -rf "{target}"  (or rm -rf "{target}" on APFS/tmpfs)')
    ui.println(recipient)
    return recipient


def switch_nixos(sys: System, ui: UI, flake_dir: Path, host: str) -> None:
    rebuild = sys.resolve_cmd("nixos-rebuild")
    if not rebuild:
        raise InstallError(
            "nixos-rebuild not found; this does not look like a NixOS system "
            "(use --home-only for standalone home-manager instead)"
        )
    ui.step(f"Switching NixOS for {host}")
    sys.run_as_root([rebuild, "switch", "--flake", f"{flake_dir}#{host}"])
