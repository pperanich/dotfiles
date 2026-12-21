---
title: Hermes Host Setup
description: Repeatable setup runbook for provisioning an isolated macOS Hermes coordinator host and Linux Hermes Rex worker host with shared dotfiles and CLI tools.
---

This guide documents how to provision a new Hermes host from scratch on macOS (coordinator) or Linux/NixOS (remote Rex worker), including the shared Home Manager shell environment (`home-profiles/hermes`) so remoting into `hermes` on either host gives the same `zsh`, stowed dotfiles, `nvim`, dev tools, and AI CLI agents as `pperanich`.

For the architecture and threat model behind the bare-metal macOS GUI user design, see [AI Agents (Hermes)](/services/ai-agents/) and [decision 0010](/decisions/0010-pp-ms1-bare-metal-hermes-gui-user/).

## Shared User Environment (`home-profiles/hermes`)

Both the macOS `hermes` account (`modules/services/hermes-coordinator.nix` with `homeManager.enable = true`) and Linux worker accounts (`modules/services/hermes-worker.nix` with `homeManager.enable = true`) import the same Home Manager profile at `home-profiles/hermes/default.nix`:

| Module                   | Provided Environment                                                                                                                           |
| ------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `homeManager.base`       | `zsh` (`zimfw`, Powerlevel10k), `dotfiles-sync` + `stow --no-folding home`, `direnv`/`nix-direnv`, `zoxide`, `atuin`, `comma`, Nix tools       |
| `homeManager.nvim`       | `neovim` + LazyVim config (`home/.config/nvim`), `ripgrep`, `fd`, `fzf`, `pkg-config`, `unzip`, `python3`                                      |
| `homeManager.tools`      | Modern CLI replacements (`bat`, `dust`, `duf`, `delta`, `lazygit`, `tmux`), `gh`, `tea`, `go`, `nodejs`, `bun`, `pixi`, `jq`, `nh`             |
| `homeManager.rex`        | `rex` CLI, `xterm-rex` terminfo, and agent skill/hook installation (`--session-naming=false`)                                                  |
| `homeManager.aiCliTools` | CLI coding agents from `llm-agents` (`claude-code`, `codex`, `opencode2`, `pi`, `herdr`, `antigravity-cli`, `qmd`) without desktop GUI bundles |

Deliberate differences from `home-profiles/pperanich`:

- **No `apiKeys` or `sops` by default**: Agent accounts never read `sops/users/pperanich-desktop.yaml`. `home/.zshrc` silently skips `~/.config/sops-nix/secrets/api_keys` when absent. Add a dedicated per-host or per-agent SOPS file later if you want static API keys for Hermes.
- **No `fonts` or `applications`**: GUI workstation apps stay on `pperanich`.
- **Atuin daemon disabled (`programs.atuin.daemon.enable = false`)**: Interactive Atuin history still works via local SQLite, while avoiding a Home Manager `gui/<uid>` LaunchAgent that would fail `nh darwin switch` before Aqua login on Darwin.
- **Isolated Colima profile (`--profile hermes`)**: On Darwin, Hermes writes its `4` CPU / `4 GiB` `gvproxy` config to `~hermes/.config/colima/hermes/colima.yaml` and exports `COLIMA_PROFILE=hermes` + `DOCKER_HOST`, so stowing `home/.config/colima/default/colima.yaml` never collides.

## Part 1: macOS Hermes Coordinator Host

### Prerequisites

Complete base machine onboarding from [Adding a Machine](/guides/adding-a-machine/) first:

1. Determinate Nix, Homebrew, and the host's SOPS compartment (`sops/machines/<host>.yaml`) are active.
2. The host is enrolled in Headscale with **`tag:agent-host`** (not `tag:admin`), so it cannot reach keyless `pperanich` Rex sessions on other hosts.
3. On `pp-router1`, split-horizon DNS, Caddy TLS re-proxy, and Blackbox targets route `hermes.prestonperanich.com` to the Mac's LAN IP, and the dedicated Gitea listener (`:8444`) is reachable from LAN and Tailscale.
4. `sops/machines/<host>.yaml` contains the Cloudflare API token required by `my.cloudflare.enable = true` and `my.caddyDns01.enable = true`.

