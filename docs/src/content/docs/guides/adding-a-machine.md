---
title: Adding a Machine
description: Onboarding a NixOS or Darwin host — configuration, SSH host key, SOPS compartment, install, deploy-rs, and Headscale enrollment.
---

This guide covers onboarding a new NixOS or Darwin host: machine configuration, SSH host key pinning, SOPS recipients, first install, `deploy-rs` registration, and Headscale enrollment.

## Prerequisites

- An admin Mac (`pp-ml1` or `pp-ms1`) with this repo checked out inside `nix develop` (provides `sops`, `ssh-to-age`, `age`, `age-plugin-yubikey`, `deploy-rs`, and `nh`).
- On `pp-ml1`, the admin age key at `~/.config/sops/age/keys.txt`; on `pp-ms1`, a YubiKey plugged in with `SOPS_AGE_KEY_FILE=~/.config/sops/age/yubikey-identity.txt` (see [Secrets & Key Management](/guides/secrets/)).
- Network access to the target (LAN or tailnet), and `root` SSH access on the installer ISO for bare-metal NixOS installs.

## Machine Naming Convention

```text
{prefix}-{os}{type}{num}   # General-purpose machines
{prefix}-{role}{num}       # Dedicated-role machines
```

| Component  | Values                                             |
| ---------- | -------------------------------------------------- |
| **Prefix** | `pp` (personal)                                    |
| **OS**     | `l` (Linux/NixOS), `m` (macOS/Darwin), `wsl` (WSL) |
| **Type**   | `l` (laptop), `d` (desktop), `s` (studio)          |
| **Role**   | `nas`, `rpi`, `router`, etc.                       |

Examples: `pp-ml1` (personal Mac laptop), `pp-ms1` (personal Mac Studio), `pp-nas1` (personal NAS).

## How Hosts Are Discovered

`modules/flake-parts/hosts.nix` builds every `machines/<host>/configuration.nix` into `nixosConfigurations` or `darwinConfigurations` based on the `nixpkgs.hostPlatform` declared directly in that file (not only inside `hardware-configuration.nix`). For NixOS hosts it auto-loads `disko.nix` and `facter.json` when present and applies baseline SSH (`PermitRootLogin = "prohibit-password"` for `deploySshKeys`), `systemd-networkd`, and emergency console shells.

Every host must also be listed alphabetically in `expectedHosts` in `modules/flake-parts/hosts.nix`, enforced by `checks.<system>.hosts-eval`.

## Step 1: Create the Host Configuration

### NixOS

Create `machines/<hostname>/configuration.nix`:

```nix
{ modules, ... }:
{
  imports = [
    ./hardware-configuration.nix
  ]
  ++ (with modules.nixos; [
    base
    sops
    tailscale
    pperanich
  ]);

  networking.hostName = "<hostname>";
  nixpkgs.hostPlatform = "x86_64-linux";

  my.pperanich.passwordHashSecret = "passwords/pperanich";
  users.mutableUsers = false;
}
```

`pperanich` creates the login user (`lib.my.sshKeys`). `passwordHashSecret` names the SOPS key holding the `yescrypt` hash accepted by `sudo` and the console. Generate hardware config with `nixos-generate-config --show-hardware-config > hardware-configuration.nix` or `disko.nix` + `nix run nixpkgs#nixos-facter -- -o facter.json`.

### Darwin

Create `machines/<hostname>/configuration.nix`:

```nix
{ modules, ... }:
{
  imports = with modules.darwin; [
    base
    sops
    tailscale
    pperanich
  ];

  networking.hostName = "<hostname>";
  nixpkgs.hostPlatform = "aarch64-darwin";
}
```

### Register Host

Add `<hostname>` alphabetically to `expectedHosts` in `modules/flake-parts/hosts.nix`.

## Step 2: Create and Pin the Host Key

Each host's SOPS recipient is derived from `/etc/ssh/ssh_host_ed25519_key`.

- **Bare-metal NixOS (`nixos-anywhere`)**: Stage a host key before install:

  ```bash
  bin/install.sh --host <hostname> --prepare-extra-files ~/tmp/<hostname>-extra
  ```

  This creates `etc/ssh/ssh_host_ed25519_key` (`0600`) and `.pub` and prints the `age1...` recipient. Delete `~/tmp/<hostname>-extra` after Step 6.

