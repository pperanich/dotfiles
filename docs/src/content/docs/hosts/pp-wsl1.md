---
title: pp-wsl1
description: NixOS-WSL CI runner, sccache WebDAV cache, isolated AI worker accounts, and Windows keep-alive configuration on pp-wd1.
---

`pp-wsl1` runs NixOS-WSL on the Windows desktop `pp-wd1` (`12C`/`24T`, `31 GiB` RAM), serving as the fleet's **Gitea Actions runner**, shared **`sccache` cache**, and **isolated Linux Rex worker host** for Hermes on `pp-ms1`.

## WSL and Networking Configuration

Defined in `machines/pp-wsl1/configuration.nix` and Stow-managed `home/.wslconfig`:

| Setting                            | Value / Behavior                                                                                                        | Why                                                                                                                                         |
| ---------------------------------- | ----------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `networking.useNetworkd`           | `false` (overrides `nixosBaseline`)                                                                                     | WSL manages interface & DNS lifecycle                                                                                                       |
| `wslConf.network`                  | `generateResolvConf = true`, `generateHosts = false`                                                                    | Uses WSL DNS tunneling without clobbering `/etc/hosts`                                                                                      |
| `wslConf.automount.options`        | `metadata,uid=1000,gid=100,umask=077`                                                                                   | Blocks worker accounts from reading Windows drive mounts                                                                                    |
| `home/.wslconfig`                  | `networkingMode=mirrored`, `dnsTunneling=true`, `guiApplications=false`, `vmIdleTimeout=-1`, `hostAddressLoopback=true` | Shares `pp-wd1`'s LAN IP (`pp-wsl1.home.arpa. CNAME pp-wd1.home.arpa.`), disables WSLg X11/clipboard sharing, and prevents idle VM shutdown |
| `virtualisation.docker`            | Native `dockerd` (`wsl.docker-desktop.enable = false`)                                                                  | Direct container + KVM execution without Docker Desktop                                                                                     |
| `security.sudo.wheelNeedsPassword` | `true`                                                                                                                  | Restores password prompts over `nixos-wsl`'s passwordless default                                                                           |
| Hardware                           | `usbip.enable = true`, `hardware.graphics` (32-bit + VA-API/VDPAU)                                                      | USB passthrough and GPU acceleration                                                                                                        |

## Gitea Actions Runner

Configured via `modules/services/gitea-runner.nix`:

- **Registration**: Connects to `https://gitea.prestonperanich.com` using SOPS secret `gitea-runner-token`.
- **Labels**: `ubuntu-latest` and `ubuntu-24.04` (Docker) plus `native:host` (`bash`, `coreutils`, `curl`, `gawk`, `git-pages-cli`, `gitMinimal`, `gnused`, `nix`, `nodejs`, `wget`).
- **Concurrency & env**: `capacity = 8`, `CARGO_BUILD_JOBS = "3"`, `CARGO_INCREMENTAL = "0"`, `RUST_MIN_STACK = "16777216"`, `SCCACHE_WEBDAV_ENDPOINT = "http://172.17.0.1:4227/"`.
- **KVM, `/dev/shm`, & seed corpus**: `containerPrivileged = true` (required for device passthrough) with `--device /dev/kvm --shm-size=2g` (2 GiB `/dev/shm` for Playwright/Chromium) and `--volume /var/cache/feedme-seed-corpus:/cache/feedme-seed-corpus` (`0777` tmpfiles directory on the host for the ~740 MB Google Drive seed corpus).

See [Gitea, CI, and Git Pages](/services/gitea-ci-and-pages/) for workflow recipes and runner usage.

## `sccache-webdav` Cache

- **`sccache-webdav.service`**: Runs `pkgs.dufs` as user `sccache` on `172.17.0.1:4227` (`--allow-all /var/cache/feedme-sccache`), ordered after `docker.service` so `docker0` (`172.17.0.1`) exists. CI jobs opt in with `RUSTC_WRAPPER=sccache`.
- **`sccache-webdav-prune` timer**: Runs `daily` (`Persistent = true`). Whenever `/var/cache/feedme-sccache` exceeds `30 GiB`, it deletes oldest-atime files down to `25 GiB` and removes empty directories.

```bash
# Inspect cache size and recent prune runs
du -sh /var/cache/feedme-sccache
systemctl status sccache-webdav.service sccache-webdav-prune.timer
```

## Isolated Rex Worker Accounts

`pp-wsl1` runs a Rex login server (`my.rex.loginServer`) on tailnet port `7297` (`100.64.0.4:7297`):

| Linux Account | Allowed Tailnet Principals                  | Isolation & Packages                                                                                                           |
| ------------- | ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `pperanich`   | `tag:admin`, `tag:mobile`                   | Interactive admin shell                                                                                                        |
| `hermes`      | `tag:agent-host`, `tag:admin`, `tag:mobile` | `homeMode = "0700"`, `linger = true`, `zsh` + `home-profiles/hermes` (`base`, `nvim`, `tools`, `rex`, `aiCliTools`), `~/repos` |

`modules/services/hermes-worker.nix` (`my.hermesWorker.wslConfinement = true`) applies POSIX ACL `u:hermes:---` on `/run/WSL` and `/mnt` via `systemd.tmpfiles.rules` so AI agents cannot execute Windows `.exe` interop binaries or read Windows drives, and provisions `/home/hermes/repos` and `/home/hermes/.gitconfig`. See [AI Agents](/services/ai-agents/) and [Hermes Host Setup](/guides/hermes-host-setup/).

## Offsite Backups and Windows Keep-Alive

- **Restic to Google Drive (`04:00`)**: Backs up `/home/pperanich` with `metricsDir = null` and Healthchecks.io ping, excluding toolchains and caches (`.cache`, `micromamba`, `.npm`, `.npm-global`, `.rustup`, `.cargo`, `go`, `.*-server`, `target/{debug,release,front}`, `node_modules`, `.venv`, `.direnv`).
- **Windows Keep-Alive (`bin/wsl-keepalive.ps1`)**: Run once elevated on `pp-wd1` to keep `pp-wsl1` reachable without an interactive Windows login. It sets AC standby/hibernate timeouts to `0` (`powercfg`), pins `vmIdleTimeout=-1` and `instanceIdleTimeout=-1` in `%UserProfile%\.wslconfig`, registers an `S4U` startup scheduled task running `exec sleep infinity`, and turns off Tailscale DNS (see [`acceptDns` Split](/architecture/tailnet-and-remote-access/#acceptdns-split-modulessystemtailscalenix)).

Deploy from an admin workstation over the tailnet:

```bash
deploy .#pp-wsl1
```