### Step 1: Create the Isolated macOS GUI Account (`hermes`, UID/GID `502`)

`nix-darwin` intentionally leaves `hermes` out of `users.knownUsers` when `guiUser = true` so `nh darwin switch` never overwrites the OpenDirectory password hash or login keychain created by `sysadminctl`. Run the following interactively on the target Mac (never over non-interactive SSH):

```bash
# 1. Create dedicated group hermes (GID 502)
sudo dscl . -create /Groups/hermes PrimaryGroupID 502
sudo dscl . -create /Groups/hermes RealName "Hermes Agent"

# 2. Create Standard GUI user hermes (UID 502, GID 502) and prompt for password on stdin.
#    Do not append an `interactive` token; sysadminctl rejects it as an invalid option.
hermes_home="$(dirname "$HOME")/hermes"
sudo sysadminctl -addUser hermes \
  -fullName "Hermes Agent" \
  -UID 502 \
  -GID 502 \
  -home "$hermes_home" \
  -password -

# 3. Verify UID/GID, ensure hermes is not in staff or admin, and add only _developer (for XCUITest/lldb)
id hermes
sudo dseditgroup -o edit -d hermes -t user staff 2>/dev/null || true
dseditgroup -o checkmember -m hermes staff && echo "ERROR: still in staff" || echo "OK: not in staff"
dseditgroup -o checkmember -m hermes admin && echo "ERROR: still in admin" || echo "OK: not in admin"
sudo dseditgroup -o edit -a hermes -t user _developer

# 4. Lock down the home directory permissions
sudo chmod 0700 "$hermes_home"
```

Store the new macOS login password in SOPS immediately from your clipboard so it never touches shell history or terminal logs (run from an admin Mac inside `nix develop`):

```bash
# Copy the password to the clipboard first, then encrypt it into sops/machines/<host>.yaml
pw=$(pbpaste)
sops --config sops/.sops.yaml set sops/machines/<host>.yaml \
  '["hermes"]["macos-login-password"]' "$(jq -Rn --arg v "$pw" '$v')"
unset pw
```

### Step 2: Enroll Hermes Webapp Secrets in SOPS

Generate a recovery password, its scrypt verifier hash, and a 32-byte session signing key, and store all three under `hermes` in `sops/machines/<host>.yaml`:

- `hermes/web-password-recovery` (plaintext recovery copy kept only in SOPS)
- `hermes/web-password-hash` (scrypt hash consumed by `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH`)
- `hermes/web-signing-key` (64-hex-char secret consumed by `HERMES_DASHBOARD_BASIC_AUTH_SECRET`)

### Step 3: Configure the Host in Nix

In `machines/<host>/configuration.nix`, import `cloudflareCredentials`, `caddyDns01`, `hermesCoordinator`, and `backup` from `modules.darwin`, configure always-on `power` settings and Homebrew build dependencies (`mise`, `xcodegen`, `openjdk@17`, `binaryen`, `wabt`, `swiftformat`, `swiftlint`, `android-commandlinetools`, `android-ndk`), and enable `my.hermesCoordinator` (see `machines/pp-ms1/configuration.nix` for the full working host file):

