---
title: Scripts and Custom Packages
description: Reference for active helper scripts in bin/, deprecated legacy scripts, and custom Nix derivations under pkgs/.
---

Programs larger than ~30 lines live in `bin/` or `pkgs/` instead of inline Nix strings. Scripts in `bin/` are prepended to `PATH` inside `nix develop` (`modules/flake-parts/shell.nix`); custom packages in `pkgs/` are injected via `overlays/default.nix` and re-exported in `modules/flake-parts/packages.nix`.

## Active `bin/` Helpers

| Script                                                       | Scope                      | Purpose                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| ------------------------------------------------------------ | -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bin/install.sh`                                             | macOS, NixOS, Home Manager | Zero-dependency Bash 3.2 bootstrap shim suitable for `curl -fsSL ... \| bash` on both macOS and Linux. On macOS, auto-installs Xcode CLT headlessly via `softwareupdate` (with `xcode-select --install` fallback) when missing; clones/updates the repo, installs Determinate Nix when absent, reattaches `/dev/tty`, and `exec`s `nix run <flake>#dotfiles-installer`. Covered with the Python CLI by `checks.<system>.install-script-test`. |
| `bin/update-inputs.sh`                                       | Flake maintenance          | Runs `nix flake update` for all inputs except pinned `nix-apple-fonts` and `nixpkgs-mongodb` (or only named unpinned inputs). Never run a bare `nix flake update`.                                                                                                                                                                                                                                                                            |
| `bin/build-report.sh`                                        | Pre-deploy check           | Dry-builds fleet hosts and queries NixOS targets (`ssh-ng://root@<host>.pp-ts`, skipped with `--local`) to report which derivations will compile locally instead of fetching from caches.                                                                                                                                                                                                                                                     |
| `bin/check-private-input.sh`                                 | Private input audit        | Tests committed `HEAD` in an isolated worktree using both Determinate and upstream Nix (`--option eval-cache false`), verifying a private input (for example `bin/check-private-input.sh feed-me pp-nas1`) is fetched only by named hosts.                                                                                                                                                                                                    |
| `bin/gen-docs-reference.sh` & `bin/render-docs-reference.py` | Documentation              | Builds `.#docs-reference` and writes deterministic Starlight Markdown to `docs/src/content/docs/reference/generated/{fleet-inventory,options-router,options-services}.md`. Enforced by `checks.<system>.docs-reference-fresh`.                                                                                                                                                                                                                |
| `bin/stow-unfold.sh`                                         | Dotfiles hygiene           | Dry-run by default (`--apply` to execute). Unfolds Stow-folded directories under `$HOME`, moves untracked runtime files from `home/` back to `$HOME`, and re-runs `stow --restow --no-folding`.                                                                                                                                                                                                                                               |
| `bin/imessage-backup.sh`                                     | macOS backup               | Usage: `bin/imessage-backup.sh <name> [backup-path]`. Runs incremental `imessage-exporter -f html -c full -i` against Finder iPhone backups and `rsync`s snapshots to `pp-nas1:/tank/backups/imessage/<profile>/snapshots/<YYYY-MM-DD>`.                                                                                                                                                                                                      |
| `bin/rustdesk-install.sh`                                    | Linux hosts                | Root installer for Debian/RPM (`[--version <ver> --sha256 <sha256>]`, default `1.5.1`) with pinned SHA-256 verification and generated 24-character password.                                                                                                                                                                                                                                                                                  |
| `bin/install-windows-gitea-runner.ps1`                       | Windows (`pp-wd1`)         | Idempotent elevated installer for the `pp-wd1` Gitea Actions runner: optional `winget` toolchains (`-InstallToolchains`), dedicated non-admin `.\gitea-runner` user with `SeServiceLogonRight` and exclusive NTFS ACL on `C:\gitea-runner`, SHA-256-verified `gitea-runner.exe`, clipboard/prompt registration, and auto-start NSSM `GiteaRunner` service with log rotation.                                                                  |
| `bin/install-windows-wm.ps1`                                 | Windows (`pp-wd1`)         | Installs and configures `komorebi`, `whkd`, `komorebi-bar`, Alacritty, and Windows Terminal.                                                                                                                                                                                                                                                                                                                                                  |
| `bin/wsl-keepalive.ps1`                                      | Windows (`pp-wd1`)         | Run once elevated: disables AC sleep/hibernation (`powercfg`), sets `vmIdleTimeout=-1` and `instanceIdleTimeout=-1` in `%UserProfile%\.wslconfig`, registers an `S4U` startup scheduled task (`exec sleep infinity`) so `pp-wsl1` stays reachable on boot without Windows sign-in, and turns off Tailscale DNS for Windows and WSL.                                                                                                           |

### Common Operator Invocations

