---
title: Backlog
description: Open engineering tasks, security hardening items, deferred features, and code-health cleanup tracked across the fleet.
---

Open work across the repository. Remove items when complete, and record dropped proposals in [Decisions](/decisions/).

## Now

- Delete `~/.config/sops/age/keys-old.txt` on the admin workstation once nothing needs old git history decrypted (`age10djyw…` is no longer a recipient in any current file).

## Inputs and Builds

- **UniFi MongoDB**: Pinned to `7.0.43` (`inputs.nixpkgs-mongodb`, matching the router build) because nixpkgs' MongoDB is unfree, uncached, and compiles for hours on the N150. Move to binary `mongodb-ce` once UniFi 10.x's supported MongoDB range is confirmed (MongoDB 8.0/8.2 warn about Linux 6.19 to 7.0.13 while the router runs 6.18). Take a UniFi backup before the database major upgrade.
- **CI input updates**: Add a weekly `bin/update-inputs.sh` pull request posting `bin/build-report.sh` output; add a private cache only if heavy unfree-free builds persist (closures include unfree packages, so a public cache is out).

## Security

- Rotate the 16 values in `feed-me`'s `.env.sops` (readable by the retired shared SSH key).
- Per-person logins for apps that lack them: Homepage and ntopng have none, scanservjs and Radicale share one `basic_auth` hash, and the Vaultwarden admin page has only its token. Kanidm was tried and withdrawn ([decision 0002](/decisions/0002-kanidm-identity-provider/)).
- Mail: tighten SPF from `~all` and DMARC from `p=none` once Resend delivery is confirmed.
- Homepage: replace `allowedHosts = "*"` in `machines/pp-router1/homepage.nix` with real host names.
- Review `enp2s0` on `pp-nas1`'s `br0` bridge (`machines/pp-nas1/configuration.nix`): anything plugged into `enp2s0` joins the main LAN; remove `enp2s0` from `br0` unless a downstream device still needs it.
- Decide whether hosts get distinct sudo passwords ([decision 0006](/decisions/0006-credentials-left-unrotated/) keeps the current one).
- Move `permittedInsecurePackages` out of `modules/system/base.nix` into the owning module or machine (design rules 1 and 3 in [Authoring Modules](/tooling/authoring-modules/)).

## Larger Pieces

- **NAS disk encryption**: Starts from local branch `nas-zfs-encryption`. Fix its migration script so it does not leave the space reservation dropped with a partial copy if the baseline copy fails, and rehearse on a throwaway pool first.
- **`pp-rpi1` bring-up**: Re-image `pp-rpi1`, add its deploy node to `modules/flake-parts/deploy.nix`, and decide where its closures build.
- **Rex on `pp-ml1` over the tailnet**: Revisit when Headscale 0.30.0 lands `tailscale cert` and HTTPS `tailscale serve` ([juanfont/headscale#3554](https://github.com/juanfont/headscale/pull/3554)), which the Rex Mac app's built-in Tailscale requires. Requires `dns.base_domain` to become a public domain (renaming `<host>.pp-ts`) and a DNS-01 provider (Cloudflare is built in). Linux hosts keep their `tailnet://` listener because `Serve` cannot identify tagged callers.
- **`git-token-broker` and `hermes-rex-cockpit` integration**: Emit OSC 7501 `blocked` status (carrying the `review_url`) from `git-broker exec` while waiting on human approval so `Rex.app`, the Hermes cockpit, and Kanban surface pending push/PR leases automatically without breaking UID `502` / `451` self-approval isolation; add optional read-only `auto_approve_read` for allowlisted repos and export `GIT_BROKER_GITEA_PROXY_URL`; add read-only `GET /v1/requests` on `request.sock` for cockpit links; expand `pp-ms1` `allowedRepos` (`ferro`, `fuji-recipe-lab`, `passage`, `hermes-wiki`, `hermes-rex-cockpit`), enroll `git-broker/*` SOPS keys, flip `my.gitTokenBroker.enable = true`, and decide whether `pp-wsl1` gets a `nixos.gitTokenBroker` module (reusing `peercred_linux.go`).

## Code Health

Departures from the design rules in [Authoring Modules](/tooling/authoring-modules/), to fix when next touched:

- `modules/flake-parts/hosts.nix` sets `networking.hostId = "8425e349"` (the NAS pool's ID) as the default for every NixOS host; move it to `machines/pp-nas1/configuration.nix` before adding a second ZFS host.
- Remove dead transition options: `allowUnauthenticated` in `modules/services/scanservjs.nix` and `deploySshPrivateKey` in `modules/users/pperanich.nix`.
- Consolidate `my.pperanich.desktop` and `my.desktop.enable` overlap.
- Eliminate ~22 cross-module `config.my.x or false` probes (`sops.nix`, `tailscale.nix`, `observability.nix`, `borg-client.nix`, `sqlite-snapshot.nix`, `router/dns.nix`, `router/core.nix`, `flake-parts/{deploy,docs}.nix`).
- Move programs over ~30 lines out of Nix strings into `pkgs/` or `bin/` (`kea-unbound-sync` in `router/ddns.nix`, ProtonVPN verify scripts, netdev drop converter in `observability.nix`, Stow activation in `base.nix`).
- Remove host names from shared modules (`lib/default.nix`, `services/headscale.nix`, `system/tailscale.nix`).
- Deduplicate repeated literals (`10.0.0.1` across NAS/router, public domain in `observability.nix` and `pp-wsl1` vs `lib.my.homelab`, and `10.0.0.0/8` / `100.64.0.0/10` in four places).
- Automate per-service registration for router DNS subdomain lists (`caddy.nix`), Blackbox probe lists, and NAS `logShipping.keepUnits`.
- Replace raw Unbound record string splitting in `modules/router/dns.nix` (`extraLocalData`) with structured records.
- Prune unused files (`pkgs/dmg-app.nix`, `bin/kproc.sh`, `bin/sunshine-ufw.sh`, `bin/install-gnome-term-profile.sh`).
- Split large modules (`observability.nix` ~1,360 lines, `protonvpn.nix` ~790 lines, `firewall.nix` ~670 lines).

## Tooling

- **`pp-wsl1` keepalive**: `pp-wsl1` goes offline when `pp-wd1` sleeps or nobody is signed in; run `bin/wsl-keepalive.ps1` elevated on `pp-wd1` if needed.
- **Headplane API key renewal**: Renew before `2027-02-14` (`ssh -t pperanich@pp-router1.pp-ts 'sudo headscale apikeys create --expiration 90d'`) and update Bitwarden (`Headplane API key: pp-router1`).
- **Headless dotfiles**: Link core CLI dotfiles from the Nix store instead of stowing all of `home/`.
- **On-demand API keys**: Load keys on demand (`with-keys` helper) instead of exporting all keys in every shell, and discover keys from SOPS rather than a static list.
- **`cf` fallback**: Fall back to the sops-held token when `CLOUDFLARE_API_TOKEN` is unset.
- **Per-machine SSH signing**: Publish per-machine SSH keys to GitHub and Gitea from `lib.my.sshKeys` and generate an `allowed_signers` file.
