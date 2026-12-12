---
title: "0008: Deploys log in as root with the admin key"
description: Allow deploy-rs root SSH login restricted to physical admin Mac keys while keeping sudo passwords and removing trustedNixUser on servers.
---

## Status

Accepted 2026-11-16. Amended 2026-11-28, 2026-12-12.

## Context

deploy-rs logged in as `pperanich` and asked for the sudo password on every deploy, with root SSH off. deploy-rs itself warns that a sudo password is weaker than SSH keys, and on these hosts the password was not a real barrier: `pperanich` is a trusted Nix user, which is root-equivalent ([0007](/decisions/0007-accepted-root-equivalents/)).

Two other ways to drop the prompt were turned down. Passwordless sudo for `pperanich` gives root to anything running as that account, including day-to-day work on `pp-wsl1` and sessions opened through the Rex login server. A sudo rule limited to deploy-rs's activation command limits nothing, because the command lives at a store path any user can create.

## Decision

- deploy-rs uses `sshUser = "root"`. No sudo is involved.
- sshd on every NixOS host sets `PermitRootLogin = "prohibit-password"`. Root's `authorized_keys` is `lib.my.deploySshKeys`, which holds the key of `pp-ml1` and nothing else. A key added to `sshKeys` for login does not get root.
- `pperanich` keeps its sudo password. `pp-wsl1` had none, because NixOS-WSL turns `wheelNeedsPassword` off; it is turned back on there.

## Consequences

- Whoever can use `pp-ml1`'s SSH private key is root on every host without a prompt. That includes any program running as `pperanich` on `pp-ml1`.
- sshd now answers root logins by key. Where it can be reached is unchanged: the router accepts port 22 from the main LAN and the tailnet, not from the WAN.
- A host still on the old configuration needs one last deploy the old way: `deploy --ssh-user pperanich --interactive-sudo true --hostname <host>.pp-ts .#<host>`.
- Deploys no longer need `pperanich` to be a trusted Nix user on the hosts, so `pp-nas1` and `pp-router1` set `my.pperanich.trustedNixUser = false`. A `pperanich` shell there, including one opened through the Rex login server, is then held back by the sudo password. `pp-wsl1` stays trusted: it is a development machine, where an untrusted user loses flake `nixConfig` and `--option`.

## Amendment (2026-11-28)

`lib.my.deploySshKeys` is widened from `pp-ml1` alone to physical admin Macs (`pp-ml1` and `pp-ms1`), each with its own locally generated SSH key. The trust boundary is unchanged: only physical personal macOS workstations are admitted as root deploy keys, never WSL, servers, or VMs. `pp-ms1` does not store the fleet admin age key on disk; fleet SOPS edits from `pp-ms1` require a YubiKey.

## Amendment (2026-12-12)

Stationary Darwin hosts can opt into the same key-only root `deploy-rs` path via `my.remoteDeploy.enable` (`modules/system/base.nix`), enabled on `pp-ms1`. When on, Darwin `sshd` sets `PermitRootLogin prohibit-password`, admits `root` alongside `system.primaryUser` in `AllowUsers`, authorizes `lib.my.deploySshKeys` via `users.users.root.openssh.authorizedKeys.keys`, and exports Nix directories on `PATH` with `SetEnv` so non-interactive `/bin/sh` root sessions find `nix-daemon` and `nix-env`. Laptop Darwin hosts (`pp-ml1`) keep Remote Login disabled and switch locally with `nh darwin switch`.