- **Existing NixOS host**: Read the host key over SSH:

  ```bash
  ssh pperanich@<hostname>.pp-ts cat /etc/ssh/ssh_host_ed25519_key.pub | ssh-to-age
  ```

  _(For a brand-new LAN-only host not yet on the tailnet, substitute `<hostname>.home.arpa` from an interactive shell.)_

- **Darwin**: Run the installer on the new Mac with an admin YubiKey plugged in (`./bin/install.sh --host <hostname>` or via `curl | bash`). It sets macOS hostnames, generates the host SSH, user SSH, and per-workstation user age keys idempotently, writes `~/.config/sops/age/yubikey-identity.txt`, updates `sops/.sops.yaml` and runs `sops updatekeys`, pins `lib/ssh-host-keys.nix` (when `sshd` is enabled), and optionally prompts to add `lib/default.nix`, `pp-router1` DHCP, and `home-profiles/pperanich/rex-hosts.lua` entries before switching. Without a YubiKey, run `--prepare-darwin` to generate the 3 local keys and print the 5 public facts to enroll from an existing admin Mac.

### Pin in `lib/ssh-host-keys.nix`

Add the public key (without trailing comment) to `lib/ssh-host-keys.nix` so `known_hosts` pins `<host>`, `<host>.home.arpa`, and `<host>.pp-ts`:

```nix
  <hostname> = "ssh-ed25519 AAAA...";
```

A Darwin laptop with Remote Login disabled (like `pp-ml1`) needs no entry.

## Step 3: Add the SOPS Recipient and Rule

Edit `sops/.sops.yaml`: add the age recipient under `&hosts` and a creation rule listing `*pperanich-admin`, `*yubikey0-slot1`, `*yubikey1-slot1`, and `*<hostname>`:

```yaml
- path_regex: (^|sops/)machines/<hostname>\.yaml$
  key_groups:
    - age:
        - *pperanich-admin
        - *yubikey0-slot1
        - *yubikey1-slot1
        - *<hostname>
```

Workstations whose Home Manager reads `sops/users/pperanich-desktop.yaml` also need a per-workstation user age key (since Home Manager cannot read `/etc/ssh/ssh_host_ed25519_key`). Never overwrite `~/.config/sops/age/keys.txt` on `pp-ml1` (which holds the fleet admin key); on a new workstation (such as `pp-ms1`):

```bash
test -e ~/.config/sops/age/keys.txt || age-keygen -o ~/.config/sops/age/keys.txt
```

Add that public key under `&users` and the `pperanich-desktop.yaml` rule in `sops/.sops.yaml`, then run `sops updatekeys` on `sops/users/pperanich-desktop.yaml`. See [Secrets & Key Management](/guides/secrets/).

## Step 4: Create the Host's SOPS File

Because `sops.validateSopsFiles = true`, any missing secret fails the Nix build:

```bash
sops --config sops/.sops.yaml sops/machines/<hostname>.yaml
```

For NixOS hosts, include `passwords/pperanich`:

```yaml
passwords:
  pperanich: $y$... # nix shell nixpkgs#mkpasswd -c mkpasswd -m yescrypt
```

Files under `sops/machines/*.yaml` are excluded from `treefmt` so `nix fmt` does not alter them.

## Step 5: Evaluate the Flake

```bash
nix flake check --no-build
```

## Step 6: First Install

### NixOS (bare metal)

```bash
nix run github:nix-community/nixos-anywhere -- \
  --extra-files ~/tmp/<hostname>-extra \
  --flake .#<hostname> root@<installer-ip>
rm -rf ~/tmp/<hostname>-extra
```

After reboot, root SSH stays restricted to `lib.my.deploySshKeys`; log in interactively as `pperanich`.

### Darwin

Plug in an admin YubiKey (or run `--prepare-darwin` first if enrolling from another Mac) and run `bin/install.sh` (or `curl -fsSL https://raw.githubusercontent.com/pperanich/dotfiles/main/bin/install.sh | bash`). The shim installs Xcode Command Line Tools and Determinate Nix automatically when absent:

```bash
./bin/install.sh --host <hostname> --dry-run          # preflight: CLT, Rosetta, Homebrew, SOPS keys, YubiKey, /etc backups
./bin/install.sh --host <hostname> --prepare-darwin   # optional no-YubiKey mode: generate local keys and print 5 public facts
./bin/install.sh --host <hostname>                    # self-enroll via YubiKey (if needed) + bootstrap darwin-rebuild switch
nh darwin switch . -H <hostname>                      # subsequent switches
```

