---
title: Flake and Module Architecture
description: Dendritic flake-parts layout, auto-imported modules, overlays, lib.my helpers, Home Manager Stow activation, and docs plumbing.
---

This repository is a **dendritic Nix flake**: `flake.nix` delegates output construction to `flake-parts` and `import-tree`, and every `.nix` file under `modules/` is auto-imported.

```nix
# flake.nix
outputs = inputs: inputs.flake-parts.lib.mkFlake { inherit inputs; } (inputs.import-tree ./modules);
```

## Flake Inputs and Update Policy

Core inputs track rolling channels per [ADR 0005](/decisions/0005-nixpkgs-unstable-for-every-host/):

| Group                            | Inputs                                                                                                            | Follows `nixpkgs` | Notes                                                                                                             |
| -------------------------------- | ----------------------------------------------------------------------------------------------------------------- | ----------------- | ----------------------------------------------------------------------------------------------------------------- |
| Core & channels                  | `nixpkgs` (`nixpkgs-unstable`), `hardware`, `flake-parts`, `import-tree`, `flake-schemas`, `nixos-facter-modules` | —                 | Primary channel & flake plumbing                                                                                  |
| Builders & system                | `home-manager`, `darwin` (`master`), `nixos-wsl`, `disko`, `determinate`                                          | Yes               | System & disk lifecycle                                                                                           |
| Security & tooling               | `deploy-rs`, `sops-nix`, `nix-index-database`, `rust-overlay`, `treefmt-nix`                                      | Yes               | `systems` (`nix-systems/triplet`) sets target systems                                                             |
| App & agent inputs               | `rex`                                                                                                             | Yes               | —                                                                                                                 |
| Own `nixpkgs` (cached/pinned)    | `llm-agents` (`cache.numtide.com`), `hermes-agent` (`v1.0.0`), `personal-site`                                    | No                | `hermes-agent` keeps its own `patchelf` version ([ADR 0009](/decisions/0009-hermes-agent-keeps-its-own-nixpkgs/)) |
| Pinned in `bin/update-inputs.sh` | `nixpkgs-mongodb` (`8ce73368d1`), `nix-apple-fonts`                                                               | No                | Prevents hours-long UniFi MongoDB & font rebuilds                                                                 |
| Private                          | `feed-me` (`git+ssh://git@gitea.prestonperanich.com/pperanich/feed-me.git`)                                       | —                 | Imported by `pp-nas1`, `pp-router1`, `pp-ms1`, and `pp-wsl1`                                                      |

Update unpinned inputs via `bin/update-inputs.sh` (never a bare `nix flake update`):

```bash
bin/update-inputs.sh                     # All inputs except nix-apple-fonts & nixpkgs-mongodb
bin/update-inputs.sh nixpkgs home-manager
```

### Binary Caches

Configured in `modules/system/base.nix`:

- **NixOS (`nix.settings`)**: `https://cache.nixos.org`, `https://nix-community.cachix.org`, `https://cache.numtide.com`, plus Determinate Nix's substituter via `inputs.determinate.nixosModules.default`.
- **Darwin (`determinateNix.customSettings`)**: `https://install.determinate.systems`, `https://cache.numtide.com` (`niks3.numtide.com-1:DTx8wZduET09hRmMtKdQDxNNthLQETkc/yaX7M4qK0g=`).

## `modules/flake-parts/` Infrastructure

Every file in `modules/flake-parts/` owns one flake concern:

