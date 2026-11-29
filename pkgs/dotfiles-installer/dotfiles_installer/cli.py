"""CLI entry point, argument parsing, plan rendering, and user-path routing."""

from __future__ import annotations

import argparse
import sys as py_sys
from pathlib import Path

from .darwin import ensure_darwin_prereqs, plan_darwin_prereqs, prepare_darwin, switch_darwin
from .home import switch_home_manager
from .nixos import prepare_nixos_anywhere_extra_files, switch_nixos
from .system import System
from .templates import scaffold_template
from .ui import UI, InstallError, UserAbort


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="install.sh",
        description="Bootstrap a Nix-based system configuration from this dotfiles flake.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Modes:\n"
            "  Default interactive run offers to switch this machine (when defined in machines/)\n"
            "  or scaffold a new flake from #dendritic or #private.\n"
            "  On a personal Mac with an admin YubiKey attached, missing SOPS recipients are\n"
            "  self-enrolled locally before switching.\n"
        ),
    )
    parser.add_argument("--host", default="", help="Flake configuration to apply (default: local hostname)")
    parser.add_argument(
        "--home-only",
        action="store_true",
        help="Apply standalone home-manager instead of the system config",
    )
    parser.add_argument(
        "--prepare-extra-files",
        "--extra-files-dir",
        dest="extra_files_dir",
        default="",
        metavar="DIR",
        help="Generate DIR/etc/ssh/ssh_host_ed25519_key (0600) and print its age1 recipient",
    )
    parser.add_argument(
        "--prepare-darwin",
        action="store_true",
        help="Set macOS hostnames, generate local host/user SSH and age keys, and print public facts",
    )
    parser.add_argument("--dir", dest="clone_dir", default="", help="Clone directory (passed by shim)")
    parser.add_argument("--ref", dest="repo_ref", default="main", help="Git branch or tag (default: main)")
    parser.add_argument("--repo", dest="repo_url", default="", help="Repository URL (passed by shim)")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan and exit without changing anything")
    parser.add_argument("-y", "--yes", dest="assume_yes", action="store_true", help="Skip confirmation prompts")

    # Internal handoff arguments passed by bin/install.sh shim
    parser.add_argument("--flake-dir", default="", help=argparse.SUPPRESS)
    parser.add_argument("--source-mode", default="local", help=argparse.SUPPRESS)
    parser.add_argument("--bootstrapped", action="store_true", help=argparse.SUPPRESS)
    return parser


def resolve_mode(sys: System, *, home_only: bool) -> str:
    if home_only:
        return "home"
    if sys.os_name == "darwin":
        return "darwin"
    if sys.is_nixos():
        return "nixos"
    return "home"


def local_target_exists(flake_dir: Path, mode: str, host: str, user: str) -> bool:
    if mode == "home":
        return (flake_dir / "home-profiles" / (host or user)).is_dir()
    if not host:
        return False
    if (flake_dir / "machines" / host).is_dir():
        return True
    return any((flake_dir / "machines").glob(f"*/{host}"))


def target_output(mode: str) -> str:
    return {
        "darwin": "darwinConfigurations",
        "nixos": "nixosConfigurations",
        "home": "homeConfigurations",
    }[mode]


def print_plan(
    sys: System,
    ui: UI,
    *,
    flake_dir: Path,
    source_mode: str,
    mode: str,
    host: str,
    repo_url: str,
    repo_ref: str,
) -> None:
    if source_mode == "clone":
        source_desc = f"{flake_dir} (clone {repo_url} @ {repo_ref})"
    elif source_mode == "update":
        source_desc = f"{flake_dir} (update to {repo_ref})"
    else:
        source_desc = f"{flake_dir} (existing checkout)"

    matched = local_target_exists(flake_dir, mode, host, sys.user)
    if matched:
        action_desc = {
            "home": f"home-manager switch  ->  {flake_dir}#{host or sys.user}",
            "darwin": f"darwin-rebuild switch  ->  {flake_dir}#{host}",
            "nixos": f"nixos-rebuild switch  ->  {flake_dir}#{host}",
        }[mode]
    else:
        kind_noun = "profile" if mode == "home" else "host"
        action_desc = f"prompt (scaffold template or pick an existing {kind_noun})"

    rows: list[tuple[str, str]] = [
        ("Source", source_desc),
        ("System", f"{sys.os_name} ({sys.arch})"),
    ]
    if mode != "home":
        rows.append(("Host", host if matched else f"{host} (not in this flake)"))
    rows.extend(
        [
            ("User", sys.user),
            ("Nix", sys.nix_version() or "not installed"),
        ]
    )
    if mode == "darwin":
        rows.append(("Darwin", plan_darwin_prereqs(sys)))
    rows.append(("Action", action_desc))
    ui.print_kv_table("dotfiles installer", rows)


