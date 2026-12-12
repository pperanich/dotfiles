---
title: Troubleshooting
description: Common fleet traps, deploy-rs and Caddy recovery, SOPS decryption errors, router/VLAN/DNS/tailnet diagnostics, and Darwin Atuin daemon fixes.
---

## Nix, Flake, and Deployment Traps

| Symptom                                                                            | Cause and Fix                                                                                                                                                                                               |
| ---------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Could not resolve hostname <host>.home.arpa` from `deploy` or `--store ssh-ng://` | Nix-launched `ssh` on macOS cannot resolve `.home.arpa`. Use `<host>.pp-ts`.                                                                                                                                |
| `no matches found` for `.#host`                                                    | zsh `extendedglob` treats `#` as a glob. Quote `'.#host'`.                                                                                                                                                  |
| `nix fmt` changes nothing, `treefmt` check fails                                   | `treefmt` cache ignores formatter bumps: run `nix fmt -- --no-cache`.                                                                                                                                       |
| Bare `nix flake update` rebuilds fonts or MongoDB                                  | Updates pinned inputs too. Use `bin/update-inputs.sh` and `bin/build-report.sh`.                                                                                                                            |
| `mismatch in field 'narHash'` for a tarball input                                  | Drop the lock entry and `nix flake lock`, or update `narHash` to the reported hash if cached upstream.                                                                                                      |
| New substituter ignored on Darwin                                                  | Substituters apply after the switch that adds them: `nh darwin switch . -H pp-ml1 -- --option extra-substituters <url>`.                                                                                    |
| `deploy-rs` rolls back or leaves host half-switched                                | Compare `readlink /run/current-system` with `/nix/var/nix/profiles/system`; if they differ, fix the failing unit and redeploy.                                                                              |
| `deploy-rs` rollback fails on Darwin (`deploy-rs-activate` missing)                | Previous generation came from `nh darwin switch` instead of `deploy-rs`. Stick to `deploy .#pp-ms1`, or activate the older generation with `sudo /nix/var/nix/profiles/system-<N>-link/activate`.           |
| `ssh root@pp-ms1.pp-ts` rejected after enabling `my.remoteDeploy.enable`           | macOS PAM (`pam_opendirectory`) may reject `root` while disabled in OpenDirectory; enable once interactively on `pp-ms1` with `sudo dsenableroot` (`PermitRootLogin prohibit-password` keeps SSH key-only). |
| Failed Caddy start also breaks `deploy-rs` rollback                                | systemd start-limit hit: run `systemctl reset-failed` on the host, then run the previous generation's `switch-to-configuration switch`.                                                                     |
| `determinate-nixd status` reports `invalid-token`                                  | Public flakes still work; run `determinate-nixd login` to restore FlakeHub cache auth.                                                                                                                      |
| Home Manager links wrong dotfile version                                           | Stow links point into `~/dotfiles`, not a worktree. Keep `~/dotfiles` on `main`.                                                                                                                            |

## Secrets and SOPS

