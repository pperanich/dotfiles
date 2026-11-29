---
title: AI Agents (Hermes)
description: Isolated Hermes Agent coordinator on pp-ms1 with local M5 Max coding, macOS pf egress confinement, split-horizon Caddy TLS, and a Linux Rex worker on pp-wsl1.
---

Hermes (`modules/services/hermes-coordinator.nix`) runs on `pp-ms1` (Mac Studio M5 Max) as an isolated, hidden macOS service user (`hermes:hermes`) behind a local Darwin Caddy DNS-01 reverse proxy (`https://hermes.prestonperanich.com`). It executes macOS / Apple Silicon coding tasks locally in `~/repos` and dispatches Linux, NixOS, Docker, or KVM tasks over Rex to `hermes-worker` on `pp-wsl1`. OpenClaw has been retired.

## Architecture

```mermaid
flowchart LR
  Client["Phone / Browser\n(LAN or Tailnet)"]
  RCaddy["pp-router1 Caddy :443\n(Tailnet TLS re-proxy)"]
  MCaddy["pp-ms1 Caddy :443\n(DNS-01, strips -X-Forwarded-Prefix)"]

  subgraph MS1["pp-ms1 (10.0.0.50, tag:agent-host) — Isolated Coordinator"]
    Hermes["ai.hermes.gateway (uid 450)\n127.0.0.1:9480\n/var/lib/hermes/{.hermes,workspace,repos}"]
    PF["macOS pf anchor (uid 450 / hermes)\nAllow: DNS, 100.64.0.4:7297, WAN\nBlock: LAN & other Tailnet"]
  end

  ACL["Headscale ACL\ntag:agent-host -> 100.64.0.4:7297"]

  subgraph WSL["pp-wsl1 (100.64.0.4:7297, tag:dev) — Rex Login Server"]
    HWorker["hermes-worker\n(/run/WSL & /mnt denied,\n~/repos HTTPS only)"]
  end

  Client -->|"LAN A -> 10.0.0.50"| MCaddy
  Client -->|"Tailnet AAAA -> router"| RCaddy -->|"TLS re-proxy"| MCaddy
  MCaddy -->|"127.0.0.1:9480"| Hermes
  Hermes -->|"Local M5 Max coding\n(codex in ~/repos)"| Hermes
  Hermes -->|"rex -S http://hermes-worker@100.64.0.4:7297"| PF --> ACL --> HWorker
```

- **Coordinator on `pp-ms1`**:
  - **Hermes** (`hermes-agent` `v0.23.3`, [decision 0009](/decisions/0009-hermes-agent-keeps-its-own-nixpkgs/)) runs as a system `launchd.daemon` (`Label = "ai.hermes.gateway"`) under dedicated hidden user `hermes:hermes` (UID/GID `450`, excluded from `staff`, `admin`, and `trusted-users`), listening on **`127.0.0.1:9480`**. Its runtime version is derived automatically from `flake.lock` so `/api/status` and clients such as Hermux see the exact release tag rather than upstream's `0.0.0` placeholder.
  - **Local Rex server (`org.nixos.hermes-rex`)**: Runs persistently as `hermes:hermes` on its default local Unix socket (so local M5 Max coding sessions survive gateway restarts) plus `tailnet://:7298` (`--tailnet-allow-identified`) for live observation and takeover from `pp-ml1` or `pp-iphone1` (`rex -S pp-ms1-hermes`), or locally via `sudo hermes-ctl rex ...`.
  - **Filesystem isolation**: Your macOS home directory (`~`) is `0750 pperanich:staff`, blocking `hermes` from traversing your root deploy SSH key (`~/.ssh/id_ed25519`), age key (`~/.config/sops/age/`), Keychain, and personal files. State, workspace, logs, and clones live in `0700 /var/lib/hermes/{.hermes,workspace,logs,repos}`.
  - **Network isolation (two layers)**:
    1. **macOS `pf` anchor (`org.homelab.hermes-egress`)**: Matches outbound packets from UID `450` (`hermes`) and blocks all private LAN and Tailscale ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `100.64.0.0/10`, `fc00::/7`, `fe80::/10`, `fd7a:115c:a1e0::/48`) except DNS (`10.0.0.1`, `fd12:3456:789a:bcde::1`, `100.100.100.100` port `53`), `pp-wsl1` Rex (`100.64.0.4:7297`), and public internet egress.
    2. **Headscale `tag:agent-host`**: `pp-ms1` is tagged `tag:agent-host` instead of `tag:admin`, so even without `pf`, `pp-router1`, `pp-nas1`, and `pp-wsl1` never admit `pp-ms1` to keyless `pperanich` Rex sessions. `pp-wsl1` admits `tailscale:tag:agent-host` strictly to `hermes-worker`.
  - **Local Caddy DNS-01 (`pp-ms1`)**: `launchd.daemons.caddy` (`modules/services/caddy-dns01.nix`) terminates TLS on `10.0.0.50:443`, strips `-X-Forwarded-Prefix`, trusts `127.0.0.1`, `::1`, and `10.0.0.1` (`pp-router1` tailnet re-proxy), and forwards to `127.0.0.1:9480`.
