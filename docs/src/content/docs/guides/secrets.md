---
title: Secrets and Key Management
description: Per-host sops-nix compartments, admin and YubiKey recipients, pp-ml1 vs pp-ms1 key setups, editing, rotation, and recovery.
---

All secrets use `sops-nix` with `age` encryption. There is one file per host and no shared fleet secrets file.

## Layout

| File                                | Holds                                               | Decrypted by                          |
| ----------------------------------- | --------------------------------------------------- | ------------------------------------- |
| `sops/machines/<host>.yaml`         | Host service secrets and `passwords/pperanich` hash | That host, at activation              |
| `sops/users/pperanich-desktop.yaml` | API keys installed by Home Manager on desktop Macs  | Home Manager on physical desktop Macs |
| `sops/cloudflared-tunnel.json`      | Cloudflare Tunnel credential                        | `pp-router1`                          |
| `sops/.sops.yaml`                   | Recipients and creation rules                       | (plaintext)                           |

## Keys and Recipients

| Key                         | Where Private Half Lives                                       | Recipient Of                                                        | Purpose                                                  |
| --------------------------- | -------------------------------------------------------------- | ------------------------------------------------------------------- | -------------------------------------------------------- |
| **Admin age key**           | `~/.config/sops/age/keys.txt` on `pp-ml1`, plus offline backup | Every SOPS file                                                     | Editing secrets, re-encrypting files                     |
| **YubiKeys**                | Two hardware tokens (`&yubikey0-slot1`, `&yubikey1-slot1`)     | Every SOPS file                                                     | Editing from `pp-ms1` or recovering if admin key is lost |
| **User age key (`pp-ms1`)** | `~/.config/sops/age/keys.txt` on `pp-ms1`                      | `sops/users/pperanich-desktop.yaml` (when enrolled in `.sops.yaml`) | Home Manager decryption on `pp-ms1`                      |
| **Host SSH key (per host)** | `/etc/ssh/ssh_host_ed25519_key` on each host                   | Only that host's file (plus tunnel file for `pp-router1`)           | System activation decryption                             |

Host recipients are derived from SSH host public keys via `ssh-to-age`. `sops/.sops.yaml` currently defines host SSH recipients (`&hosts`) for `pp-ml1` (`&pp-ml1-ssh`), `pp-nas1`, `pp-router1`, and `pp-wsl1`. Both `sops/machines/pp-rpi1.yaml` (powered off until re-imaged) and placeholder `sops/machines/pp-ms1.yaml` are encrypted only to `*pperanich-admin`, `*yubikey0-slot1`, and `*yubikey1-slot1` until their host recipients are added (see [Adding a Machine](/guides/adding-a-machine/)).

## How Decryption Works

- **System activation (`modules/system/sops.nix`)**: Hosts decrypt `sops/machines/<networking.hostName>.yaml` using `/etc/ssh/ssh_host_ed25519_key` only (`sops.age.keyFile = null`). `sops.validateSopsFiles = true` turns missing keys into Nix build failures rather than activation failures.
- **Home Manager**: Decrypts `sops/users/pperanich-desktop.yaml` using `~/.config/sops/age/keys.txt`. On `pp-ml1`, that path holds the fleet admin age key. On `pp-ms1`, it holds a per-workstation user age key (for `pperanich-desktop.yaml` only — add its public key to `sops/.sops.yaml` and run `updatekeys` if setting up a fresh workstation), so fleet `sops/machines/*.yaml` edits from `pp-ms1` use a YubiKey:

  ```bash
  export SOPS_AGE_KEY_FILE=~/.config/sops/age/yubikey-identity.txt
  ```

- **macOS specifics (`modules/system/sops.nix`)**: System activation enforces a minimal `PATH` so `hdiutil` is available, and the Home Manager launch agent puts `age-plugin-yubikey` on `PATH`.

## Editing and Adding Secrets

Inside `nix develop` (which exports `SOPS_CONFIG` and defaults `SOPS_AGE_KEY_FILE` to `~/.config/sops/age/keys.txt` unless already overridden):

```bash
# Interactive edit
sops --config sops/.sops.yaml sops/machines/pp-nas1.yaml

# Set one value without touching disk or shell history
printf '%s' "$VALUE" | jq -Rs . | \
  sops --config sops/.sops.yaml set --value-stdin sops/machines/pp-nas1.yaml '["some-key"]'

# Nested mapping (for passwords/pperanich)
printf '%s' "$HASH" | jq -Rs . | \
  sops --config sops/.sops.yaml set --value-stdin sops/machines/pp-nas1.yaml '["passwords"]["pperanich"]'
```

To add a new service secret:

1. Declare it in the owning module (`sops.secrets.<name>`, assertion, and `sops.templates` with `restartUnits` — see [Authoring Modules](/tooling/authoring-modules/) and [Service & System Options](/reference/generated/options-services/)).
2. Add the key to `sops/machines/<host>.yaml` for every host enabling that module.
3. Build or check (`nix flake check --no-build`) to confirm `validateSopsFiles` finds every key.

User-level API keys belong in `sops/users/pperanich-desktop.yaml` and are wired in `modules/shell/api-keys.nix`. Keep servers and WSL out of its recipients.

## Rotating Secrets and Recipients

1. Update the value with `sops set` or `sops`.
2. Deploy (`deploy --hostname <host>.pp-ts .#<host>` or `nh darwin switch . -H <host>`).
3. Ensure `restartUnits` is set on secrets/templates read at startup (see `modules/services/headplane.nix` and `modules/services/radicale.nix`). For DB-seeded admin passwords (Grafana, Nextcloud, Paperless), reset in place as described in [Operating the Fleet](/guides/operating-the-fleet/#resetting-admin-passwords-in-place).

- **Rotate the file data key** without changing recipients: `sops --config sops/.sops.yaml rotate -i <file>`.
- **Apply `.sops.yaml` recipient/rule changes**: `sops --config sops/.sops.yaml updatekeys sops/machines/<host>.yaml` and verify with `grep -n "recipient:" sops/machines/<host>.yaml`.

### Replacing Keys

- **Host key**: Create the new host key -> update `.sops.yaml` and `lib/ssh-host-keys.nix` -> run `updatekeys` on `sops/machines/<host>.yaml` (and `sops/cloudflared-tunnel.json` for `pp-router1`) -> deploy **before** deleting the old host key.
- **Admin key**: Generate `age-keygen -o ~/.config/sops/age/keys-new.txt`, swap `&pperanich-admin` in `.sops.yaml`, run `updatekeys` on every file under `sops/` using the old key or a YubiKey, move `keys-new.txt` to `keys.txt`, back up offline, and `sops rotate -i` every file.
- **Lost admin key**: Plug in either YubiKey inside `nix develop`, export `age-plugin-yubikey --identity > ~/.config/sops/age/yubikey-identity.txt`, set `export SOPS_AGE_KEY_FILE=~/.config/sops/age/yubikey-identity.txt`, and follow "Replacing the admin key" above.

## Traps

- Outside `nix develop`, pass `--config sops/.sops.yaml` explicitly.
- YubiKey decryption/encryption requires `age-plugin-yubikey` on `PATH` (`nix shell nixpkgs#sops nixpkgs#age-plugin-yubikey -c sops ...` outside the dev shell).
- Never let `treefmt` touch encrypted files; keep new SOPS files under the globs excluded in `modules/flake-parts/fmt.nix` (`sops/machines/*.yaml`, `sops/users/*.yaml`, `sops/cloudflared-tunnel.json`).
- New `creation_rules` only affect new files unless you run `sops updatekeys` on existing files.
