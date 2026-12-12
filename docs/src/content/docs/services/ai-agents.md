---
title: AI Agents (Hermes)
description: Isolated Hermes Agent coordinator on pp-ms1 with local M5 Max coding, macOS pf egress confinement, split-horizon Caddy TLS, and a Linux Rex worker on pp-wsl1.
---

Hermes (`modules/services/hermes-coordinator.nix`) runs on `pp-ms1` (Mac Studio M5 Max) as an isolated Standard macOS GUI user (`hermes:hermes`, UID/GID `502`, non-`staff`, non-`admin`) behind a local Darwin Caddy DNS-01 reverse proxy (`https://hermes.prestonperanich.com`), paired with a privilege-separated `git-token-broker` (`_git-broker`, UID/GID `451`, `https://git-broker.prestonperanich.com`). It runs macOS, Apple Silicon, iOS Simulator, Android HVF Emulator, and isolated Colima Docker tasks locally in `~/repos`, and dispatches Linux/NixOS/KVM tasks over Rex to `hermes` on `pp-wsl1`. See [decision 0010](/decisions/0010-pp-ms1-bare-metal-hermes-gui-user/).

## Architecture

```mermaid
flowchart LR
  Client["Phone / Browser\n(LAN or Tailnet)"]
  RCaddy["pp-router1 Caddy :443\n(Tailnet TLS re-proxy)"]
  MCaddy["pp-ms1 Caddy :443\n(admin off, DNS-01 + basic_auth on git-broker)"]

  subgraph MS1["pp-ms1 (10.0.0.50, tag:agent-host) — Isolated Coordinator"]
    Hermes["ai.hermes.gateway (LaunchDaemon, uid 502)\n127.0.0.1:9480\n~hermes/{.hermes,workspace,repos}"]
    Rex["org.nixos.hermes-rex + colima (gui/502 Aqua)\nSimulator, XCUITest, Android HVF, gvproxy Docker"]
    Broker["_git-broker (uid 451)\nLOCAL_PEERCRED req/adm/web sockets\n+ lease-enforcing Gitea proxy (:9486)"]
    PF["macOS pf anchor (uid 502 / hermes)\nAllow: DNS, 100.64.0.4:7297, WAN\nBlock: LAN & other Tailnet"]
  end

  ACL["Headscale ACL\ntag:agent-host -> 100.64.0.4:7297"]

  subgraph WSL["pp-wsl1 (100.64.0.4:7297, tag:dev) — Rex Login Server"]
    HWorker["hermes\n(/run/WSL & /mnt denied,\n~/repos HTTPS only)"]
  end

  Client -->|"LAN A -> 10.0.0.50"| MCaddy
  Client -->|"Tailnet AAAA -> router"| RCaddy -->|"TLS re-proxy"| MCaddy
  MCaddy -->|"127.0.0.1:9480"| Hermes
  MCaddy -->|"unix web.sock (UID 0 only)"| Broker
  Hermes -->|"Local Unix socket"| Rex
  Rex -->|"git-broker exec"| Broker
  Hermes -->|"rex -S http://hermes@100.64.0.4:7297"| PF --> ACL --> HWorker
```