```nix
my.hermesCoordinator = {
  enable = true;
  guiUser = true;
  autoLockConsole = true;
  writableConfig = true;
  homeManager.enable = true;
  uid = 502;
  gid = 502;
  stateDir = "<macOS home root>/hermes"; # matches ~hermes on Darwin
  androidSdkDir = "/Library/Android/sdk";
  extraPathDirs = [
    "/opt/homebrew/bin"
    "/opt/homebrew/sbin"
  ];
  extraPackages = with pkgs; [
    mise
    sops
    age
    rustup
    hermes-automation
  ];
  gitea = {
    enable = true;
    tokenSecret = "hermes/gitea-token";
  };
  github = {
    enable = true;
    username = "pperanich";
    defaultOwner = "pperanich";
    owners = {
      pperanich.tokenSecret = "hermes/github-token-pperanich";
      zerovdd.tokenSecret = "hermes/github-token-zerovdd";
    };
  };
  colima = {
    enable = true;
    profile = "hermes";
    cpus = 4;
    memory = 4;
    disk = 40;
  };
  model = "gpt-6-sol";
  publicUrl = "https://hermes.prestonperanich.com";
  username = "operator";
  passwordHashSecret = "hermes/web-password-hash";
  signingKeySecret = "hermes/web-signing-key";
  workerEndpoint = "http://${rexWorker.users.hermes}@${rexWorker.address}:${toString rexWorker.port}";
  gitUserName = "Preston Peranich";
  gitUserEmail = "pperanich@gmail.com";
  rex = {
    enable = true;
    tailnetPort = 7298;
  };
  pf = {
    enable = true;
    allowedDnsServers = [
      "10.0.0.1"
      "fd12:3456:789a:bcde::1"
      "100.100.100.100"
    ];
    allowedTcpEndpoints = [
      {
        inherit (rexWorker) address port;
      }
      {
        address = giteaDev.lanAddress;
        inherit (giteaDev) port;
      }
      {
        address = giteaDev.tailscaleIpv4;
        inherit (giteaDev) port;
      }
      {
        address = giteaDev.tailscaleIpv6;
        inherit (giteaDev) port;
      }
    ];
  };
};
```

Also add a Rex host shortcut (for example `pp-ms1-hermes` -> `http://<host>.pp-ts:7298`) in `home-profiles/pperanich/rex-hosts.lua` so you can attach directly with `rex -S <host>-hermes`.

### Step 4: Switch Darwin and Verify Home Manager Activation

Run from the target Mac:

```bash
nh darwin switch . -H <host>
```

On activation, `nix-darwin` automatically:

1. Verifies `hermes` has UID/GID `502` and belongs to neither `staff` nor `admin`.
2. Syncs `hermes`'s OpenDirectory `UserShell` to `/run/current-system/sw/bin/zsh`.
3. Activates Home Manager for `hermes`: clones `https://github.com/pperanich/dotfiles.git` into `~hermes/dotfiles`, runs `dotfiles-sync`, runs `stow --no-folding home`, and installs Rex's agent skill/hooks (`--session-naming=false`).
4. Installs `/etc/hermes/config.yaml` (immutable security and webapp listener policy when `writableConfig = true`), seeds `~hermes/.hermes/config.yaml` if absent so WebUI/CLI edits persist, and installs `~hermes/workspace/AGENTS.md`, `~hermes/.config/colima/hermes/colima.yaml`, and the Aqua `LaunchAgent` plists (`org.nixos.hermes-rex`, `org.nixos.hermes-screen-lock`, `org.nixos.hermes-colima`).
5. Enables macOS Fast User Switching (`MultipleSessionEnabled = true`) so you can click **Switch User** from the locked `hermes` screen to sign in as `pperanich` without logging `hermes` out and killing `gui/502`.
6. Loads the `org.homelab.hermes-egress` `pf` anchor and starts `ai.hermes.gateway`.

:::note[Remote `deploy-rs` and SSH switches]
On stationary Darwin hosts with `my.remoteDeploy.enable = true` and Home Manager `copyApps` (desktop profiles shipping notarized `.app` bundles), enable **Allow full disk access for remote users** under **System Settings → General → Sharing → Remote Login → (i)** so Home Manager can update `~/Applications/Home Manager Apps/*.app` over SSH (`sshd` restricts login via `AllowUsers` to key-only `pperanich` and `root`, keeping `hermes` excluded from SSH). Sandboxed `org.p0deje.Maccy` defaults are still skipped in non-Aqua sessions (`modules/system/base.nix`), and `userLaunchd` scopes `launchctl setenv` via `launchctl asuser "$primary_uid"`.
:::

The first interactive `zsh` shell opened as `hermes` downloads the SHA-256-verified `zimfw` release and Zim plugins (`powerlevel10k`, completions, syntax highlighting, autosuggestions) over public HTTPS (allowed by `pf`).