Verify `~/.config/sops-nix/secrets/api_keys/` exists and `~/Library/Logs/SopsNix/stderr` shows no decryption errors. If the installer self-enrolled keys locally, review the diff in `~/dotfiles`, run `nix fmt`, upload `~/.ssh/id_ed25519.pub` to GitHub/Gitea, commit, and push.

## Step 7: Add the `deploy-rs` Node (NixOS or Stationary Darwin)

Add `<hostname>` alphabetically to `nodes` and `expectedNodes` in `modules/flake-parts/deploy.nix` (`checks.deploy-nodes-eval` requires `remoteBuild = true`):

```nix
<hostname> = {
  hostname = "<hostname>.pp-ts"; # or <hostname>.home.arpa once on LAN
  remoteBuild = true;
  profiles.system.path =
    deployPkgs."x86_64-linux".deploy-rs.lib.activate.nixos
      self.nixosConfigurations.<hostname>;
};
```

Use `deployPkgs."aarch64-linux"` for ARM Linux hosts, or `deployPkgs."aarch64-darwin".deploy-rs.lib.activate.darwin self.darwinConfigurations.<hostname>` (with `services.openssh.enable = true; my.remoteDeploy.enable = true;`, `activationTimeout = 600`, and `tempPath = "/private/tmp"` so macOS FSEvents matches the magic-rollback canary path) for stationary Apple Silicon Macs. On macOS hosts whose desktop Home Manager profile installs notarized `.app` bundles (`targets.darwin.copyApps`), also enable **Allow full disk access for remote users** under **System Settings → General → Sharing → Remote Login → (i)**. Deploy from an admin Mac using `.pp-ts` (Nix-launched SSH on macOS cannot resolve `.home.arpa`):

```bash
deploy --hostname <hostname>.pp-ts .#<hostname>
```

## Step 8: Enroll in Headscale

Create a single-use tagged pre-auth key on `pp-router1` (`--user 1` is `pperanich`):

```bash
ssh pperanich@pp-router1.pp-ts
sudo headscale preauthkeys create --user 1 --expiration 1h --tags tag:<tag>
```

Enroll on the new host:

```bash
sudo tailscale-headscale-up --auth-key <key>
```

Pass `--force-reauth` if migrating from another tailnet. For unattended joins, set `my.tailscale.authKeySecret` to a SOPS key holding the pre-auth key. Verify enrollment from the router and admin Mac:

```bash
sudo headscale nodes list          # on pp-router1
ssh pperanich@<hostname>.pp-ts true
```

On macOS, flush negative DNS cache entries if `*.pp-ts` fails immediately after enrollment: `sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder`. Use `tailscale ping` rather than ICMP `ping` for `pp-router1`.

### Choosing and Adding Tags

`modules/services/headscale.nix` defines the base `defaultPolicy` (`tag:admin`, `tag:agent-host`, `tag:mobile`, `tag:dev`, `tag:iot`, `tag:server`, `tag:router`, `tag:nas`), including Rex login-server ports (`:7297`/`:7298`) for `tag:mobile`, while `machines/pp-router1/configuration.nix` appends host-specific rules via `my.headscale.extraAcls` (such as `tag:agent-host` -> `100.64.0.4:7297`).

Check the authoritative live policy in [Headscale ACL Policy](/reference/generated/fleet-inventory/#headscale-acl-policy). To retag an existing node: `sudo headscale nodes tag -i <id> -t tag:<tag>`.

## Checklist

1. `machines/<hostname>/configuration.nix` with `nixpkgs.hostPlatform` set.
2. `<hostname>` added to `expectedHosts` in `modules/flake-parts/hosts.nix`.
3. Host key created and pinned in `lib/ssh-host-keys.nix` (unless `sshd` is off).
4. Recipient and creation rule added in `sops/.sops.yaml`.
5. `sops/machines/<hostname>.yaml` populated with all declared module secrets.
6. Initial install (`nixos-anywhere` or `bin/install.sh`) completed.
7. NixOS (or stationary Darwin with `my.remoteDeploy.enable`): node and `expectedNodes` added in `modules/flake-parts/deploy.nix`.
8. Headscale pre-auth key generated, `tailscale-headscale-up` run, `headscale nodes list` verified.
