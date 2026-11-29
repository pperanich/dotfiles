# Dotfiles

Nix-based system configuration using [flake-parts](https://flake.parts/), [deploy-rs](https://github.com/serokell/deploy-rs), [sops-nix](https://github.com/Mic92/sops-nix), the dendritic pattern via [import-tree](https://github.com/vic/import-tree), and [Headscale](https://headscale.net/) for tailnet remote access.

Full handbook and generated reference: **[https://pages.prestonperanich.com/dotfiles/](https://pages.prestonperanich.com/dotfiles/)**

## Quick Start

One command on a fresh machine. It clones this repo, installs Determinate Nix
if missing, and switches the configuration matching the machine's hostname:

```bash
curl -fsSL https://raw.githubusercontent.com/pperanich/dotfiles/main/bin/install.sh | bash
```

It prints a plan and asks for confirmation before touching anything. From an
existing checkout, run `./bin/install.sh` instead and it uses that working tree
rather than cloning.

Safe to re-run: the checkout is fast-forwarded (never reset, and skipped
entirely when dirty), Nix is only installed when absent, and each `switch` is
idempotent.

Useful flags:

| Flag            | Purpose                                                   |
| --------------- | --------------------------------------------------------- |
| `--dry-run`     | Print the plan and exit                                   |
| `--host <name>` | Pick a configuration other than the detected hostname     |
| `--home-only`   | Standalone home-manager instead of the system config      |
| `--dir <path>`  | Clone target (default `~/dotfiles`, or `$DOTFILES_DIR`)   |
| `--ref <ref>`   | Branch or tag to use (default `main`, or `$DOTFILES_REF`) |
| `-y`, `--yes`   | Skip the confirmation prompt                              |

`./bin/install.sh --help` lists the rest. Manual setup without the script is
[below](#manual-setup).

Once installed, day-to-day work happens in the dev shell (see [Operating the Fleet](https://pages.prestonperanich.com/dotfiles/guides/operating-the-fleet/)):

```bash
cd ~/dotfiles
nix develop                                   # treefmt, sops, ssh-to-age, age-plugin-yubikey, bun, deploy-rs, nh, home-manager
deploy .#pp-wsl1                              # deploy a NixOS host (builds on the target, rolls back on failure)
deploy --hostname pp-nas1.pp-ts .#pp-nas1     # tailnet hostname for LAN hosts from an admin Mac
nh darwin switch . -H pp-ml1                  # switch Darwin locally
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

The same architecture, stripped of everything personal, ships as a flake template:

```bash
nix flake init -t github:pperanich/dotfiles#dendritic
```

It includes the flake-parts/import-tree plumbing, NixOS + Darwin + home-manager base modules, sops-nix wiring, example machines, and an opt-in clan setup. Source: [templates/dendritic/](templates/dendritic/).

A second template covers the other half: machines you would rather not name in a public repo. It is a flake whose only input is a public config you already run, so there is one version to bump and no way for its nixpkgs to drift from the modules it imports.

```bash
nix flake init -t github:pperanich/dotfiles#private
```

It runs no clan and no deployment tool: `machines/<host>/` becomes a `nixosConfigurations` or `darwinConfigurations` entry, and you switch it with `nixos-rebuild`, `darwin-rebuild` or `nh`. It ships its own user module and home profile composing this repo's home modules, plus the three sops overrides a downstream machine needs. Source: [templates/private/](templates/private/), background in [Private Machines](https://pages.prestonperanich.com/dotfiles/guides/private-machines/).

`bin/install.sh` offers both interactively when it finds no configuration for the machine it is running on.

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
