---
title: Operating the Fleet
description: Day-to-day flake updates, remote NixOS and Darwin deploys, YubiKey SOPS workflows, pre-upgrade snapshots, restore testing, and admin password resets.
---

Run fleet operations from an admin Mac (`pp-ml1` or `pp-ms1`) inside `nix develop` at the repo root. See [Secrets & Key Management](/guides/secrets/) for key layout and [Troubleshooting](/guides/troubleshooting/) when an activation or unit fails.

## Updating Inputs and Deploying

```bash
nix develop

# Update unpinned flake inputs (skips nix-apple-fonts and nixpkgs-mongodb)
bin/update-inputs.sh
# Or update specific inputs only:
bin/update-inputs.sh nixpkgs home-manager

# Preview what each host will compile rather than download
bin/build-report.sh
bin/build-report.sh --local   # skip ssh-ng store queries

# Dry-run or deploy remote hosts (remote build + automatic rollback)
deploy --dry-activate --hostname pp-router1.pp-ts .#pp-router1
deploy .#pp-ms1                                   # targets pp-ms1.pp-ts (preserves live Rex workers; drains Kanban before gateway reload)
deploy .#pp-wsl1                                  # targets pp-wsl1.pp-ts
deploy --hostname pp-nas1.pp-ts .#pp-nas1
deploy --hostname pp-router1.pp-ts .#pp-router1

# Laptop Darwin workstation switches locally
nh darwin switch . -H pp-ml1
```

Always pass `--hostname <host>.pp-ts` for `pp-nas1` and `pp-router1`: Nix-launched `ssh` on macOS cannot resolve `.home.arpa` even when interactive shells can.

On `pp-ms1`, stick to `deploy .#pp-ms1` once bootstrapped rather than interleaving `nh darwin switch`: `deploy-rs` rollbacks expect the previous generation in `/nix/var/nix/profiles/system` to contain its `deploy-rs-activate` wrapper. Homebrew `onActivation.{autoUpdate,upgrade}` is off on `pp-ms1` so deploys stay fast and non-interactive (new formulae/casks still install; run `brew upgrade` manually when desired).

`ai.hermes.gateway`, `org.nixos.hermes-rex`, and `org.nixos.hermes-colima` use hash-free launchd plists pointing at `/etc/hermes/launch-*`, so `deploy .#pp-ms1` never kills running Kanban turns or live Rex workers during activation. When the gateway or Rex binary changes while tasks or Rex sessions are active, activation records a pending reload marker and triggers `org.nixos.hermes-drain-reload` in the background to pause `kanban.max_spawn`, wait for active work to finish, reload the pending daemon(s), and restore `kanban.max_spawn` automatically (`hermes-ctl upgrade-status` shows live state; `sudo hermes-ctl gateway-reload --force` or `sudo hermes-ctl rex-reload --force` override if ever needed).

:::note[Admin Mac Capabilities (`pp-ml1` vs `pp-ms1`)]

- **SOPS**: `pp-ml1` keeps the fleet admin key at `~/.config/sops/age/keys.txt`. `pp-ms1` holds only a per-workstation user age key there, so prefix fleet `sops` commands on `pp-ms1` with `SOPS_AGE_KEY_FILE=~/.config/sops/age/yubikey-identity.txt` while a YubiKey is plugged in.
- **Root `deploy-rs`**: `deploy-rs` logs in as `root` using `lib.my.deploySshKeys` ([decision 0008](/decisions/0008-deploys-log-in-as-root/)). While `decision 0008` covers physical admin Macs (`pp-ml1` and `pp-ms1`), verify `lib/default.nix` (`deploySshKeys`) actually lists a workstation's SSH key before deploying from it (`HEAD` lists `pp-ml1`'s `adminKey`).
  :::

Before committing, verify flake evaluation and formatting (and `bin/check-private-input.sh feed-me pp-nas1 pp-router1 pp-ms1 pp-wsl1` on committed `HEAD` after changing flake inputs or public evaluations):

```bash
nix fmt
nix flake check --no-build
```

## Working Methods

- **Sudo runs in a terminal pane the owner can see.** Open a split running `ssh -t pperanich@<host>.pp-ts` and let the owner type the sudo password. Deploys need no password (`deploy-rs` logs in as `root` with a key in `deploySshKeys`). For multi-step host scripts, copy the script to the host first and run `sudo bash /tmp/<script>.sh 2>&1 | tee /tmp/<script>.log` so output survives pane closure. Never enable `set -e` inside an interactive shell.
- **Secrets never pass through chat or logs.** Copy new tokens to the clipboard and store them via `pbpaste` (for example `sops set --value-stdin`). Write generated values directly into SOPS or Bitwarden without printing them.
- **Bitwarden through `bw serve`.** In an owner-controlled terminal, run `export BW_SESSION="$(bw unlock --raw)"; bw serve --hostname 127.0.0.1 --port 8087`, query its REST API with `curl`, and print only item names and IDs. Homelab entries match on host; token entries never match.
- **Snapshot before a database-migrating upgrade.** A NixOS generation rollback restores binaries, not migrated schemas:
  - **`pp-nas1`**: `sudo systemctl start postgresqlBackup.service`, then `sudo zfs snapshot -r rpool/var@<name> rpool/tank@<name>`.
  - **`pp-router1`**: stop `gitea` and `grafana`, copy their SQLite databases (or trigger `sudo systemctl start borgbackup-job-remote`), then start them again.
- **Test restores, not just backups.** Restore immutable files (such as Immich originals) and compare them with `cmp` against live files, verify Postgres dumps with `zstd -t`, and pass `--recursive` to `restic ls` below top-level directories.

## Resetting Admin Passwords in Place

Services that seed an admin user on first boot ignore later SOPS password changes:

```bash
# Grafana (pp-router1): read binary and config.ini paths from unit ExecStart
sudo systemctl show grafana -p ExecStart
sudo <grafana-bin> cli --homepath /var/lib/grafana --config <config.ini> \
  admin reset-admin-password --password-from-stdin

# Nextcloud (pp-nas1)
sudo OC_PASS='<new>' nextcloud-occ user:resetpassword --password-from-env admin

# Paperless (pp-nas1): call set_password on the user
sudo paperless-manage shell
```
