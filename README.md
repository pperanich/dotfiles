# Dotfiles

Nix-based system configuration using [flake-parts](https://flake.parts/), [deploy-rs](https://github.com/serokell/deploy-rs), [sops-nix](https://github.com/Mic92/sops-nix), the dendritic pattern via [import-tree](https://github.com/vic/import-tree), and [Headscale](https://headscale.net/) for tailnet remote access.

Full handbook and generated reference: **[https://pages.prestonperanich.com/dotfiles/](https://pages.prestonperanich.com/dotfiles/)**

## Quick Start

One command on a fresh macOS or Linux machine. It installs prerequisites when
missing (Xcode Command Line Tools on macOS, Determinate Nix on macOS/Linux),
clones this repo, and launches the interactive installer
([`pkgs/dotfiles-installer/`](pkgs/dotfiles-installer/)):

```bash
curl -fsSL https://raw.githubusercontent.com/pperanich/dotfiles/main/bin/install.sh | bash
```

What it does depends on the machine:

- **Starting your own configuration (recommended for templates):** when the
  local hostname is not defined in `machines/`, the menu defaults to
  scaffolding a fresh repo from `#dendritic` or `#private` — renaming the
  example user, host, and platform, optionally bootstrapping SSH/age keys and
  an encrypted `sops/secrets.yaml`, and initializing git.
- **Switching a host in this flake:** matches the local hostname (or lets you
  pick an existing host/profile), self-enrolls personal Macs via an attached
  admin YubiKey when needed, and runs `darwin-rebuild`, `nixos-rebuild`, or
  standalone `home-manager`.

It prints a plan and asks before changing anything. From an existing checkout,
run `./bin/install.sh` (or `nix run .#install`) to use that working tree
instead of cloning.

Safe to re-run: clean checkouts fast-forward (dirty working trees are left
untouched), Nix and CLT are only installed when absent, and each `switch` is
idempotent.

Useful flags:

| Flag                          | Purpose                                                              |
| ----------------------------- | -------------------------------------------------------------------- |
| `--dry-run`                   | Print the plan and exit without changing anything                    |
| `--host <name>`               | Pick a configuration other than the detected hostname                |
| `--home-only`                 | Standalone home-manager instead of the system config                 |
| `--prepare-darwin`            | On macOS: set hostnames, generate local keys, and print public facts |
| `--prepare-extra-files <dir>` | Stage an ephemeral SSH host key for `nixos-anywhere --extra-files`   |
| `--dir <path>`                | Clone target (default `~/dotfiles`, or `$DOTFILES_DIR`)              |
| `--ref <ref>`                 | Branch or tag to use (default `main`, or `$DOTFILES_REF`)            |
| `-y`, `--yes`                 | Skip confirmation prompts                                            |

`./bin/install.sh --help` lists the rest. Manual setup without the installer is
[below](#manual-setup).

Once installed, day-to-day work happens in the dev shell (see [Operating the Fleet](https://pages.prestonperanich.com/dotfiles/guides/operating-the-fleet/)):

```bash
cd ~/dotfiles
nix develop                                   # treefmt, sops, ssh-to-age, age-plugin-yubikey, bun, deploy-rs, nh, home-manager
deploy .#pp-wsl1                              # deploy a NixOS host (builds on the target, rolls back on failure)
deploy --hostname pp-nas1.pp-ts .#pp-nas1     # tailnet hostname for LAN hosts from an admin Mac
nh darwin switch . -H pp-ml1                  # switch Darwin locally
nh darwin switch . -H pp-ms1                  # switch Mac Studio locally
nix flake check --no-build                    # evaluate the flake and its checks
```

## Machines

| Hostname   | OS     | Type    | Description                      |
| ---------- | ------ | ------- | -------------------------------- |
| pp-ml1     | Darwin | Laptop  | Personal MacBook (Apple Silicon) |
| pp-ms1     | Darwin | Desktop | Personal Mac Studio (M5 Max)     |
| pp-nas1    | NixOS  | Server  | NAS (BeeLink)                    |
| pp-router1 | NixOS  | Server  | Router                           |
| pp-rpi1    | NixOS  | SBC     | Raspberry Pi 3B+ GPIO debugger   |
| pp-wsl1    | NixOS  | VM      | WSL instance                     |

Live Nix-generated host details, exposed virtual hosts, Headscale ACLs, and VLAN/DHCP allocations are published in the [Fleet & Service Inventory](https://pages.prestonperanich.com/dotfiles/reference/generated/fleet-inventory/).

## Starting your own

The easiest way to start your own flake from either template is the interactive
installer — it handles the template init, user/host/platform renames, optional
SSH/age + `sops/secrets.yaml` bootstrap, and initial `git` setup:

```bash
curl -fsSL https://raw.githubusercontent.com/pperanich/dotfiles/main/bin/install.sh | bash
```

If you prefer to initialize the raw template files yourself and rename
`example` manually:

- **`#dendritic`** — the full architecture stripped of everything personal
  (flake-parts/import-tree plumbing, NixOS + Darwin + home-manager base
  modules, sops-nix wiring, example machines, and an opt-in clan setup; source:
  [templates/dendritic/](templates/dendritic/)):

  ```bash
  nix flake init -t github:pperanich/dotfiles#dendritic
  ```

- **`#private`** — machines you would rather not name in a public repo, as a
  downstream flake whose only input is your public config so `nixpkgs` never
  drifts from the modules it imports (switches with `nixos-rebuild`,
  `darwin-rebuild`, or `nh`; source: [templates/private/](templates/private/),
  background in [Private Machines](https://pages.prestonperanich.com/dotfiles/guides/private-machines/)):

  ```bash
  nix flake init -t github:pperanich/dotfiles#private
  ```

## Documentation

The full operator handbook lives at **[https://pages.prestonperanich.com/dotfiles/](https://pages.prestonperanich.com/dotfiles/)**:

- **Architecture**: [Flake & Modules](https://pages.prestonperanich.com/dotfiles/architecture/flake-and-modules/), [Fleet Topology](https://pages.prestonperanich.com/dotfiles/architecture/fleet-topology/), [Networking & Exposure](https://pages.prestonperanich.com/dotfiles/architecture/networking-and-exposure/), [Tailnet & Remote Access](https://pages.prestonperanich.com/dotfiles/architecture/tailnet-and-remote-access/)
- **Guides**: [Operating the Fleet](https://pages.prestonperanich.com/dotfiles/guides/operating-the-fleet/), [Adding a Machine](https://pages.prestonperanich.com/dotfiles/guides/adding-a-machine/), [Secrets & Key Management](https://pages.prestonperanich.com/dotfiles/guides/secrets/), [Private Machines](https://pages.prestonperanich.com/dotfiles/guides/private-machines/)
- **Reference**: [Fleet & Service Inventory](https://pages.prestonperanich.com/dotfiles/reference/generated/fleet-inventory/), [Router Options](https://pages.prestonperanich.com/dotfiles/reference/generated/options-router/), [Service & System Options](https://pages.prestonperanich.com/dotfiles/reference/generated/options-services/)

## Manual Setup

Skipping the bootstrap script, install Nix:

```bash
curl --proto '=https' --tlsv1.2 -sSf -L https://install.determinate.systems/nix | sh -s -- install
```

then switch directly:

```bash
# NixOS
sudo nixos-rebuild switch --flake .#<hostname>

# Darwin (first run; afterwards use darwin-rebuild)
nix run nix-darwin -- switch --flake .#<hostname>

# Home-manager (standalone)
nix run home-manager -- switch --flake .#<username>
```

## References

- [Flake-parts](https://flake.parts/)
- [deploy-rs](https://github.com/serokell/deploy-rs)
- [Headscale](https://headscale.net/)
- [import-tree](https://github.com/vic/import-tree)
- [sops-nix](https://github.com/Mic92/sops-nix)
- [NixOS](https://nixos.org/manual/nixos/stable/)
- [nix-darwin](https://github.com/LnL7/nix-darwin)
- [home-manager](https://nix-community.github.io/home-manager/)

## License

MIT
