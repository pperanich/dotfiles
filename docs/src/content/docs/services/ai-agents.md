---
title: AI Agents (Hermes)
description: Isolated Hermes Agent coordinator on pp-ms1 with local M5 Max coding, macOS pf egress confinement, split-horizon Caddy TLS, and a Linux Rex worker on pp-wsl1.
---

Hermes (`modules/services/hermes-coordinator.nix`) runs on `pp-ms1` (Mac Studio M5 Max) as an isolated Standard macOS GUI user (`hermes:hermes`, UID/GID `502`, non-`staff`, non-`admin`) behind a local Darwin Caddy DNS-01 reverse proxy (`https://hermes.prestonperanich.com`). It runs macOS, Apple Silicon, iOS Simulator, Android HVF Emulator, and isolated Colima Docker tasks locally in `~/repos`, dispatches Linux/NixOS/KVM tasks over Rex to `hermes` on `pp-wsl1`, and talks directly to Gitea over `pp-router1`'s dedicated Gitea-only HTTPS port (`:8444`) using a scoped `hermes-bot` token protected by Gitea branch/tag protection and per-UID egress firewalls. See [decision 0010](/decisions/0010-pp-ms1-bare-metal-hermes-gui-user/) and [decision 0011](/decisions/0011-retire-git-token-broker/).

## Architecture

```mermaid
flowchart LR
  Client["Phone / Browser\n(LAN or Tailnet)"]
  RCaddy["pp-router1 Caddy :443\n(Tailnet TLS re-proxy)"]
  RGitea["pp-router1 Caddy :8444\n(Dedicated Gitea-only HTTPS)"]
  MCaddy["pp-ms1 Caddy :443\n(admin off, DNS-01)"]

  subgraph MS1["pp-ms1 (10.0.0.50, tag:agent-host) - Isolated Coordinator"]
    Hermes["ai.hermes.gateway (LaunchDaemon, uid 502)\n127.0.0.1:9480\n~hermes/{.hermes,workspace,repos}"]
    Rex["org.nixos.hermes-rex + colima (gui/502 Aqua)\nSimulator, XCUITest, Android HVF, gvproxy Docker"]
    PF["macOS pf anchor (uid 502 / hermes)\nAllow: DNS, 100.64.0.4:7297, router :8444, WAN\nBlock: LAN & other Tailnet"]
  end

  ACL["Headscale ACL\ntag:agent-host -> 100.64.0.4:7297 & router :8444"]

  subgraph WSL["pp-wsl1 (100.64.0.4:7297, tag:dev) - Rex Login Server"]
    HWorker["hermes (nftables egress confined)\n/run/WSL & /mnt denied,\ndirect git/tea -> router :8444"]
  end

  Client -->|"LAN A -> 10.0.0.50"| MCaddy
  Client -->|"Tailnet AAAA -> router"| RCaddy -->|"TLS re-proxy"| MCaddy
  MCaddy -->|"127.0.0.1:9480"| Hermes
  Hermes -->|"Local Unix socket"| Rex
  Rex -->|"git / tea / API (:8444)"| PF --> RGitea
  Hermes -->|"rex -S http://hermes@100.64.0.4:7297"| PF --> ACL --> HWorker
  HWorker -->|"git / tea (:8444)"| RGitea
```