| File                      | Flake Outputs & Role                                                                                                                                                                                     |
| ------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `flake-parts.nix`         | Imports `flake-parts.flakeModules.modules` and `home-manager.flakeModules.home-manager`                                                                                                                  |
| `nixpkgs.nix`             | Sets `systems`, extends `lib` with `lib.my` (`flake.lib`), configures `perSystem.pkgs` with `allowUnfree` and `overlays/default.nix`                                                                     |
| `hosts.nix`               | Discovers `machines/<host>/configuration.nix`, derives class from `nixpkgs.hostPlatform` without forcing `imports`, injects `nixosBaseline`, and exports `checks.hosts-eval`                             |
| `deploy.nix`              | Exports `flake.deploy` (`pp-ms1`, `pp-router1`, `pp-nas1`, `pp-wsl1`, `remoteBuild = true`, rollback enabled) and `checks.deploy-nodes-eval`                                                             |
| `home.nix`                | Exposes `flake.homeModules` and `flake.homeConfigurations` (`x86_64-linux` via `lib.my.mkHomeConfigurations`)                                                                                            |
| `packages.nix`            | Exports custom packages (`cf`, `runmat`, `update-display`, `sqlite-snapshot`, `webos-tv`, `webos-devmode-renew`, `personal-site`, plus platform-gated helpers)                                           |
| `schemas.nix`             | Extends `flake-schemas` with `deploy`, `lib`, and `modules` schemas                                                                                                                                      |
| `templates.nix`           | Exports `flake.templates.{dendritic,private,default}` (`default = dendritic`)                                                                                                                            |
| `fmt.nix`                 | Configures `treefmt` (`nixfmt`, `deadnix`, `statix`, `shellcheck`, `shfmt`, `stylua`, `prettier`, `jsonfmt`, `yamlfmt`) with exclusions for `sops/`, `docs/bun.lock`, `docs/dist/**`, and generated docs |
| `shell.nix`               | Defines `devShells.default` (`sops`, `ssh-to-age`, `age-plugin-yubikey`, `bun`, `deploy-rs`, `nh`, `home-manager`, `treefmt`) and prepends `$PWD/bin/` to `PATH`                                         |
| `docs.nix`                | Evaluates `my.*` options via `pkgs.nixosOptionsDoc` + `pp-router1` inventory, builds `packages.docs-reference`, and runs `checks.{docs-reference-fresh,docs-hygiene}`                                    |
| `backup-check.nix`        | Exports `checks.backup-module-eval` (verifies `pp-router1`/`pp-nas1` Borg wiring) and `checks.sqlite-snapshot-test`                                                                                      |
| `router-check.nix`        | Exports `checks.kea-unbound-sync-test` (lease names in Unbound) and `checks.crowdsec-caddy-key-test` (the bouncer key script of `pp-router1`)                                                            |
| `service-units-check.nix` | Exports `checks.service-units-eval`: `ExecStart` escaping, restarts on a changed secret and webhook-only alerting on a synthetic host                                                                    |
| `agent-skills-check.nix`  | Exports `checks.{claude,antigravity}-skills-linked` verifying skill symlinks under `home/`                                                                                                               |
| `install-check.nix`       | Exports `checks.install-script-test` running `bin/tests/install-test.sh` in the Nix sandbox                                                                                                              |

### `nixosBaseline` Injection (`hosts.nix`)

Every NixOS host automatically receives `nixosBaseline`:

- Imports `disko.nixosModules.disko` if `machines/<host>/disko.nix` exists.
- Sets `hardware.facter.reportPath` if `machines/<host>/facter.json` exists.
- Sets `networking.hostId = lib.mkDefault "8425e349"`, `networking.useNetworkd = lib.mkDefault true`, key-only `services.openssh`, `users.users.root.openssh.authorizedKeys.keys = lib.my.deploySshKeys`, mDNS UDP `5353`, and emergency/rescue root shell access.

## Dendritic Module Exports

Modules under `modules/` export to `flake.modules.<class>.<name>` (`nixos`, `darwin`, `homeManager`), and hosts compose them in `machines/<host>/configuration.nix`. See [Authoring Modules](/tooling/authoring-modules/) for conventions and design rules.

:::note[Aggregator Modules]
Two modules re-import siblings to keep host configs concise:

- `modules/router/default.nix` (`flake.modules.nixos.router`) imports all 15 `router*` sub-modules.
- `modules/users/pperanich.nix` (`flake.modules.{nixos,darwin}.pperanich`) imports `modules.<class>.rex`.

