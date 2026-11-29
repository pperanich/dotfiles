"""macOS (nix-darwin) onboarding, YubiKey self-enrollment, and switching."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

from .sops_enroll import (
    DarwinKeys,
    detect_yubikey_identities,
    ensure_local_darwin_keys,
    ensure_yubikey_identity_file,
    print_darwin_enrollment_facts,
    run_sops_updatekeys,
    sops_file_recipients,
    update_lib_default_ssh_keys,
    update_personal_sops_yaml,
    update_rex_init_lua,
    update_router_dhcp_reservation,
    update_ssh_host_keys,
)
from .system import HOMEBREW_INSTALLER_URL_DEFAULT, System, expand_tilde, require_valid_names
from .ui import UI, InstallError


def plan_darwin_prereqs(sys: System) -> str:
    parts: list[str] = []
    parts.append("CLT: ok" if sys.darwin_has_clt() else "CLT: missing")
    if sys.arch == "arm64":
        parts.append("Rosetta: ok" if sys.rosetta_path.is_file() else "Rosetta: missing")
    parts.append("Homebrew: ok" if sys.resolve_brew() else "Homebrew: missing")
    host_key = sys.etc_dir / "ssh" / "ssh_host_ed25519_key"
    parts.append("host-ssh: ok" if host_key.exists() else "host-ssh: missing")
    age_key = sys.home / ".config" / "sops" / "age" / "keys.txt"
    parts.append("age-key: ok" if age_key.exists() else "age-key: missing")
    yk = detect_yubikey_identities(sys)
    parts.append(f"YubiKey: detected ({len(yk)})" if yk else "YubiKey: none")
    if not sys.resolve_cmd("darwin-rebuild"):
        conflicts = sys.darwin_etc_conflicts()
        if conflicts:
            parts.append(f"etc-backup: {' '.join(conflicts)}")
    return ", ".join(parts)


def ensure_hostnames(sys: System, ui: UI, host: str) -> None:
    if not sys.which("scutil"):
        return
    current = {
        key: sys.run(["scutil", "--get", key], capture=True).stdout.strip()
        for key in ("HostName", "LocalHostName", "ComputerName")
    }
    if all(val == host for val in current.values()):
        ui.info(f"macOS hostnames already set to {host}")
        return
    sys.sudo_preflight(ui)
    ui.step(f"Setting macOS hostnames to {host}")
    for key in ("HostName", "LocalHostName", "ComputerName"):
        sys.run_as_root(["scutil", "--set", key, host])


def prepare_darwin(sys: System, ui: UI, host: str | None, *, dry_run: bool = False) -> DarwinKeys | None:
    """Pre-enrollment mode (--prepare-darwin): hostnames, local keys, and 5 public facts."""
    if sys.os_name != "darwin":
        raise InstallError(f"--prepare-darwin only runs on macOS (detected: {sys.os_name or 'unknown'})")

    target_host = host or sys.detect_hostname()
    if not target_host:
        raise InstallError("could not determine hostname; pass --host <name>")
    require_valid_names(target_host)

    host_key = sys.etc_dir / "ssh" / "ssh_host_ed25519_key"
    user_ssh_key = sys.home / ".ssh" / "id_ed25519"
    age_key_file = sys.home / ".config" / "sops" / "age" / "keys.txt"

    if dry_run:
        yk = detect_yubikey_identities(sys)
        ui.print_kv_table(
            "darwin pre-enrollment plan",
            [
                ("Host", target_host),
                ("Nix", sys.nix_version() or "not installed"),
                (
                    "Host SSH key",
                    "exists (reuse)" if host_key.is_file() else f"will generate at {host_key}",
                ),
                (
                    "User SSH key",
                    "exists (reuse)" if user_ssh_key.is_file() else f"will generate at {user_ssh_key}",
                ),
                (
                    "User age key",
                    "exists (reuse)" if age_key_file.is_file() else f"will generate at {age_key_file}",
                ),
                ("YubiKey", f"detected ({len(yk)})" if yk else "not detected"),
            ],
        )
        ui.info("dry run, nothing to do")
        return None

    for cmd in ("ssh-keygen", "scutil"):
        if not sys.which(cmd):
            raise InstallError(f"required command not found: {cmd}")

    if not sys.darwin_has_clt():
        ui.warn("Xcode Command Line Tools are not installed yet")
        ui.warn("run 'xcode-select --install' before running the full switch")

    ensure_hostnames(sys, ui, target_host)
    keys = ensure_local_darwin_keys(sys, ui, target_host)
    print_darwin_enrollment_facts(ui, target_host, keys)
    return keys


def _host_needs_sops_enrollment(
    flake_dir: Path,
    host: str,
    keys: DarwinKeys,
) -> tuple[bool, list[str]]:
    """Return (needs_enrollment, rel_sops_files_missing_recipient)."""
    sops_yaml = flake_dir / "sops" / ".sops.yaml"
    if not sops_yaml.is_file():
        return False, []

    targets: list[str] = []
    machine_sops = flake_dir / "sops" / "machines" / f"{host}.yaml"
    if machine_sops.is_file() and keys.host_age not in sops_file_recipients(machine_sops):
        targets.append(f"sops/machines/{host}.yaml")

    desktop_sops = flake_dir / "sops" / "users" / "pperanich-desktop.yaml"
    if desktop_sops.is_file() and keys.user_age not in sops_file_recipients(desktop_sops):
        targets.append("sops/users/pperanich-desktop.yaml")

    return bool(targets), targets


def enroll_personal_darwin_if_needed(
    sys: System,
    ui: UI,
    flake_dir: Path,
    host: str,
) -> list[str]:
    """Ensure local keys exist; if not yet SOPS recipients, self-enroll via YubiKey or print facts.

    Returns a list of post-switch operator reminders when repo files were updated locally.
    """
    sops_yaml = flake_dir / "sops" / ".sops.yaml"
    machine_sops = flake_dir / "sops" / "machines" / f"{host}.yaml"
    desktop_sops = flake_dir / "sops" / "users" / "pperanich-desktop.yaml"
    if not sops_yaml.is_file() or (not machine_sops.is_file() and not desktop_sops.is_file()):
        return []

    keys = ensure_local_darwin_keys(sys, ui, host)
    needs_enroll, missing_targets = _host_needs_sops_enrollment(flake_dir, host, keys)
    if not needs_enroll:
        return []

    ui.info(f"{host} is not yet a recipient in: {', '.join(missing_targets)}")
    yk_file = ensure_yubikey_identity_file(sys, ui)
    if yk_file is None:
        print_darwin_enrollment_facts(ui, host, keys)
        raise InstallError(
            f"{host} is not yet enrolled in sops; plug in an admin YubiKey and re-run, "
            "or register the facts above on your admin Mac"
        )

    ui.step(f"Self-enrolling {host} into {sops_yaml.relative_to(flake_dir)} using YubiKey")
    update_personal_sops_yaml(
        sops_yaml,
        host=host,
        host_age=keys.host_age,
        user_age=keys.user_age if desktop_sops.is_file() else None,
    )
    run_sops_updatekeys(sys, ui, flake_dir, yk_file, missing_targets)

    edited_files = ["sops/.sops.yaml", *missing_targets]
    reminders: list[str] = []

    sshd_enabled = sys.nix_eval_json(
        f"{flake_dir}#darwinConfigurations.{host}.config.services.openssh.enable"
    )
    if sshd_enabled is True:
        if update_ssh_host_keys(flake_dir, host, keys.host_ssh_pub):
            edited_files.append("lib/ssh-host-keys.nix")
            ui.info(f"pinned {host} host SSH key in lib/ssh-host-keys.nix")

    # Prompt before touching fleet-wide files so operator retains explicit control.
    if (flake_dir / "lib" / "default.nix").is_file():
        if ui.ask_yes_no(
            f"Add {host}'s user SSH key to lib/default.nix (sshKeys)?",
            default=True,
            assume_yes_value=False,
        ):
            add_deploy = ui.ask_yes_no(
                f"Also grant {host} root deploy-rs access (lib.my.deploySshKeys)?",
                default=True,
                assume_yes_value=False,
            )
            if update_lib_default_ssh_keys(
                flake_dir, host, keys.user_ssh_pub, add_to_deploy=add_deploy
            ):
                edited_files.append("lib/default.nix")
                ui.info(f"added {host} SSH key to lib/default.nix")

    if keys.eth_mac and (flake_dir / "machines" / "pp-router1" / "configuration.nix").is_file():
        port_desc = f"{keys.eth_dev} / {keys.eth_port}" if keys.eth_port else str(keys.eth_dev)
        if ui.ask_yes_no(
            f"Add static Ethernet DHCP reservation for {host} ({keys.eth_mac} on {port_desc}) on pp-router1?",
            default=True,
            assume_yes_value=False,
        ):
            changed, assigned_ip = update_router_dhcp_reservation(
                flake_dir, host, keys.eth_mac
            )
            if changed:
                edited_files.append("machines/pp-router1/configuration.nix")
                ui.info(f"reserved 10.0.0.{assigned_ip} for {host} on pp-router1")

    if sshd_enabled is True and (flake_dir / "home" / ".config" / "rex" / "init.lua").is_file():
        if ui.ask_yes_no(
            f"Add ssh://{host}.pp-ts to home/.config/rex/init.lua?",
            default=True,
            assume_yes_value=False,
        ):
            if update_rex_init_lua(flake_dir, host):
                edited_files.append("home/.config/rex/init.lua")
                ui.info(f"added {host} to home/.config/rex/init.lua")

    reminders.append(f"Review local repo changes ({', '.join(edited_files)}), run `nix fmt`, commit, and push.")
    reminders.append(
        f"Upload {sys.home / '.ssh' / 'id_ed25519.pub'} to GitHub and Gitea before pushing."
    )
    if sys.which("git"):
        origin = sys.run(
            ["git", "-C", str(flake_dir), "remote", "get-url", "origin"], capture=True
        ).stdout.strip()
        if origin.startswith("https://github.com/"):
            ssh_origin = "git@github.com:" + origin.removeprefix("https://github.com/")
            reminders.append(
                f"Switch origin to SSH after uploading your key: `git -C {flake_dir} remote set-url origin {ssh_origin}` "
                "(and add Gitea with `git@gitea.prestonperanich.com:pperanich/dotfiles.git`)."
            )
    reminders.append(
        "Deploy fleet hosts (pp-router1, pp-nas1, pp-wsl1) from an existing admin Mac and enroll in Headscale (`sudo tailscale-headscale-up --auth-key <key>`)."
    )
    return reminders


def ensure_darwin_prereqs(
    sys: System,
    ui: UI,
    flake_dir: Path,
    host: str,
) -> list[str]:
    """Verify CLT/Rosetta/Homebrew, enroll personal SOPS keys if needed, and verify SOPS keys exist."""
    if not sys.darwin_has_clt():
        raise InstallError(
            "Xcode Command Line Tools are not installed; run `xcode-select --install`, "
            "wait for completion, and re-run"
        )

    ensure_hostnames(sys, ui, host)

    if sys.darwin_needs_rosetta():
        ui.warn("Rosetta 2 is not installed (needed by Colima's vz Rosetta support)")
        if ui.ask_yes_no("Install Rosetta 2 now?", default=True):
            ui.step("Installing Rosetta 2")
            sys.run(["softwareupdate", "--install-rosetta", "--agree-to-license"], check=True)
        else:
            ui.warn("skipping Rosetta 2; install later with: softwareupdate --install-rosetta --agree-to-license")

    brew_enabled = sys.nix_eval_json(
        f"{flake_dir}#darwinConfigurations.{host}.config.homebrew.enable"
    )
    if brew_enabled is None:
        brew_enabled = True
    if brew_enabled is True and not sys.resolve_brew():
        brew_url = sys.env.get("HOMEBREW_INSTALLER_URL", HOMEBREW_INSTALLER_URL_DEFAULT)
        ui.warn(f"Homebrew is not installed, but darwinConfigurations.{host} enables homebrew")
        if ui.ask_yes_no("Install Homebrew now?", default=True):
            ui.step("Installing Homebrew")
            brew_env = dict(sys.env)
            brew_env["NONINTERACTIVE"] = "1"
            script = sys.run(
                ["curl", "--proto", "=https", "--tlsv1.2", "-fsSL", brew_url],
                check=True,
                capture=True,
            ).stdout
            sys.run(["/bin/bash", "-c", script], check=True, env=brew_env, use_tty=True)
            if not sys.resolve_brew():
                raise InstallError("Homebrew installer finished but 'brew' was not found")
        else:
            raise InstallError(
                f"Homebrew is required before switching {host}; "
                f'install it with: /bin/bash -c "$(curl -fsSL {brew_url})"'
            )

    reminders = enroll_personal_darwin_if_needed(sys, ui, flake_dir, host)

    # Final fail-fast check for any host (personal or external/downstream flake).
    sys_secret_count = sys.nix_eval_json(
        f"{flake_dir}#darwinConfigurations.{host}.config.sops.secrets",
        apply="s: builtins.length (builtins.attrNames s)",
    )
    host_key = sys.etc_dir / "ssh" / "ssh_host_ed25519_key"
    if isinstance(sys_secret_count, int) and sys_secret_count > 0 and not host_key.exists():
        raise InstallError(
            f"missing SSH host key {host_key} required by sops-nix; "
            f"create it with `sudo ssh-keygen -t ed25519 -N '' -f {host_key}`, "
            "add its ssh-to-age recipient to sops/.sops.yaml, and run sops updatekeys"
        )

    hm_key_file = sys.nix_eval_raw(
        f"{flake_dir}#darwinConfigurations.{host}.config.home-manager.users.{sys.user}.sops.age.keyFile"
    )
    if hm_key_file and not expand_tilde(hm_key_file, sys.home).exists():
        raise InstallError(
            f"missing home-manager sops age key: {hm_key_file}; "
            "generate it (or run with --prepare-darwin / plug in an admin YubiKey) before switching"
        )

    return reminders


def backup_darwin_etc_conflicts(sys: System, ui: UI, built_system: Path) -> None:
    conflicts = sys.darwin_etc_conflicts(built_system)
    if not conflicts:
        return
    ui.warn(f"nix-darwin manages these existing files under {sys.etc_dir}:")
    for rel in conflicts:
        ui.warn(f"  {sys.etc_dir / rel} -> {sys.etc_dir / (rel + '.before-nix-darwin')}")
    ui.confirm("Move these files aside to .before-nix-darwin before activating?")

    for rel in conflicts:
        src = sys.etc_dir / rel
        dst = Path(f"{src}.before-nix-darwin")
        if dst.exists():
            dst = Path(f"{dst}.{int(time.time())}")
        sys.run_as_root(["mv", str(src), str(dst)])


def switch_darwin(sys: System, ui: UI, flake_dir: Path, host: str) -> None:
    rebuild = sys.resolve_cmd("darwin-rebuild")
    if rebuild:
        sys.sudo_preflight(ui)
        ui.step(f"Switching nix-darwin for {host}")
        sys.run_as_root([rebuild, "switch", "--flake", f"{flake_dir}#{host}"])
        return

    sys.bootstrapped = True
    # Refresh sudo after Rosetta/Homebrew/YubiKey prompts so build/switch aren't interrupted.
    sys.sudo_preflight(ui)
    ui.step(f"Bootstrapping nix-darwin for {host} (first run)")
    nix_bin = sys.nix_bin()
    nix_opts: list[str] = []

    extra_subs = sys.nix_eval_raw(
        f"{flake_dir}#darwinConfigurations.{host}.config.determinateNix.customSettings.extra-substituters",
        apply='xs: builtins.concatStringsSep " " xs',
    )
    extra_keys = sys.nix_eval_raw(
        f"{flake_dir}#darwinConfigurations.{host}.config.determinateNix.customSettings.extra-trusted-public-keys",
        apply='xs: builtins.concatStringsSep " " xs',
    )
    if extra_subs:
        nix_opts.extend(["--option", "extra-substituters", extra_subs])
    if extra_keys:
        nix_opts.extend(["--option", "extra-trusted-public-keys", extra_keys])

    with tempfile.TemporaryDirectory(prefix="dotfiles-darwin-") as td:
        out = Path(td) / "darwin-system"
        sys.run_as_root(
            [
                nix_bin,
                "build",
                "--out-link",
                str(out),
                *nix_opts,
                f"{flake_dir}#darwinConfigurations.{host}.system",
            ],
            set_home=True,
        )
        try:
            backup_darwin_etc_conflicts(sys, ui, out)
            sys.sudo_preflight(ui)
            sys.run_as_root(
                [str(out / "sw" / "bin" / "darwin-rebuild"), "switch", "--flake", f"{flake_dir}#{host}"]
            )
        finally:
            if out.exists() or out.is_symlink():
                sys.run_as_root(["rm", "-f", str(out)], check=False)