- **Coordinator & Aqua GUI session on `pp-ms1`**:
  - **Hermes** (`hermes-agent` `v1.0.0`, [decision 0009](/decisions/0009-hermes-agent-keeps-its-own-nixpkgs/)) runs as a system `launchd.daemon` (`Label = "ai.hermes.gateway"`) under `hermes:hermes` (UID/GID `502`, excluded from `staff`, `admin`, and `trusted-users`) listening on **`127.0.0.1:9480`**, with `HERMES_SUPERVISED_CHILD=1`. With `writableConfig = true`, runtime settings (default model, reasoning effort, auxiliary models) are WebUI- and CLI-writable in `~hermes/.hermes/config.yaml` while security and listener settings (`auth.adopt_external_logins: false`, `security.allow_lazy_installs: false`, `browser.auto_local_for_private_urls: false`, `terminal.cwd`, and `webapp.*`) stay Nix-enforced via `/etc/hermes/config.yaml` (Hermes managed scope). Its runtime version is derived automatically from `flake.lock`.
  - **Local Rex server (`org.nixos.hermes-rex`) & Aqua session (`gui/502`)**: Installed into `~hermes/Library/LaunchAgents/org.nixos.hermes-rex.plist` (`LimitLoadToSessionType = "Aqua"`), listening on its local Unix socket plus `tailnet://:7298` (`--tailnet-allow-identified`, `rex -S pp-ms1-hermes`). Running inside `gui/502` gives every Rex pane native access to WindowServer, `CoreSimulatorService` (`xcrun simctl`, `xcodebuild test`, `XCUITest`), and Apple Silicon HVF Android Emulator.
  - **Zero-touch boot with console lock**: `pp-ms1` runs with FileVault off and macOS Automatic Login set to non-admin `hermes`, paired with `~hermes/Library/LaunchAgents/org.nixos.hermes-screen-lock.plist` (`pkgs/macos-lock-screen`), which checks `/dev/console` ownership and calls `SACLockScreenImmediate` immediately after boot login so the monitor stays locked while `gui/502` runs in the background ([decision 0010](/decisions/0010-pp-ms1-bare-metal-hermes-gui-user/)).
  - **Shared read-only toolchains & isolated Colima**: `/Applications/Xcode.app`, `/opt/homebrew`, `/nix/store`, and `/Library/Android/sdk` (`0755 pperanich:wheel`) are shared read-only with `hermes`; only mutable AVD overlays (`~/.android/avd`), clones (`~/repos`), and caches live in `0700 ~hermes`. `org.nixos.hermes-colima` runs a separate `4` CPU / `4 GiB` Colima VM (`--profile hermes`, keeping `home/.config/colima/default/colima.yaml` collision-free) mounting only `~/colima-shared` and `~/repos` with `network.address: false` (`gvproxy` running as UID `502`) so container egress stays inside `pf` confinement.
  - **Shared Home Manager terminal & CLI environment (`home-profiles/hermes`)**: Both `hermes` on `pp-ms1` (`my.hermesCoordinator.homeManager.enable = true`) and `hermes` on `pp-wsl1` (`modules/services/hermes-worker.nix`) import `home-profiles/hermes` (`base` + stowed dotfiles and `zsh`/`zimfw`/Powerlevel10k, `nvim`, `tools`, `rex`, and `aiCliTools` without desktop GUI apps or `apiKeys`). Atuin runs with local SQLite history and its background daemon disabled so Darwin switches work cleanly even before Aqua login.
  - **Filesystem & Apple signing boundary**: Your macOS home directory (`~`, `0750 pperanich:staff`) blocks `hermes` from reading `~/.ssh`, `~/.config/sops/age/`, personal Keychain, Apple ID sessions, or Fastlane Match certs. Hermes holds zero Apple signing keys; `pperanich` runs signed TestFlight and release archives on `pp-ms1`.
  - **Network isolation (two layers)**:
    1. **Per-UID egress firewalls (`pf` on `pp-ms1`, `nftables` on `pp-wsl1`)**: Match outbound packets from the `hermes` UID and block all private LAN and Tailscale ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `100.64.0.0/10`, `fc00::/7`, `fe80::/10`, `fd7a:115c:a1e0::/48`) except DNS (port `53`), `pp-wsl1` Rex (`100.64.0.4:7297` from `pp-ms1`), `pp-router1`'s dedicated Gitea-only HTTPS port (`10.0.0.1:8444`, `100.64.0.1:8444`, `fd7a:115c:a1e0::1:8444`), and public internet egress. Every other `:443` router or NAS vhost stays unreachable.
    2. **Headscale `tag:agent-host` & `tag:dev`**: `pp-ms1` is tagged `tag:agent-host` instead of `tag:admin`, so `pp-router1`, `pp-nas1`, and `pp-wsl1` never admit `pp-ms1` to keyless `pperanich` Rex sessions. `pp-wsl1` (`tag:dev`) can reach only `tag:router:53` and `tag:router:8444` over Tailscale and admits `tailscale:tag:agent-host` strictly to `hermes`.
