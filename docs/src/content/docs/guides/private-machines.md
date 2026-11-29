---
title: Private Machines and Templates
description: Consuming this public flake from a downstream private repository via #private and #dendritic templates while preserving public evaluation.
---

This repository is public and ships two flake templates (`dendritic` as default, and `private`), so it must never declare a private flake input that breaks public evaluation. See [the dendritic private-repo notes](https://gitea.prestonperanich.com/pperanich/dotfiles/src/branch/main/templates/dendritic/docs/private-repo.md) and verify isolation on committed `HEAD` with `bin/check-private-input.sh <input> <host>`.

Initialize a standalone private flake consuming this repository as `upstream` (or scaffold interactively with `bin/install.sh`):

```bash
nix flake init -t github:pperanich/dotfiles#private
```

## The Private Flake

```nix
# nix-private/flake.nix
{
  description = "Private machines";

  inputs.upstream.url = "github:pperanich/dotfiles";

  outputs =
    inputs@{ upstream, ... }:
    upstream.inputs.flake-parts.lib.mkFlake {
      inputs = upstream.inputs // inputs;
    } (upstream.inputs.import-tree ./modules);
}
```

Upstream's `modules/flake-parts/hosts.nix` discovers `machines/<host>/configuration.nix` using `nixpkgs.hostPlatform` and passes the merged module tree and `lib.my` as `specialArgs`. The `#private` template uses one direct input by default and ships an optional `deploy-rs` module (`templates/private/optional/deploy-rs/`) that keeps activation packages on upstream's `nixpkgs`. See the [private template setup guide](https://gitea.prestonperanich.com/pperanich/dotfiles/src/branch/main/templates/private/README.md) and [private deploy-rs guide](https://gitea.prestonperanich.com/pperanich/dotfiles/src/branch/main/templates/private/optional/deploy-rs/README.md).

## Pass Your Own `self`

Pass `inputs = upstream.inputs // inputs;` — never `upstream.inputs // { self = upstream; }`. `hosts.nix` resolves `machines/` relative to `self`, so overriding `self` with `upstream` would build this public repo's machines instead of the private repo's machines.

## Secrets Contract

Private flakes own their own `sops/secrets.yaml` encrypted to their admin key and each host's SSH-derived age key (`ssh-to-age`).

| Setting                   | Purpose                                                  |
| ------------------------- | -------------------------------------------------------- |
| `sops.defaultSopsFile`    | Override upstream's `sops/machines/<host>.yaml` path     |
| `sops.age.keyFile = null` | Inherited from upstream: decrypt with SSH host key alone |
| `sops.age.sshKeyPaths`    | Inherited from upstream: `/etc/ssh/ssh_host_ed25519_key` |

`modules/system/sops.nix` sets `defaultSopsFile`, `validateSopsFiles`, and `age.keyFile` on NixOS and Darwin using `lib.mkOverride 900` so plain assignments in a private machine win cleanly without `has conflicting definition values` errors. Home Manager's `sops` defaults use `lib.mkDefault`.

`validateSopsFiles = true` catches missing keys at Nix build time:

```text
sops-install-secrets: manifest is not valid: secret passwords/example in
/nix/store/…-secrets.yaml is not valid: the key 'passwords' cannot be found
```

The `#private` template includes an optional local `apiKeys` module that discovers keys under `api_keys` dynamically instead of reusing upstream's static provider list. On macOS, enable Remote Login and create `/etc/ssh/ssh_host_ed25519_key` before first activation; Home Manager decrypts with `~/.ssh/id_ed25519` (add its recipient alongside each host's key).

## User Module and Overlays

`modules/users/pperanich.nix` hardcodes this fleet's user and `lib.my.sshKeys`. A private repo defines its own `modules/users/<user>.nix` and composes upstream `homeManager` modules in `home-profiles/<user>/`. Always pass `extraSpecialArgs = { inherit pkgs; ... }` into `home-manager` so home modules receive upstream's overlaid packages (such as `sops-install-secrets`).

## Trade-Offs and Switching

Private hosts are unknown to this repository: they have no entries in `lib/ssh-host-keys.nix`, `sops/.sops.yaml`, `deploy.nix`, or Borg unless configured in the private flake. They can still import `modules.nixos.tailscale` (or `modules.darwin.tailscale`) and enroll with a Headscale pre-auth key as described in [Adding a Machine](/guides/adding-a-machine/).

```bash
cd ~/nix-private && nix develop
nh os switch .              # or: sudo nixos-rebuild switch --flake .#<host>
nh darwin switch .          # or: darwin-rebuild switch --flake .#<host>
```

After first activation, `NH_OS_FLAKE` / `NH_DARWIN_FLAKE` and `lib/repo.nix` point `nh` and Stow at the private checkout automatically.
