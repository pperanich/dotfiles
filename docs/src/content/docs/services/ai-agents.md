---
title: AI Agents (Hermes and OpenClaw)
description: Sandboxed Hermes and OpenClaw coordinators on pp-nas1 paired with isolated Codex workers over Rex on pp-wsl1.
---

Hermes (`modules/services/hermes-coordinator.nix`) and OpenClaw (`modules/services/openclaw.nix`) run side by side on `pp-nas1` so both coordinators can be evaluated under identical sandboxing and worker isolation.

## Architecture

```mermaid
flowchart LR
  Client["Phone / Browser\n(LAN or Tailnet)"]
  NCaddy["pp-nas1 Caddy :443\n(strips -X-Forwarded-Prefix)"]

  subgraph NAS["pp-nas1 (10.0.0.105) — Sandboxed Coordinators"]
    Hermes["hermes-agent\n127.0.0.1:9480\n(InaccessiblePaths -/tank, /var/lib:ro)"]
    OpenClaw["openclaw-gateway\n127.0.0.1:18789\n(tools.exec.mode = ask)"]
  end

  ACL["Headscale ACL\ntag:nas -> 100.64.0.4:7297"]

  subgraph WSL["pp-wsl1 (100.64.0.4:7297) — Rex Login Server"]
    HWorker["hermes-worker\n(/run/WSL & /mnt denied,\n~/src HTTPS only)"]
    OWorker["openclaw-worker\n(/run/WSL & /mnt denied,\n~/src HTTPS only)"]
  end

  Client -->|"https://hermes.prestonperanich.com"| NCaddy -->|"127.0.0.1:9480"| Hermes
  Client -->|"https://openclaw.prestonperanich.com"| NCaddy -->|"127.0.0.1:18789"| OpenClaw
  Hermes & OpenClaw -->|"rex -S http://{worker}@100.64.0.4:7297"| ACL
  ACL --> HWorker & OWorker
```

- **Coordinators on `pp-nas1`**:
  - **Hermes** (`hermes-agent` `v0.23.3`, [decision 0009](/decisions/0009-hermes-agent-keeps-its-own-nixpkgs/)) runs as `hermes` on **`127.0.0.1:9480`** (`https://hermes.prestonperanich.com`, default model `gpt-6-sol`, `MemoryHigh = 768M`, `MemoryMax = 1G`). NAS Caddy strips `-X-Forwarded-Prefix`.
  - **OpenClaw** (`inputs.nix-openclaw`) runs as `openclaw` on **`127.0.0.1:18789`** (`https://openclaw.prestonperanich.com`, `openai/gpt-6-sol`, `tools.exec.mode = "ask"`, `MemoryHigh = 2560M`, `MemoryMax = 3G`).
  - Both units confine the coordinator on `pp-nas1` (`InaccessiblePaths = [ "-/tank" ]`, `TemporaryFileSystem = "/var/lib:ro"`, `BindPaths = [ service.stateDir ]`) so tool calls cannot read `/tank` or other services' `/var/lib` directories.
- **Tailnet boundary and Rex workers on `pp-wsl1`**:
  - Headscale ACL (`tag:nas` -> `100.64.0.4:7297`) permits `pp-nas1` to reach `pp-wsl1`'s Rex login server (`lib.my.homelab.rexWorker`).
  - Rex admits any `tag:nas` caller to both worker accounts (`hermes-worker`, `openclaw-worker`); separation between the two coordinators is enforced by each coordinator's workspace `AGENTS.md` (`workerEndpoint`).
  - Both worker accounts are isolated on `pp-wsl1`: `homeMode = "0700"`, no extra Unix groups, `systemd.tmpfiles.rules` ACL-denying `/run/WSL` and `/mnt`, `umask=077` on Windows mounts, and `guiApplications=false` in `home/.wslconfig` (disables WSLg X11/clipboard sharing). Workers have no git push credentials and clone over HTTPS into `~/src`.

## First Sign-In and Provider Auth

| Step                                     | Hermes (`hermes.prestonperanich.com`)                                                                                                                 | OpenClaw (`openclaw.prestonperanich.com`)                                                                           |
| ---------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| **1. Fetch web secret (admin Mac)**      | `sops --config sops/.sops.yaml decrypt --extract '["hermes"]["web-password-recovery"]' sops/machines/pp-nas1.yaml \| pbcopy` (login user: `operator`) | `sops --config sops/.sops.yaml decrypt --extract '["openclaw-gateway-token"]' sops/machines/pp-nas1.yaml \| pbcopy` |
| **2. Browser approval (`pp-nas1`)**      | Sign in directly with `operator` and recovery password                                                                                                | `sudo openclaw-ctl devices list` then `sudo openclaw-ctl devices approve <deviceRequestId>`                         |
| **3. Authorize coordinator (`pp-nas1`)** | `sudo -Hu hermes env HERMES_HOME=/var/lib/hermes/.hermes /etc/profiles/per-user/hermes/bin/hermes auth add openai-codex --type oauth`                 | `sudo openclaw-ctl models auth login --provider openai --device-code` (`sudo openclaw-ctl models status`)           |
| **4. Authorize worker (`pp-wsl1`)**      | `sudo -Hu hermes-worker /etc/profiles/per-user/hermes-worker/bin/codex login --device-auth`                                                           | `sudo -Hu openclaw-worker /etc/profiles/per-user/openclaw-worker/bin/codex login --device-auth`                     |