- **Coordinator & Aqua GUI session on `pp-ms1`**:
  - **Hermes** (`hermes-agent` `v1.0.0`, [decision 0009](/decisions/0009-hermes-agent-keeps-its-own-nixpkgs/)) runs as a system `launchd.daemon` (`Label = "ai.hermes.gateway"`) under `hermes:hermes` (UID/GID `502`, excluded from `staff`, `admin`, and `trusted-users`) listening on **`127.0.0.1:9480`**, with `HERMES_SUPERVISED_CHILD=1`. With `writableConfig = true`, runtime settings (default model, reasoning effort, auxiliary models) are WebUI- and CLI-writable in `~hermes/.hermes/config.yaml` while security and listener settings (`auth.adopt_external_logins: false`, `security.allow_lazy_installs: false`, `browser.auto_local_for_private_urls: false`, `terminal.cwd`, and `webapp.*`) stay Nix-enforced via `/etc/hermes/config.yaml` (Hermes managed scope). Its runtime version is derived automatically from `flake.lock`.
  - **Local Rex server (`org.nixos.hermes-rex`) & Aqua session (`gui/502`)**: Installed into `~hermes/Library/LaunchAgents/org.nixos.hermes-rex.plist` (`LimitLoadToSessionType = "Aqua"`), listening on its local Unix socket plus `tailnet://:7298` (`--tailnet-allow-identified`, `rex -S pp-ms1-hermes`). Running inside `gui/502` gives every Rex pane native access to WindowServer, `CoreSimulatorService` (`xcrun simctl`, `xcodebuild test`, `XCUITest`), and Apple Silicon HVF Android Emulator.
  - **Zero-touch boot with console lock**: `pp-ms1` runs with FileVault off and macOS Automatic Login set to non-admin `hermes`, paired with `~hermes/Library/LaunchAgents/org.nixos.hermes-screen-lock.plist` (`pkgs/macos-lock-screen`), which checks `/dev/console` ownership and calls `SACLockScreenImmediate` immediately after boot login so the monitor stays locked while `gui/502` runs in the background ([decision 0010](/decisions/0010-pp-ms1-bare-metal-hermes-gui-user/)).
  - **Shared read-only toolchains & isolated Colima**: `/Applications/Xcode.app`, `/opt/homebrew`, `/nix/store`, and `/Library/Android/sdk` (`0755 pperanich:wheel`) are shared read-only with `hermes`; only mutable AVD overlays (`~/.android/avd`), clones (`~/repos`), and caches live in `0700 ~hermes`. `org.nixos.hermes-colima` runs a separate `4` CPU / `4 GiB` Colima VM (`--profile hermes`, keeping `home/.config/colima/default/colima.yaml` collision-free) mounting only `~/colima-shared` and `~/repos` with `network.address: false` (`gvproxy` running as UID `502`) so container egress stays inside `pf` confinement.
  - **Shared Home Manager terminal & CLI environment (`home-profiles/hermes`)**: Both `hermes` on `pp-ms1` (`my.hermesCoordinator.homeManager.enable = true`) and `hermes` on `pp-wsl1` (`modules/services/hermes-worker.nix`) import `home-profiles/hermes` (`base` + stowed dotfiles and `zsh`/`zimfw`/Powerlevel10k, `nvim`, `tools`, `rex`, and `aiCliTools` without desktop GUI apps or `apiKeys`). Atuin runs with local SQLite history and its background daemon disabled so Darwin switches work cleanly even before Aqua login.
  - **Filesystem & Apple signing boundary**: Your macOS home directory (`~`, `0750 pperanich:staff`) blocks `hermes` from reading `~/.ssh`, `~/.config/sops/age/`, personal Keychain, Apple ID sessions, or Fastlane Match certs. Hermes holds zero Apple signing keys; `pperanich` runs signed TestFlight and release archives on `pp-ms1`.
  - **Network isolation (two layers)**:
    1. **macOS `pf` anchor (`org.homelab.hermes-egress`)**: Matches outbound packets from UID `502` (`hermes`) and blocks all private LAN and Tailscale ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `100.64.0.0/10`, `fc00::/7`, `fe80::/10`, `fd7a:115c:a1e0::/48`) except DNS (`10.0.0.1`, `fd12:3456:789a:bcde::1`, `100.100.100.100` port `53`), `pp-wsl1` Rex (`100.64.0.4:7297`), and public internet egress.
    2. **Headscale `tag:agent-host`**: `pp-ms1` is tagged `tag:agent-host` instead of `tag:admin`, so `pp-router1`, `pp-nas1`, and `pp-wsl1` never admit `pp-ms1` to keyless `pperanich` Rex sessions. `pp-wsl1` admits `tailscale:tag:agent-host` strictly to `hermes`.