Optionally install `agent-kit` guards (`agent-guard`, `agent-kit`) into `~hermes/.local/bin` so the stowed `core.hooksPath` commit-msg check and coding-agent hooks run without skipping:

```bash
sudo hermes-ctl /bin/sh -c 'uv tool install --editable "$HOME/dotfiles/agent-kit" && agent-kit install'
```

### Step 5: Provision Shared Read-Only Native Toolchains (Xcode + Android SDK)

1. **Xcode & iOS Simulators** (as `pperanich`):

   ```bash
   sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
   sudo xcodebuild -license accept
   sudo xcodebuild -runFirstLaunch
   sudo DevToolsSecurity -enable
   xcodebuild -downloadPlatform iOS
   ```

   Keep all Apple ID sessions, Xcode signing certificates, and App Store Connect keys strictly in `pperanich`. Never sign in to an Apple ID inside `hermes`. For hosted iOS/macOS `XCUITest` CI, see [Gitea CI and Pages](/services/gitea-ci-and-pages/) covering `pp-ms1`'s `feedme-ios-gui` Tart Aqua VM (`pp-ms1-ios-gui:host`, `user/501/com.feedme.tart-ios-gui`) and `pp-wd1`'s Windows NSSM runner (`windows-x64:host`, `windows-latest:host`, Rex `:7298`).

2. **Shared read-only Android SDK** (`/Library/Android/sdk`, owned by `pperanich:wheel`, `0755`):

   ```bash
   sudo mkdir -p /Library/Android/sdk
   sudo chown pperanich:wheel /Library/Android/sdk
   sudo chmod 0755 /Library/Android/sdk

   sdkmanager --sdk_root=/Library/Android/sdk \
     "platform-tools" \
     "platforms;android-35" \
     "build-tools;35.0.0" \
     "emulator" \
     "system-images;android-35;google_apis;arm64-v8a"
   ```

   `hermes` reads the SDK at `/Library/Android/sdk` via `ANDROID_HOME` and stores its own mutable AVDs under `~hermes/.android/avd`.

### Step 6: Configure Zero-Touch Boot (Stationary Desktops Only)

Skip this step on portable laptops. On a stationary desktop (see [decision 0010](/decisions/0010-pp-ms1-bare-metal-hermes-gui-user/)), disable FileVault and enable macOS Automatic Login for non-admin `hermes` so `gui/502`, `CoreSimulatorService`, `org.nixos.hermes-rex`, and `org.nixos.hermes-colima` recover unattended after power loss while `org.nixos.hermes-screen-lock` locks the physical monitor immediately:

```bash
# 1. Disable FileVault and wait until `fdesetup status` prints "FileVault is Off."
sudo fdesetup disable
fdesetup status

# 2. Enable Automatic Login for non-admin hermes (paste password from SOPS clipboard)
sudo sysadminctl -autologin set -userName hermes -password -

# 3. Reboot once and verify the Aqua session is live while the display locks automatically
sudo shutdown -r now
```

After reboot, verify on the Mac:

```bash
sudo hermes-ctl gui-status
```

Expected output: `gui/502: active`, `org.nixos.hermes-rex: loaded`, `xcode-select: /Applications/Xcode.app/Contents/Developer`, `ANDROID_HOME: /Library/Android/sdk (present)`, `org.nixos.hermes-colima: loaded`, and `colima socket: ready`. (`hermes-ctl gui-status` also auto-elevates via `sudo` when run as `pperanich`.)

### Step 7: Authorize Provider CLIs

Authenticate Hermes and any CLI coding agents you want active inside `hermes` (either via `sudo hermes-ctl` or inside an interactive `rex -S <host>-hermes` pane):

```bash
sudo hermes-ctl hermes auth add openai-codex --type oauth
sudo hermes-ctl codex login --device-auth
sudo hermes-ctl codex login status

# Optional additional CLI agents from homeManager.aiCliTools:
sudo hermes-ctl claude auth login
```