- **Direct Gitea & owner-scoped GitHub authentication ([decision 0011](/decisions/0011-retire-git-token-broker/))**:
  - **Gitea**: Both `my.hermesCoordinator.gitea` (`pp-ms1`) and `my.hermesWorker.gitea` (`pp-wsl1`) decrypt a scoped non-admin `hermes-bot` PAT (`hermes/gitea-token` in per-host SOPS) to a mode-restricted file exported as `HERMES_GITEA_TOKEN_FILE` alongside `HERMES_GITEA_URL=https://gitea.prestonperanich.com:8444`. `.gitconfig` rewrites `https://gitea.prestonperanich.com/`, `git@gitea.prestonperanich.com:`, and `ssh://git@gitea.prestonperanich.com/` to `:8444` and registers a Nix-store credential helper scoped strictly to `https://gitea.prestonperanich.com:8444`. `sops.templates."hermes-tea-config.yml"` renders `tea`'s default login so `tea pr` / `tea issues` work directly. Gitea enforces boundaries natively: `hermes-bot` is a Write collaborator on the 7 active repos only; Branch Protection blocks non-admin pushes, force-pushes, and merges on `main`/`master`; Protected Tags (`*`) restrict tag creation/deletion to `pperanich`; and `ferro/dev` blocks direct pushes while allowing CI-gated PR merges (`bin/sync-gitea-protection.sh` verifies and applies these rules idempotently).
  - **GitHub**: Both `my.hermesCoordinator.github` (`pp-ms1`) and `my.hermesWorker.github` (`pp-wsl1`) decrypt per-owner fine-grained PATs (`hermes/github-token-pperanich` for `pperanich/dotfiles` and `pperanich/tmux-agents`; `hermes/github-token-zerovdd` for `zerovdd/zerovdd` and `zerovdd/scoop-bucket`) to mode-restricted files (`HERMES_GITHUB_TOKEN_FILE_<OWNER>`). `.gitconfig` rewrites GitHub SSH URLs to HTTPS and enables `credential."https://github.com".useHttpPath = true` with a case-insensitive owner-routing helper that returns credentials only for configured owners. A `lib.hiPrio` `gh` wrapper injects `GH_TOKEN` for the resolved target owner (`-R`/`--repo`, `GH_REPO`, or current repository remote) and leaves `GH_TOKEN` unset for other owners. All 4 repositories enforce GitHub Repository Rulesets protecting `main` and all tags (`*`), with `bypass_actors: []` on every `*` tag ruleset and on `main` for `tmux-agents`, `zerovdd`, and `scoop-bucket` (`pperanich/dotfiles` permits Repository Admin bypass on `Protect main` for direct operator pushes). All other GitHub repositories remain unauthenticated/read-only.
- **Coding workspaces (`~/repos`) and remote Linux worker (`pp-wsl1`)**:
  - Both `~hermes/.gitconfig` on `pp-ms1` and `/home/hermes/.gitconfig` on `pp-wsl1` set your commit identity (`Preston Peranich <pperanich@gmail.com>`).
  - Hermes starts each Kanban worktree from the current commit of the board's checkout, so `org.nixos.hermes-repo-sync` fast-forwards the checkouts in `my.hermesCoordinator.repoSync.checkouts` to `origin/main` every 5 minutes. It leaves a checkout alone when tracked files have local changes, `main` has local commits, or another branch is checked out, and writes the reason to `~hermes/logs/repo-sync.{stdout,stderr}.log`.
  - `hermes` on `pp-wsl1` keeps `homeMode = "0700"`, no extra Unix groups, `systemd.tmpfiles.rules` ACL-denying `/run/WSL` and `/mnt`, `umask=077` on Windows mounts, and `guiApplications=false` in `home/.wslconfig`.
  - `my.hermesWorker.wikiSync` runs `hermes-wiki-sync` via `hermes-wiki-sync-hermes.{service,timer}` every 15 minutes over `pp-wsl1`'s existing `:8444` Gitea auth to maintain a shallow, filtered sparse-checkout at `/home/hermes/wiki` (`HERMES_WIKI_DIR`). It excludes `personal/`, `sources/`, and `overview/homelab-topology.md` with `--no-cone` sparse-checkout rules and fails loudly if any excluded path appears on disk, keeping `pp-ms1 -> pp-wsl1` strictly one-way without reverse tunnels or new daemons.