:::caution[Shared ChatGPT Subscription]
Hermes, OpenClaw, `hermes-worker`, and `openclaw-worker` share one ChatGPT subscription, and some providers revoke the previous refresh token on each login. If one component logs another out, switch OpenClaw to an API key.
:::

- For OpenClaw, `/etc/openclaw/openclaw.json` is read-only; change the model via `my.openclaw.model` in `machines/pp-nas1/configuration.nix`. Because `tools.exec.mode = "ask"`, approve the first `rex` invocation in the Control UI with **allow always** (stored in OpenClaw's SQLite state, not Nix).

## Worker and Confinement Verification

Run from a `pp-nas1` terminal to verify Rex admission and worker execution (`rex-cli` and `worker` user vary per coordinator):

```sh
# Hermes coordinator -> hermes-worker
sudo -Hu hermes /etc/profiles/per-user/hermes/bin/rex --autostart=false \
  -S http://hermes-worker@100.64.0.4:7297 whoami --json
sudo -Hu hermes /etc/profiles/per-user/hermes/bin/rex --autostart=false \
  -S http://hermes-worker@100.64.0.4:7297 new --json --keep-open \
  hermes-smoke -- /run/current-system/sw/bin/bash -lc 'id -un; hostname; codex --version'

# OpenClaw coordinator -> openclaw-worker
sudo -Hu openclaw /etc/profiles/per-user/openclaw/bin/rex --autostart=false \
  -S http://openclaw-worker@100.64.0.4:7297 whoami --json
```

Expect `hermes-worker` (or `openclaw-worker`) and `pp-wsl1`. Requesting `http://pperanich@100.64.0.4:7297` from `pp-nas1` must be denied.

Run on `pp-wsl1` as `pperanich` after each deploy or `wsl --shutdown` to verify `/mnt` and `/run/WSL` ACL confinement (replacing `hermes-worker` with `openclaw-worker` to test both):

```sh
sudo -u hermes-worker ls /mnt/c          # Permission denied
d=$(mktemp -d) && chmod 755 "$d" && cp /mnt/c/Windows/System32/whoami.exe "$d"/ && chmod 755 "$d/whoami.exe"
sudo -u hermes-worker env WSL_INTEROP="$(ls /run/WSL/*_interop | head -1)" "$d/whoami.exe"   # connect failed 13
"$d/whoami.exe"                          # pp-wd1\prest
rm -r "$d"
```

Note that workers still share the WSL kernel and mirrored network with Windows (`localhost` services on `pp-wd1` remain reachable).

## Credentials, State, and Recovery

- **Hermes**: Nix renders `/run/secrets/rendered/hermes-web.env` from `hermes/web-password-hash` and `hermes/web-signing-key` (`hermes/web-password-recovery` stays in `sops/machines/pp-nas1.yaml`). Rotate the recovery password and its scrypt verifier together; changing the verifier or signing key invalidates browser sessions on restart.
- **OpenClaw**: Nix renders `/run/secrets/rendered/openclaw.env` from `openclaw-gateway-token`. `AGENTS.md` in `/var/lib/openclaw/workspace` is symlinked from the Nix store on every start (`modules/services/openclaw.nix`), while `SOUL.md`, `IDENTITY.md`, and `USER.md` belong to the agent. Logs live in `/var/lib/openclaw/logs/gateway.log`.
- **Backups**: Both modules self-register their SQLite databases (`/var/lib/hermes/.hermes/state.db` and `/var/lib/openclaw/state/openclaw.sqlite`) with `my.backup.sqliteDatabases`, and `/var/lib/hermes` + `/var/lib/openclaw` are covered by NAS ZFS snapshots and Restic off-site backups. Note that `pp-wsl1`'s Restic job backs up `/home/pperanich` only — keep durable work in git repositories, and reconcile restored chat worker IDs against live Rex panes before resuming tasks.

Related docs: [Networking & Exposure](/architecture/networking-and-exposure/), [Secrets & Key Management](/guides/secrets/), [Backups & Recovery](/guides/backups-and-recovery/), [`my.hermesCoordinator` Options](/reference/generated/options-services/#myhermescoordinator), [`my.openclaw` Options](/reference/generated/options-services/#myopenclaw).