def choose_main_action(
    ui: UI,
    *,
    flake_dir: Path,
    mode: str,
    host: str,
    user: str,
) -> str:
    if ui.assume_yes:
        return "switch"
    if not ui.have_tty():
        raise InstallError("no terminal available to choose; re-run with --yes to switch")

    if local_target_exists(flake_dir, mode, host, user):
        target_label = host or user
        return ui.select(
            "What would you like to do?",
            [
                ("switch", f"Switch this machine, using {target_label}"),
                ("dendritic", "Scaffold a configuration of my own, from the dendritic template"),
                ("private", "Scaffold a private flake that consumes this one"),
                ("quit", "Quit"),
            ],
            default="switch",
        )

    pick_label = (
        "Switch this machine to an existing home-manager profile in this flake"
        if mode == "home"
        else "Switch this machine to an existing host in this flake"
    )
    return ui.select(
        "What would you like to do?",
        [
            ("dendritic", "Scaffold a configuration of my own, from the dendritic template"),
            ("private", "Scaffold a private flake that consumes this one"),
            ("pick", pick_label),
            ("quit", "Quit"),
        ],
        default="dendritic",
    )


def pick_flake_target(sys: System, ui: UI, flake_dir: Path, mode: str) -> str:
    """Prompt the user to pick one of the flake's available targets for the current mode."""
    output = target_output(mode)
    names = sys.flake_attr_names(flake_dir, output)
    if not names:
        raise InstallError(f"no {output} found in {flake_dir}")
    prompt = "Select home-manager profile" if mode == "home" else "Select host"
    return ui.select(prompt, [(name, name) for name in names], default=names[0])


def resolve_flake_target(
    sys: System,
    ui: UI,
    flake_dir: Path,
    mode: str,
    host: str,
) -> tuple[str, str]:
    """Ensure the requested configuration exists in flake outputs; offer alternatives if not.

    Returns (action, resolved_host) where action is 'switch', 'dendritic', or 'private'.
    """
    output = target_output(mode)
    target = (host or sys.user) if mode == "home" else host
    names = sys.flake_attr_names(flake_dir, output)
    if not names or target in names:
        return "switch", host

    ui.warn(f"no {output}.{target} in this flake")
    ui.warn(f"available: {' '.join(names)}")
    if ui.assume_yes or not ui.have_tty():
        raise InstallError(
            "nothing here matches this machine; pass --host with one of the names above, "
            "or run interactively to scaffold from this flake's template"
        )

    choice = ui.select(
        "How would you like to proceed?",
        [
            ("dendritic", "Scaffold my own configuration from the dendritic template"),
            ("private", "Scaffold a private flake that consumes this one"),
            ("pick", "Use one of the hosts listed above"),
            ("quit", "Quit"),
        ],
        default="dendritic",
        preamble=(
            "These machines belong to the flake's author. You can start your own\n"
            "configuration from the template it ships, or switch to one of its hosts."
        ),
    )
    if choice in ("dendritic", "private"):
        return choice, host
    if choice == "pick":
        pick = ui.select(
            "Select host",
            [(name, name) for name in names],
            default=names[0],
        )
        return "switch", pick
    raise UserAbort()


