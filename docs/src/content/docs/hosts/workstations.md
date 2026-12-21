---
title: Workstations (pp-ml1 and pp-ms1)
description: macOS Apple Silicon workstations, shared Darwin modules, Colima container safety, and disk vs YubiKey SOPS workflows.
---

Both personal workstations run `aarch64-darwin` (`system.stateVersion = 6`) with Determinate Nix, Home Manager, and GNU Stow. `pp-ml1` is the portable laptop; `pp-ms1` is the Mac Studio deploy and build workstation.

## `pp-ml1` vs `pp-ms1`

| Property                          | `pp-ml1` (MacBook)                                        | `pp-ms1` (Mac Studio M5 Max)                                                                                                                                                                                                                                                                                                |
| --------------------------------- | --------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Headscale tag                     | `tag:admin` (`*:*`)                                       | `tag:agent-host` (deploy SSH + HTTPS + DNS + `pp-wsl1` Rex; no keyless `pperanich` Rex)                                                                                                                                                                                                                                     |
| `services.openssh.enable`         | `false`                                                   | `true` (key-only, `AllowUsers pperanich`, enables Rex via `ssh://`)                                                                                                                                                                                                                                                         |
| Colima VM resources               | Defaults (`2` CPU, `8 GiB` RAM, `100 GiB` disk)           | `my.colima = { cpus = 6; memory = 16; disk = 150; }`                                                                                                                                                                                                                                                                        |
| Local services                    | None                                                      | `hermesCoordinator` (`UID 502` Aqua + `:9480` + `pf` + Colima + Gitea `:8444`), `giteaRunner` (`UID 503` `user/503` + `sccache`), `feedme-ios-gui` Tart VM runner (`user/501/com.feedme.tart-ios-gui`, label `pp-ms1-ios-gui:host`; see [Gitea CI and Pages](/services/gitea-ci-and-pages/)), `caddyDns01`, Darwin `backup` |
| Extra host packages               | `ares-cli`, `cf`, `cloudflared`, `webos-tv`               | `hermes-ctl`, `hermes-automation`, `restic-gdrive` + shared Darwin + HM stack                                                                                                                                                                                                                                               |
| FileVault / Boot                  | FileVault On (portable)                                   | FileVault Off + locked auto-login `hermes` ([decision 0010](/decisions/0010-pp-ms1-bare-metal-hermes-gui-user/))                                                                                                                                                                                                            |
| SOPS admin key on disk            | Yes (`&pperanich-admin` in `~/.config/sops/age/keys.txt`) | No (per-workstation user key on disk; fleet edits use YubiKey)                                                                                                                                                                                                                                                              |
| Host SSH key in `sops/.sops.yaml` | Yes (`&pp-ml1-ssh`)                                       | Yes (`&pp-ms1-ssh`)                                                                                                                                                                                                                                                                                                         |

## Shared Darwin Stack

Both hosts import `base`, `sops`, `tailscale`, `pperanich`, `rust`, `sketchybar`, and `colima` (`machines/pp-ml1/configuration.nix` and `machines/pp-ms1/configuration.nix`):

- **`base` (`modules/system/base.nix`)**: Enables Determinate Nix (`nix.enable = false`, `determinateNix.customSettings`), Homebrew casks/brews, Touch ID + `tmux` `reattach` `sudo`, AC `pmset -c sleep 0 womp 1`, and a weekly `nh-clean` launchd daemon.
- **`pperanich` (`modules/users/pperanich.nix`)**: Sets `system.primaryUser = "pperanich"`, disables global `compinit` (managed by `zim`), exports `home.sessionVariables` to `launchd.user.envVariables`, grants `trusted-users = [ "root" "pperanich" ]`, and wires `home-profiles/pperanich` (`desktop = true`).
- **`colima` (`modules/services/colima.nix`, `home/.config/colima/default/colima.yaml`)**: Runs `colima start --foreground --save-config=false --ssh-config=false` as a `launchd` user agent (`~/Library/Logs/colima.{stdout,stderr}.log`) using Apple Virtualization (`vz`), Rosetta, nested virtualization, and `virtiofs`. Explicit `mounts` (`~/colima-shared`, `~/Documents/repos`) prevent Colima from falling back to mounting all of `$HOME` read-write and exposing `~/.ssh` or `~/.config/sops`.
- **`sketchybar` (`modules/desktop/sketchybar.nix`)**: Installs `sketchybar`, `sketchybar-helpers`, `switchaudio-osx`, `lua5_5`, `sketchybar-app-font`, and `jankyborders` (`blacklist = [ "App Store" "AMSUIPaymentViewService_macOS" ]` so borders never steal focus from Apple password prompts).
- **`aiTools` / `aiCliTools` (`modules/shell/ai-tools.nix`)**: `aiCliTools` installs CLI coding agents (`claude-code`, `opencode2`, `codex`, `herdr`, `pi`, `antigravity-cli`, `qmd`) from `inputs.llm-agents` (`cache.numtide.com`) for both `pperanich` and `hermes`; `aiTools` extends it with desktop GUI apps (`claude-desktop`, `antigravity-hub`, `handy`) for `pperanich`.
- **`apiKeys` (`modules/shell/api-keys.nix`)**: Decrypts `sops/users/pperanich-desktop.yaml` secrets into `~/.config/sops-nix/secrets/api_keys/<name>`; `home/.zshrc` exports each secret file as an uppercased environment variable if unset.
- **`rust` (`modules/shell/rust.nix`)**: `darwin.rust` is currently an empty placeholder; Rust toolchains are pulled per-project via flake `devShells`.
- **Stow (`base.nix`)**: Runs `dotfiles-sync` and `stow --no-folding home` on activation from `~/dotfiles`.

## SOPS Editing Workflow (`pp-ml1` vs `pp-ms1`)

Every encrypted file in `sops/` is encrypted to `&pperanich-admin` (`pp-ml1` disk key) plus `&yubikey0-slot1` and `&yubikey1-slot1` (`sops/.sops.yaml`):

```bash
# On pp-ml1 (uses ~/.config/sops/age/keys.txt)
sops --config sops/.sops.yaml sops/machines/pp-router1.yaml

# On pp-ms1 (uses YubiKey identity generated via `age-plugin-yubikey --identity`)
SOPS_AGE_KEY_FILE=~/.config/sops/age/yubikey-identity.txt \
  sops --config sops/.sops.yaml sops/machines/pp-router1.yaml
```

See [Secrets and Key Management](/guides/secrets/) for YubiKey identity creation and `pp-ms1` key onboarding.

## Building and Switching

```bash
nh darwin build . -H pp-ml1
nh darwin switch . -H pp-ml1
nh darwin switch . -H pp-ms1
```