- **Coding workspaces (`~/repos`) and remote Linux worker (`pp-wsl1`)**:
  - Both `/var/lib/hermes/.gitconfig` on `pp-ms1` and `/home/hermes-worker/.gitconfig` on `pp-wsl1` set your commit identity (`Preston Peranich <pperanich@gmail.com>`).
  - Neither host holds push credentials yet (clone over HTTPS into `~/repos` and report diffs; a privilege-separated `git-token-broker` is tracked in [Backlog](/reference/backlog/)).
  - `hermes-worker` on `pp-wsl1` keeps `homeMode = "0700"`, no extra Unix groups, `systemd.tmpfiles.rules` ACL-denying `/run/WSL` and `/mnt`, `umask=077` on Windows mounts, and `guiApplications=false` in `home/.wslconfig`.

## First Sign-In and Provider Auth

1. **Fetch web recovery password (admin Mac)**:

   ```sh
   sops --config sops/.sops.yaml decrypt --extract '["hermes"]["web-password-recovery"]' \
     sops/machines/pp-ms1.yaml | pbcopy
   ```

   Open `https://hermes.prestonperanich.com` and sign in as `operator`.

2. **Authorize Hermes and local Codex on `pp-ms1`**:

   ```sh
   sudo hermes-ctl hermes auth add openai-codex --type oauth
   sudo hermes-ctl codex login --device-auth
   sudo hermes-ctl codex login status
   ```

3. **Authorize the Linux worker on `pp-wsl1`**:
   ```sh
   sudo -Hu hermes-worker /etc/profiles/per-user/hermes-worker/bin/codex login --device-auth
   sudo -Hu hermes-worker /etc/profiles/per-user/hermes-worker/bin/codex login status
   ```

:::caution[Shared ChatGPT Subscription]
Hermes, local `codex` on `pp-ms1`, and `hermes-worker` on `pp-wsl1` share one ChatGPT subscription, and some providers revoke the previous refresh token on each login. If one session logs another out, switch one of them to an API key.
:::

## Verification

Run on `pp-ms1` to verify launchd health, filesystem confinement, `pf` egress rules, and `pp-wsl1` Rex admission:

```sh
# Daemons and PF anchor
sudo launchctl print system/ai.hermes.gateway
sudo launchctl print system/org.nixos.hermes-rex
sudo launchctl print system/org.nixos.caddy
sudo pfctl -a org.homelab.hermes-egress -sr

# Filesystem isolation (must be Permission denied)
sudo -Hu hermes ls "$HOME"
sudo -Hu hermes ls "$HOME/.ssh"

# PF egress isolation (LAN/other tailnet refused; WAN + pp-wsl1 Rex allowed)
sudo -Hu hermes curl -sk --max-time 3 https://10.0.0.1/          # Refused
sudo -Hu hermes curl -sk --max-time 3 https://10.0.0.105/        # Refused
sudo -Hu hermes curl -s --max-time 3 http://100.64.0.1:7297/     # Refused
sudo -Hu hermes curl -sI --max-time 5 https://github.com/        # 200 OK

# Remote Linux worker admission (hermes-worker allowed, pperanich denied)
sudo hermes-ctl rex --autostart=false -S http://hermes-worker@100.64.0.4:7297 whoami --json
sudo hermes-ctl rex --autostart=false -S http://pperanich@100.64.0.4:7297 whoami --json
```

Run on `pp-wsl1` as `pperanich` after each deploy or `wsl --shutdown` to verify `/mnt` and `/run/WSL` ACL confinement:

```sh
sudo -u hermes-worker ls /mnt/c          # Permission denied
d=$(mktemp -d) && chmod 755 "$d" && cp /mnt/c/Windows/System32/whoami.exe "$d"/ && chmod 755 "$d/whoami.exe"
sudo -u hermes-worker env WSL_INTEROP="$(ls /run/WSL/*_interop | head -1)" "$d/whoami.exe"   # connect failed 13
"$d/whoami.exe"                          # pp-wd1\prest
rm -r "$d"
```

## Credentials, State, and Recovery

- **Web auth secrets**: `sops-nix` renders `/run/secrets/rendered/hermes-web.env` (`0400 hermes:hermes`) from `hermes/web-password-hash` and `hermes/web-signing-key` in `sops/machines/pp-ms1.yaml` (`hermes/web-password-recovery` stays encrypted in SOPS). Rotate the recovery password and scrypt verifier together, then restart with `sudo launchctl kickstart -k system/ai.hermes.gateway`.
- **Logs & state**: State and `state.db` live under `/var/lib/hermes/.hermes`; launchd logs write to `/var/lib/hermes/logs/gateway.{stdout,stderr}.log`.
- **Backups**: `pp-ms1` does not yet have the automated Linux Restic backup tier (tracked in [Backlog](/reference/backlog/)), and `pp-wsl1`'s Restic job covers `/home/pperanich` only. Keep accepted code in git repositories and reconcile restored worker IDs against live Rex panes before resuming dispatch.

Related docs: [Networking & Exposure](/architecture/networking-and-exposure/), [Tailnet & Remote Access](/architecture/tailnet-and-remote-access/), [Secrets & Key Management](/guides/secrets/), [Backups & Recovery](/guides/backups-and-recovery/), [`my.hermesCoordinator` Options](/reference/generated/options-services/#myhermescoordinator).