def run_cli(
    argv: list[str] | None = None,
    *,
    sys: System | None = None,
    ui: UI | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    sys = System() if sys is None else sys
    if ui is None:
        ui = UI(assume_yes=args.assume_yes, env=sys.env)
    else:
        ui.assume_yes = args.assume_yes

    if args.bootstrapped:
        sys.bootstrapped = True

    try:
        if args.extra_files_dir:
            prepare_nixos_anywhere_extra_files(
                sys,
                ui,
                args.extra_files_dir,
                host=args.host or None,
                dry_run=args.dry_run,
            )
            return 0

        if args.prepare_darwin:
            prepare_darwin(sys, ui, args.host or None, dry_run=args.dry_run)
            return 0

        if not sys.os_name:
            raise InstallError("unsupported operating system")

        flake_dir = Path(args.flake_dir) if args.flake_dir else Path.cwd()
        if not (flake_dir / "flake.nix").is_file():
            raise InstallError(f"no flake.nix found in {flake_dir}")

        if args.clone_dir and args.source_mode == "local":
            if Path(args.clone_dir).resolve() != flake_dir.resolve():
                ui.warn(f"--dir is ignored when running from a local checkout ({flake_dir})")

        mode = resolve_mode(sys, home_only=args.home_only)
        if not args.home_only and sys.os_name == "linux" and mode == "home":
            ui.info("not a NixOS system, falling back to standalone home-manager")

        host = args.host
        if not host and mode != "home":
            host = sys.detect_hostname()
            if not host:
                raise InstallError("could not determine hostname; pass --host")

        print_plan(
            sys,
            ui,
            flake_dir=flake_dir,
            source_mode=args.source_mode,
            mode=mode,
            host=host,
            repo_url=args.repo_url,
            repo_ref=args.repo_ref,
        )
        if args.dry_run:
            ui.info("dry run, nothing to do")
            return 0

        if not sys.nix_can_eval():
            raise InstallError(
                "this nix cannot evaluate: nix-command and flakes look disabled "
                "(enable them in nix.conf or install Determinate Nix)"
            )

        action = choose_main_action(ui, flake_dir=flake_dir, mode=mode, host=host, user=sys.user)
        if action == "quit":
            raise UserAbort()
        if action in ("dendritic", "private"):
            scaffold_template(sys, ui, flake_dir, action)
            return 0
        if action == "pick":
            host = pick_flake_target(sys, ui, flake_dir, mode)
        else:
            resolved_action, host = resolve_flake_target(sys, ui, flake_dir, mode, host)
            if resolved_action in ("dendritic", "private"):
                scaffold_template(sys, ui, flake_dir, resolved_action)
                return 0

        reminders: list[str] = []
        if mode in ("nixos", "darwin"):
            sys.sudo_preflight(ui)

        if mode == "darwin":
            reminders = ensure_darwin_prereqs(sys, ui, flake_dir, host)
            switch_darwin(sys, ui, flake_dir, host)
        elif mode == "nixos":
            switch_nixos(sys, ui, flake_dir, host)
        else:
            switch_home_manager(sys, ui, flake_dir, host or sys.user)

        if (flake_dir / ".envrc").is_file():
            direnv = sys.resolve_cmd("direnv")
            if direnv:
                res = sys.run([direnv, "allow", str(flake_dir)], capture=True)
                if res.returncode == 0:
                    ui.info(f"allowed direnv in {flake_dir}")

        ui.println()
        ui.info("done")
        if sys.bootstrapped:
            ui.info("open a new shell to pick up the new PATH")
        if reminders:
            ui.println()
            ui.println(f"{ui.colors.bold}Post-switch follow-up:{ui.colors.reset}")
            for idx, item in enumerate(reminders, start=1):
                ui.println(f"  {idx}. {item}")
            ui.println()
        return 0
    except UserAbort:
        ui.info("aborted")
        return 0
    except InstallError as exc:
        ui.error(str(exc))
        return 1
    except KeyboardInterrupt:
        ui.err.write("\n")
        ui.info("aborted")
        return 130


def main() -> None:
    py_sys.exit(run_cli())


if __name__ == "__main__":
    main()