| Symptom                                             | Cause and Fix                                                                                                                                                                                                       |
| --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `sops` finds no creation rule or fails on YubiKey   | Outside `nix develop`, pass `--config sops/.sops.yaml` and ensure `age-plugin-yubikey` is on `PATH`. On `pp-ms1`, set `SOPS_AGE_KEY_FILE=~/.config/sops/age/yubikey-identity.txt`.                                  |
| Build fails: `the key '<name>' cannot be found`     | `sops.validateSopsFiles = true` detected a missing key in `sops/machines/<host>.yaml`. Add it with `sops --config sops/.sops.yaml`.                                                                                 |
| `no identity matched any of the recipients` on host | Compare `ssh pperanich@<host>.pp-ts cat /etc/ssh/ssh_host_ed25519_key.pub \| ssh-to-age` against `sops/.sops.yaml`, fix `.sops.yaml`, and run `sops --config sops/.sops.yaml updatekeys sops/machines/<host>.yaml`. |
| Rotated secret ignored after deploy                 | Add `restartUnits` on the secret/template (e.g., `headplane.nix`, `radicale.nix`).                                                                                                                                  |
| Changed admin password ignored                      | Grafana, Nextcloud, and Paperless seed passwords at first boot only; reset in place ([Operating the Fleet](/guides/operating-the-fleet/#resetting-admin-passwords-in-place)).                                       |
| `vaultwarden-admin-hash.service` fails              | `vaultwarden-admin-token` must hold the raw token, not a pre-hashed PHC string.                                                                                                                                     |
| Host key verification failed                        | Compare `ssh-keyscan -t ed25519 <host>.pp-ts` with `lib/ssh-host-keys.nix`.                                                                                                                                         |

## Services, Tunnels, and Databases

- **Cloudflare Tunnel `530` after tunnel replacement**: CNAMEs still point at the old tunnel UUID. Run `sudo systemctl start cf-tunnel-dns-sync` on `pp-router1`.
- **`gitea` or `grafana` CLI not on `PATH` (`pp-router1`)**: Inspect `systemctl show <unit> -p ExecStart` to locate the store binary (for Grafana, inside the referenced wrapper script).
- **Postgres `database "<db>" has a collation version mismatch`**: Stop dependent services, then run `REINDEX DATABASE <db>;` and `ALTER DATABASE <db> REFRESH COLLATION VERSION;` per affected database (skip `template0`).
- **NAS deploy during `04:30` backup window**: Avoid deploying changes to the ZFS snapshot/backup unit definition during `04:00`–`05:00` so the snapshot unit does not restart mid-run.

## Router, VLAN, DNS, and Tailnet

On `pp-router1`, `br-lan` is a pure L2 trunk (`VLANFiltering = true`), L3 interfaces live on `br-main` / `br-iot` / `br-guest` linked via veth pairs `v-main` / `v-iot` / `v-guest` (there is no `br-lan.20` subinterface), **Blocky** owns `:53`, and **Unbound** runs on `127.0.0.1:5335`.

```bash
# Service health and logs
systemctl status blocky unbound kea-dhcp4-server
journalctl -u kea-dhcp4-server -u unbound -u blocky -n 50

# Interfaces, VLAN trunk ports, and veth pairs (iproute2, not brctl)
ip -d link show v-iot
ip -d link show br-iot
bridge link show
bridge vlan show

# NAT, firewall, DHCP leases, and DNS pipeline
nft list ruleset
nft list chain ip natV4 postrouting
cat /var/lib/kea/dhcp4-leases.csv
sudo unbound-control status
dig @127.0.0.1 example.com         # Blocky (:53)
dig @127.0.0.1 -p 5335 example.com # Unbound (:5335)
```

| Symptom                                   | Cause and Fix                                                                                                                                     |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| AirPrint / mDNS broken on Wi-Fi           | UniFi Main SSID (`PS-Net`) tagged as VLAN 10 instead of untagged `"Default"` (see [Router Module](/services/router/#live-vlan-layout-and-traps)). |
| VLAN has no internet                      | Check `nft list chain ip natV4 postrouting` and `systemctl status systemd-networkd`.                                                              |
| VLAN isolation wrong                      | Verify `isolation`, `allowAccessFrom`, and `allowAccessTo` in `my.router.networks.segments`.                                                      |
| `ping` to `pp-router1` fails over tailnet | Router firewall drops ICMP on `tailscale0` by design; use `tailscale ping pp-router1`.                                                            |
| Newly enrolled `*.pp-ts` missing on Mac   | Flush macOS negative DNS cache: `sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder`.                                                  |
| Headscale pre-auth key error              | Pass numeric user ID: `sudo headscale preauthkeys create --user 1 --expiration 1h --tags tag:<tag>`.                                              |

## Darwin Atuin Daemon

On Darwin, `programs.atuin.daemon.enable` (`modules/system/base.nix`) runs as launchd job `org.nix-community.home.atuin-daemon`. If it crashes, a stale `~/.local/share/atuin/daemon.sock` causes every restart to fail silently with `Address already in use (os error 48)`.

### Symptoms

- New shell commands stop appearing in `atuin history list`.
- `launchctl list | grep atuin` shows no PID and exit status `1`.
- `~/.local/share/atuin/atuin-daemon.pid` has a recent mtime for a dead PID.

### Fix

```bash
# Confirm stale socket (lsof should return nothing)
lsof ~/.local/share/atuin/daemon.sock

# Remove stale socket/pid and restart launchd agent
rm -f ~/.local/share/atuin/daemon.sock ~/.local/share/atuin/atuin-daemon.pid
launchctl kickstart -k "gui/$(id -u)/org.nix-community.home.atuin-daemon"
pgrep -fl "atuin daemon"

# Verify writes succeed
id=$(atuin history start -- "echo test") && atuin history end --exit 0 "$id"
atuin history list --reverse --cmd-only | tail -1
```