### Step 8: Enroll Scoped Forge Tokens and Offsite Backups

1. **Direct Gitea authentication ([decision 0011](/decisions/0011-retire-git-token-broker/))**: Create the non-admin `hermes-bot` user in Gitea, run `GITEA_ADMIN_TOKEN=... bin/sync-gitea-protection.sh --apply` to configure Write collaborator access, `main`/`master` branch protection, `ferro/dev` CI-gated merge protection, and `*` tag protection, mint a scoped PAT (`read:user`, `write:repository`, `write:issue`) for `hermes-bot`, enroll it as `hermes/gitea-token` in `sops/machines/<host>.yaml`, set `my.hermesCoordinator.gitea.enable = true`, and switch.
2. **Owner-scoped GitHub fine-grained PATs (optional)**: On each selected GitHub repository, enforce strict Repository Rulesets without Admin bypass (`bypass_actors: []`) on `main` and all tags (`*`). Mint one fine-grained PAT per resource owner (limited to the selected repositories with `Contents: Read and write`, `Pull requests: Read and write`, `Issues: Read and write`, `Actions: Read-only`, `Checks: Read-only`), enroll them as `hermes/github-token-<owner>` in `sops/machines/<host>.yaml`, enable `my.hermesCoordinator.github` (or `my.hermesWorker.github`), and switch.
3. **Offsite Restic backup**: Enroll `restic-gdrive-password` and `rclone-gdrive-conf` in `sops/machines/<host>.yaml`, run a one-time manual `restic init` against the Google Drive repository, set `my.backup.googleDrive.enable = true`, and switch. See [Backups & Recovery](/guides/backups-and-recovery/).

### Step 9: Verify Isolation and Shell Experience