- **Privilege-separated `git-token-broker` (`modules/services/git-token-broker.nix`, `pkgs/git-token-broker`)**:
  - Runs as dedicated hidden macOS user `_git-broker:_git-broker` (UID/GID `451`, `0700 /var/lib/git-token-broker/state`), holding the GitHub App `.pem` and Gitea `hermes-bot` credentials (`0400`, unreadable by `hermes`).
  - Exposes three kernel-verified (`LOCAL_PEERCRED`) Unix sockets under persistent `/var/lib/git-token-broker/sockets/` (surviving macOS `/var/run` wipes): `req/request.sock` (`0750 _git-broker:hermes`, UID `502` only), `adm/admin.sock` (`0750 _git-broker:admin`, `root`/`pperanich` only), and `web/web.sock` (`0750 _git-broker:wheel`, Caddy UID `0` only, fronted by Caddy `basic_auth` with `admin off` at `https://git-broker.prestonperanich.com`).
  - Hermes requests scoped, short-lived grants via `git-broker exec --forge <github|gitea> --repo <owner/repo> --perm contents:write,pull_requests:write --ttl 15m --reason "..." -- <cmd>`. You approve, narrow permissions/TTL, or reject with feedback from the web UI or `git-broker` admin CLI; tokens are redeemed once in memory, never written to disk, and revoked automatically on command exit, `SIGINT`/`SIGTERM`, TTL expiry, or daemon shutdown.
  - For Gitea, `_git-broker` never hands out an account-wide Gitea PAT: it issues a broker-local token bound to `(repo, approvedPermissions, expiresAt)` enforced by its own loopback HTTP proxy (`127.0.0.1:9486`), restricting Smart HTTP (`git-receive-pack` requires `contents:write`) and repo-scoped `/api/v1/repos/<owner>/<repo>/{pulls,issues}` calls strictly to the approved repository while injecting `hermes-bot` credentials only on the `_git-broker -> Gitea` hop.
- **Coding workspaces (`~/repos`) and remote Linux worker (`pp-wsl1`)**:
  - Both `~hermes/.gitconfig` on `pp-ms1` and `/home/hermes/.gitconfig` on `pp-wsl1` set your commit identity (`Preston Peranich <pperanich@gmail.com>`).
  - `hermes` on `pp-wsl1` keeps `homeMode = "0700"`, no extra Unix groups, `systemd.tmpfiles.rules` ACL-denying `/run/WSL` and `/mnt`, `umask=077` on Windows mounts, and `guiApplications=false` in `home/.wslconfig`.
- **Proactive Automation, Webhooks, and Triage (`pp-ms1`, `pp-router1`, `pp-nas1`, `pp-wsl1`)**:
  - **Loopback webhook adapter & scoped Caddy ingress**: `my.hermesCoordinator.webhook.enable = true` enforces `platforms.webhook` on `127.0.0.1:8644` inside `/etc/hermes/config.yaml`. `pp-ms1` Caddy proxies `/webhooks/*` and `/p/*/webhooks/*` exclusively from `10.0.0.1` (`pp-router1`) and `10.0.0.105` (`pp-nas1`), rejecting other callers with `403`.
  - **Signed homelab bridges & host probes (`pkgs/hermes-webhook-relay`, `modules/services/hermes-host-probes.nix`, `modules/services/paperless.nix`)**: `pp-router1` runs `hermes-alertmanager-bridge` (`127.0.0.1:9097`), `hermes-mail-bridge` (Stalwart `webhookIngress` for `hermes@prestonperanich.com` / `hermes+*`), and weekly `hermes-backup-audit`; `pp-nas1` runs `paperless-hermes-digest` (daily new-document OCR digest), `hermes-glitchtip-watch` (10-minute FeedMe GlitchTip new-issue/spike poller), and weekly `hermes-backup-audit`. All sign payloads with `X-Webhook-Signature-V2` + `X-Webhook-Timestamp` using per-host SOPS secrets without weakening `pp-ms1` `pf` confinement. Gitea sets `security.ALLOWED_HOST_LIST` + `EGRESS_MODE` and caps Actions retention (`ARTIFACT_RETENTION_DAYS`, `LOG_RETENTION_DAYS`).
  - **Script-backed routines (`pkgs/hermes-automation-scripts`)**: `my.hermesCoordinator.profileScripts` deploys `gitea-ci-watch.py`, `worker-disk-watch.py` (probes `pp-ms1` + `pp-wsl1` via ephemeral Rex sessions and auto-wipes idle `target/` dirs >7d without deleting git worktrees), `hermes-hygiene-watch.py` (stuck Kanban cards, pending approval queues, lingering Rex sessions), `gitea-weekly-digest.py`, `upstream-releases-check.py` (deterministic Atom feed monitor for `--monitor-script`), `public-tls-watch.py`, `wiki-garden-check.py`, `morning-context.py`, and `gitea-pr-critic.py` (fresh-context read-only `critic` review posting directly to Gitea PRs via `git-broker exec --perm pull_requests:write`) as `0700` files under `~hermes/.hermes/profiles/<profile>/scripts/`.
  - **Scheduled & webhook-triggered Bot Mode routines**: `ops`, `gardener`, `personal`, `critic`, and `feedme` run scheduled and webhook-triggered jobs (`--timezone America/New_York`, `--continuity`) delivering into each profile's Bot Chat. Routine disk hygiene is backed by `nh clean` on `pp-wsl1`/`pp-ms1`, daily Docker `autoPrune` on `pp-wsl1`, and weekly runner `actcache`/DerivedData/simulator pruning on `pp-ms1`.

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
   sudo -Hu hermes /etc/profiles/per-user/hermes/bin/codex login --device-auth
   sudo -Hu hermes /etc/profiles/per-user/hermes/bin/codex login status
   ```

:::caution[Shared ChatGPT Subscription]
Hermes, local `codex` on `pp-ms1`, and `hermes` on `pp-wsl1` share one ChatGPT subscription, and some providers revoke the previous refresh token on each login. If one session logs another out, switch one of them to an API key.
:::

## Verification

Run on `pp-ms1` to verify launchd health, filesystem confinement, `pf` egress rules, and `pp-wsl1` Rex admission:

```sh
# Daemons, Aqua GUI session, and PF anchor
sudo launchctl print system/ai.hermes.gateway
sudo launchctl print system/org.nixos.caddy
sudo launchctl print system/org.nixos.git-token-broker
sudo hermes-ctl gui-status
sudo pfctl -a org.homelab.hermes-egress -sr