```bash
# Update unpinned inputs, check what compiles, and refresh docs references
bin/update-inputs.sh
bin/build-report.sh
bin/gen-docs-reference.sh

# Verify private input isolation on committed HEAD
bin/check-private-input.sh feed-me pp-nas1

# Preview Stow directory unfolding before applying
bin/stow-unfold.sh
```

## Legacy and Unreferenced `bin/` Scripts

These three scripts remain in `bin/` for ad-hoc historical use and are not wired into Nix modules, checks, or active workflows (tracked in [Backlog](/reference/backlog/)):

| Script                              | Behavior                                       | Status                |
| ----------------------------------- | ---------------------------------------------- | --------------------- |
| `bin/kproc.sh`                      | Wrapper around `pkill -9 -f <pattern>`         | Legacy / unreferenced |
| `bin/sunshine-ufw.sh`               | Opens UFW ports for Sunshine on Ubuntu/Debian  | Legacy / unreferenced |
| `bin/install-gnome-term-profile.sh` | Loads GNOME Terminal profiles via `dconf load` | Legacy / unreferenced |

## Custom Packages (`pkgs/`)

### Exported in `packages.<system>`

| Package                        | Implementation                          | Platform | Purpose                                                                                                                                                                                                                                                                       |
| ------------------------------ | --------------------------------------- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cf` (`0.4.0`)                 | Go CLI (`pkgs/cf/`)                     | All      | Unified Cloudflare CLI (`dns sync/list`, `tunnel sync/sync-dns/list`, `access sync/list`, `share up/down`). Installed on `pp-ml1` and executed by `pp-router1` systemd timers.                                                                                                |
| `dotfiles-installer` (`0.1.0`) | Python CLI (`pkgs/dotfiles-installer/`) | All      | Interactive bootstrapper (`questionary`, `rich`, `ruamel.yaml`) also exposed as `apps.<system>.install`. Handles macOS/NixOS/Home Manager switches, YubiKey self-enrollment, `--prepare-darwin`, `--prepare-extra-files`, and `#dendritic` / `#private` template scaffolding. |
| `runmat` (`0.2.8`)             | Rust (`unfreeRedistributable`)          | All      | MATLAB/Octave-compatible runtime with Jupyter kernel support.                                                                                                                                                                                                                 |
| `update-display`               | Bash (`writeShellApplication`)          | All      | Updates `DISPLAY` across active tmux panes and Vim/Neovim instances after `ssh -X` reattachment.                                                                                                                                                                              |
| `sqlite-snapshot`              | Bash (`writeShellApplication`)          | All      | Takes consistent SQLite snapshots via `VACUUM INTO` guarded by `flock` (`-w 600`) and `timeout` (15m default). Used by `my.backup.sqliteDatabases` and tested by `checks.<system>.sqlite-snapshot-test`.                                                                      |
| `webos-devmode-renew`          | Bash                                    | All      | Calls LG `ResetDevModeSession.dev` and `CheckDevModeSession.dev`, failing if remaining session time falls below `--min-hours`. Used on `pp-nas1`.                                                                                                                             |
| `webos-tv`                     | Bash (`ares-cli` wrapper)               | All      | Pairs `pp-tv1`, installs verified Moonlight `.ipk` builds, launches apps, and fetches/renews the Dev Mode session token. Used on `pp-ml1`.                                                                                                                                    |
| `personal-site`                | Overlay (`inputs.personal-site`)        | All      | Static personal website served by router Caddy at `prestonperanich.com`.                                                                                                                                                                                                      |
| `udp-broadcast-relay-redux`    | C                                       | Linux    | Broadcast/multicast packet relay used by `my.router.ssdpRelay`.                                                                                                                                                                                                               |
| `sketchybar-helpers`           | C                                       | Darwin   | Compiled `cpu_load`, `network_load`, and `menus` helpers for SketchyBar on macOS workstations.                                                                                                                                                                                |

### Internal and Overlay-Only Under `pkgs/`

| Path                       | Role                                                                                                                                                                              |
| -------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pkgs/dotfiles-sync/`      | `writeShellApplication` used by `homeManager.base` Stow activation to fast-forward `~/dotfiles` cleanly to `inputs.self.rev`.                                                     |
| `pkgs/hermes-repo-sync/`   | `writeShellApplication` that runs `dotfiles-sync` against `origin/main` for each checkout in `my.hermesCoordinator.repoSync`; tested by `checks.<system>.hermes-repo-sync-test`.  |
| `pkgs/kea-unbound-sync/`   | `writeShellApplication` run by `my.router.dns.ddns` on `pp-router1` to publish the host names of active Kea leases in Unbound; tested by `checks.<system>.kea-unbound-sync-test`. |
| `pkgs/rex-project-picker/` | Stow-managed Lua command-palette plugin (`home/.config/rex/rex-project-picker`) verified by `checks.<system>.rex-project-picker-config`.                                          |