When reflecting across `flake.modules.*` (as `modules/flake-parts/docs.nix` does), exclude `router` and `rex` so those modules are not evaluated twice.
:::

## Overlays and `lib.my`

### Overlays (`overlays/default.nix`)

Applied globally to `perSystem.pkgs`:

| Overlay           | Purpose                                                                                       |
| ----------------- | --------------------------------------------------------------------------------------------- |
| `sops-nix`        | `inputs.sops-nix.overlays.default`                                                            |
| `nix-apple-fonts` | Exposes `pkgs.apple-fonts`                                                                    |
| `personal-site`   | Exposes `pkgs.personal-site` from `inputs.personal-site`                                      |
| `comma`           | Overrides `comma` to invoke Determinate's `nix` binary cleanly with `lazy-trees`/`eval-cores` |
| `rust-overlay`    | `inputs.rust-overlay.overlays.default`                                                        |
| `additions`       | Imports custom derivations from `pkgs/`                                                       |
| `modifications`   | Package overrides (`my-curl`, `my-git`)                                                       |

### Extended Library (`lib/default.nix`)

Available via `lib.my.*` across modules and machines:

- **`relativeToRoot`**: Resolves paths relative to the repository root.
- **`sshKeys` / `deploySshKeys`**: Interactive user login keys vs root deploy keys (see [Tailnet and Remote Access](/architecture/tailnet-and-remote-access/)).
- **`sshHostKeys` / `mkKnownHosts`**: Pinned host public keys mapped to `<host>`, `<host>.home.arpa`, `<host>.pp-ts` (and `gitea.prestonperanich.com` for `pp-router1`).
- **`forgeLogin`**: Options, assertions, `gh` wrapper, and `git` / `tea` config for the Gitea and GitHub logins shared by `hermesCoordinator` and `hermesWorker` (`lib/forge-login.nix`). Each module declares its own SOPS secrets, because their owner and mode differ.
- **`homelab`**: Shared domain metadata (`publicDomain = "prestonperanich.com"`, `mkSub`) and `rexWorker` target coordinates (`100.64.0.4:7297`).
- **`getHomeDirs` / `mkHomeConfigurations`**: Discovers `home-profiles/` and builds standalone `homeConfigurations`.

## Home Manager and GNU Stow

- `home-profiles/pperanich/default.nix` imports `base`, `sops`, `nvim`, `tools`, `rex`, and (when `desktop = true`) `apiKeys`, `aiTools`, `fonts`, `applications`.
- `home-profiles/hermes/default.nix` shares `base`, `nvim`, `tools`, `rex`, and `aiCliTools` (CLI coding agents only, without `apiKeys`, desktop apps, or the Atuin daemon) across both Darwin and Linux `hermes` accounts.
- `home-profiles/generic/default.nix` provides a minimal non-personal profile (`base`, `nvim`, `tools`, `fonts`, `rust`).
- On activation, `home.activation.stowHome` (`modules/system/base.nix`) runs `dotfiles-sync` to fast-forward `~/dotfiles` to the active clean flake revision (cloning if absent), runs `stow --no-folding home` so app state never writes back into tracked repo directories, and prunes dangling symlinks inside Stow-managed paths.

## Documentation Stack

Documentation lives under `docs/` using **Astro 7 + Starlight 0.43 + `astro-mermaid`** managed with **`bun`** (`pkgs.bun` in `devShells.default`). Nix-derived reference pages live in `docs/src/content/docs/reference/generated/` and are guarded by two sandboxed flake checks:

```bash
bin/gen-docs-reference.sh                                  # Regenerate reference/*.md from Nix
(cd docs && bun run check && bun run build)                # Validate links/frontmatter & build site
nix build --no-link .#checks.aarch64-darwin.docs-reference-fresh .#checks.aarch64-darwin.docs-hygiene
```

Verify private-input isolation on committed `HEAD` with `bin/check-private-input.sh feed-me pp-nas1 pp-router1 pp-ms1 pp-wsl1`.