# Filesystem isolation (must be Permission denied)
sudo -Hu hermes ls "$HOME"
sudo -Hu hermes ls "$HOME/.ssh"

# PF egress isolation (LAN/other tailnet refused; WAN + pp-wsl1 Rex allowed)
sudo -Hu hermes curl -sk --max-time 3 https://10.0.0.1/          # Refused
sudo -Hu hermes curl -sk --max-time 3 https://10.0.0.105/        # Refused
sudo -Hu hermes curl -s --max-time 3 http://100.64.0.1:7297/     # Refused
sudo -Hu hermes curl -sI --max-time 5 https://github.com/        # 200 OK

# Remote Linux worker admission (hermes allowed, pperanich denied)
sudo hermes-ctl rex --autostart=false -S http://hermes@100.64.0.4:7297 whoami --json
sudo hermes-ctl rex --autostart=false -S http://pperanich@100.64.0.4:7297 whoami --json
```

Run on `pp-wsl1` as `pperanich` after each deploy or `wsl --shutdown` to verify `/mnt` and `/run/WSL` ACL confinement:

```sh
sudo -u hermes ls /mnt/c          # Permission denied
d=$(mktemp -d) && chmod 755 "$d" && cp /mnt/c/Windows/System32/whoami.exe "$d"/ && chmod 755 "$d/whoami.exe"
sudo -u hermes env WSL_INTEROP="$(ls /run/WSL/*_interop | head -1)" "$d/whoami.exe"   # connect failed 13
"$d/whoami.exe"                   # pp-wd1\prest
rm -r "$d"
```

## Credentials, State, and Recovery

- **Web auth secrets**: `sops-nix` renders `/run/secrets/rendered/hermes-web.env` (`0400 hermes:hermes`) from `hermes/web-password-hash` and `hermes/web-signing-key` in `sops/machines/pp-ms1.yaml` (`hermes/web-password-recovery` stays encrypted in SOPS). Rotate the recovery password and scrypt verifier together, then restart with `sudo launchctl kickstart -k system/ai.hermes.gateway`.
- **Logs & state**: State and `state.db` live under `~hermes/.hermes`; launchd logs write to `~hermes/logs/{gateway,rex,colima}.{stdout,stderr}.log`.
- **Backups**: `modules/services/backup/darwin-restic-gdrive.nix` backs up `pp-ms1`'s Hermes state (with online WAL snapshot of `state.db` via `sqlite-snapshot`) and `git-token-broker` audit state to Google Drive once enabled. Keep accepted code in git repositories and reconcile restored worker IDs against live Rex panes before resuming dispatch.

Related docs: [Hermes Host Setup](/guides/hermes-host-setup/), [Networking & Exposure](/architecture/networking-and-exposure/), [Tailnet & Remote Access](/architecture/tailnet-and-remote-access/), [Secrets & Key Management](/guides/secrets/), [Backups & Recovery](/guides/backups-and-recovery/), [`my.hermesCoordinator` Options](/reference/generated/options-services/#myhermescoordinator), [`my.hermesWorker` Options](/reference/generated/options-services/#myhermesworker).