Run the daemon, `pf`, filesystem, and remote-worker checks in [AI Agents (Hermes) Verification](/services/ai-agents/#verification), then verify the Home Manager terminal environment over Rex:

```bash
# Attach interactively to hermes over the tailnet
rex -S pp-ms1-hermes

# Inside the hermes zsh pane:
echo "$SHELL $COLIMA_PROFILE $DOCKER_HOST $ANDROID_HOME"
command -v zsh nvim claude codex opencode pi herdr qmd gh tea go node bun delta lazygit
colima status
```

## Part 2: Linux Hermes Worker Host (NixOS / NixOS-WSL)

### Step 1: Enable `my.hermesWorker`

Import `hermesWorker` from `modules.nixos` alongside `base`, `sops`, `tailscale`, `pperanich`, and `rust` in `machines/<worker-host>/configuration.nix` (see `machines/pp-wsl1/configuration.nix`):

```nix
my.rex.loginServer = {
  enable = true;
  inherit (lib.my.homelab.rexWorker) port;
  principals = [
    "tailscale:tag:admin"
    "tailscale:tag:mobile"
  ];
};

my.hermesWorker = {
  enable = true;
  users = lib.attrValues lib.my.homelab.rexWorker.users; # [ "hermes" ]
  wslConfinement = true; # true on NixOS-WSL; leave false on bare-metal Linux
  gitUserName = "Preston Peranich";
  gitUserEmail = "pperanich@gmail.com";
};
```

Enabling `my.hermesWorker` automatically provisions:

- Unprivileged account(s) (`hermes`) with `homeMode = "0700"`, `linger = true`, and `shell = pkgs.zsh`.
- The shared `home-profiles/hermes` Home Manager environment (`base` + stowed dotfiles, `nvim`, `tools`, `rex`, `aiCliTools`, Atuin daemon off).
- `/home/<user>/repos` (`0700`) and `/home/<user>/.gitconfig`.
- Rex login server admission for `tailscale:tag:agent-host`, `tailscale:tag:admin`, and `tailscale:tag:mobile` (`pp-wsl1-hermes` in `home-profiles/pperanich/rex-hosts.lua`).
- When `wslConfinement = true`, `systemd.tmpfiles.rules` POSIX ACLs denying `u:<user>:---` on `/run/WSL` and `/mnt`.

### Step 2: Wire Headscale and Coordinator Routing

1. Ensure the worker host's tailnet IP and port (`7297`) are permitted from `tag:agent-host` in `machines/pp-router1/configuration.nix` (`my.headscale.extraAcls`).
2. Point `lib.my.homelab.rexWorker.address` (in `lib/default.nix`) at the worker's tailnet IP, which updates both `my.hermesCoordinator.workerEndpoint` and `my.hermesCoordinator.pf.allowedTcpEndpoints`.
3. On a NixOS-WSL worker, run `bin/wsl-keepalive.ps1` once elevated on the Windows host so WSL stays alive without an interactive Windows session (see [`pp-wsl1`](/hosts/pp-wsl1/#offsite-backups-and-windows-keep-alive)).

### Step 3: Deploy and Authorize Provider CLIs

```bash
deploy .#<worker-host>
```

Authorize CLI agents on the worker host (via SSH as `pperanich` or by attaching via `rex -S pp-wsl1-hermes`):

```bash
sudo -Hu hermes /etc/profiles/per-user/hermes/bin/codex login --device-auth
sudo -Hu hermes /etc/profiles/per-user/hermes/bin/codex login status
```

Optionally install `agent-kit` guards for the worker:

```bash
sudo -Hu hermes /bin/sh -c 'uv tool install --editable "$HOME/dotfiles/agent-kit" && agent-kit install'
```

### Step 4: Verify Worker Confinement and Tooling

Run the Rex admission test from the coordinator (`hermes` allowed, `pperanich` denied) and, on WSL, the `/mnt` and `/run/WSL` ACL denial tests in [AI Agents (Hermes) Verification](/services/ai-agents/#verification). Verify the shared shell tools inside a worker Rex shell:

```bash
rex -S pp-wsl1-hermes
# Inside the pane:
command -v zsh nvim claude codex opencode pi herdr qmd gh tea go node bun delta lazygit
```

## Replacing or Migrating a Hermes Host

When moving Hermes to a replacement machine:

1. Follow Part 1 (Steps 1–6) on the replacement Mac or Part 2 (Steps 1–3) on the replacement Linux worker.
2. Restore `~hermes/.hermes` (SQLite snapshot + memories/sessions) from the Google Drive Restic repository (see [Backups & Recovery](/guides/backups-and-recovery/)).
3. Update `pp-router1` DNS/Caddy/Blackbox (for a coordinator IP change) or `lib/default.nix` `rexWorker.address` + `pp-router1` `extraAcls` (for a worker IP change) and redeploy `pp-router1`.
4. Re-authorize provider OAuth tokens if the host identity changed, and verify with the checklist in [AI Agents (Hermes)](/services/ai-agents/#verification).

## Proactive Automations & Webhooks

When `my.hermesCoordinator.webhook.enable = true` and `profileScripts` are configured on the coordinator:

1. Enroll the shared webhook HMAC secrets in SOPS on both the router (`hermes-webhooks/{alertmanager,mail,gitea}-secret`) and coordinator (`hermes/webhook-{alertmanager,mail,gitea}-secret`).
2. After `nh darwin switch`, confirm `127.0.0.1:8644` is listening (`lsof -nP -iTCP:8644 -sTCP:LISTEN`) and inspect configured profiles, cron routines (`hermes cron list`), and webhook subscriptions (`hermes webhook list`) via `sudo hermes-ctl hermes ...`.
3. Hermes `v1.0.0` rejects symlinked scripts outside `<profile_home>/scripts/` and rejects paused jobs as webhook `--cron-job` targets; `hermes-coordinator.nix` copies scripts as regular `0700` files and webhook-only cron targets use an annual schedule with a `[SILENT]` guard.

Related docs: [AI Agents (Hermes)](/services/ai-agents/), [Adding a Machine](/guides/adding-a-machine/), [Workstations](/hosts/workstations/), [`pp-wsl1`](/hosts/pp-wsl1/), [Secrets & Key Management](/guides/secrets/), [ADR 0010](/decisions/0010-pp-ms1-bare-metal-hermes-gui-user/).