- **Zero-port interactive workstation context (`pp-ml1`)**:
  - `pkgs/hermes-kanban-mcp` (installed in `pp-ms1`'s `my.hermesCoordinator.extraPackages`) provides a pure-Python stdlib JSON-RPC 2.0 MCP stdio server with strictly read-only SQLite access (`?mode=ro` + `PRAGMA query_only = ON`) and 3 bounded tools (`kanban_list_boards`, `kanban_list_cards`, `kanban_get_card`, with card bodies/comments tagged `untrusted_data: true`).
  - On desktop `pperanich` workstations (`home-profiles/pperanich/default.nix`), `hermes-mcp-sync` idempotently merges two zero-port stdio MCP servers into `~/.gemini/config/mcp_config.json` (`agy`), `~/.claude.json` (`claude`), `~/.codex/config.toml` (`codex`), and `~/.pi/agent/mcp.json` (`pi`, with `exposure: "deferred"`) without clobbering unrelated servers or stow-managed paths:
    1. `hermes-wiki`: local `qmd --index hermes-wiki mcp` (stdio over `~/Documents/repos/personal/hermes-wiki`, isolated from the default `pi-memory` index).
    2. `hermes-kanban`: `/usr/bin/ssh -o BatchMode=yes -o ConnectTimeout=5 pp-ms1.pp-ts hermes-ctl hermes-kanban-mcp` (zero open ports on `pp-ms1`, key-only SSH over Tailscale).
- **Proactive Automation, Webhooks, and Triage (`pp-ms1`, `pp-router1`, `pp-nas1`, `pp-wsl1`)**:
  - **Loopback webhook adapter & scoped Caddy ingress**: `my.hermesCoordinator.webhook.enable = true` enforces `platforms.webhook` on `127.0.0.1:8644` inside `/etc/hermes/config.yaml`. `pp-ms1` Caddy proxies `/webhooks/*` and `/p/*/webhooks/*` exclusively from `10.0.0.1` (`pp-router1`) and `10.0.0.105` (`pp-nas1`), rejecting other callers with `403`.
  - **Unified automation package (`pkgs/hermes-automation`)**: Single `uv` project packaged via `uv2nix`, containing shared helpers, the 9 Hermes cron watchdogs (deployed via `my.hermesCoordinator.profileScripts` as `0700` `.py` launchers under `~hermes/.hermes/profiles/<profile>/scripts/`), the NixOS `hermes-webhook-relay` bridges and host probes (`alertmanager-bridge`, `mail-bridge`, `paperless-digest`, `glitchtip-watch`, `backup-audit` via `modules/services/hermes-host-probes.nix`, `observability.nix`, `stalwart.nix`, and `paperless.nix`), and the declarative `catalog.toml` + `hermes-automation sync [--apply]` reconciler for all 17 cron jobs and 6 multiplexed webhook routes. All host probes sign payloads with `X-Webhook-Signature-V2` + `X-Webhook-Timestamp` using per-host SOPS secrets without weakening `pp-ms1` `pf` confinement. Gitea sets `security.ALLOWED_HOST_LIST` + `EGRESS_MODE` and caps Actions retention (`ARTIFACT_RETENTION_DAYS`, `LOG_RETENTION_DAYS`).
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
sudo hermes-ctl gui-status
sudo pfctl -a org.homelab.hermes-egress -sr

# Filesystem isolation (must be Permission denied)
sudo -Hu hermes ls "$HOME"
sudo -Hu hermes ls "$HOME/.ssh"

# PF egress isolation (LAN/other tailnet :443 refused; router :8444 + WAN + pp-wsl1 Rex allowed)
sudo -Hu hermes curl -sk --max-time 3 https://10.0.0.1/                        # Refused
sudo -Hu hermes curl -sk --max-time 3 https://10.0.0.105/                      # Refused
sudo -Hu hermes curl -s --max-time 3 http://100.64.0.1:7297/                   # Refused
sudo -Hu hermes curl -sI --max-time 5 https://gitea.prestonperanich.com:8444/  # 200 OK
sudo -Hu hermes curl -sI --max-time 5 https://github.com/                      # 200 OK
sudo hermes-ctl tea whoami                                                     # hermes-bot
sudo hermes-ctl gh pr list -R pperanich/dotfiles                               # scoped GitHub PAT
sudo hermes-ctl gh pr list -R zerovdd/zerovdd                                  # scoped org PAT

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
- **Backups**: `modules/services/backup/darwin-restic-gdrive.nix` backs up `pp-ms1`'s Hermes state (with online WAL snapshot of `state.db` via `sqlite-snapshot`) to Google Drive. Keep accepted code in git repositories and reconcile restored worker IDs against live Rex panes before resuming dispatch.

Related docs: [Hermes Host Setup](/guides/hermes-host-setup/), [Networking & Exposure](/architecture/networking-and-exposure/), [Tailnet & Remote Access](/architecture/tailnet-and-remote-access/), [Secrets & Key Management](/guides/secrets/), [Backups & Recovery](/guides/backups-and-recovery/), [`my.hermesCoordinator` Options](/reference/generated/options-services/#myhermescoordinator), [`my.hermesWorker` Options](/reference/generated/options-services/#myhermesworker).
