---
title: Tailnet and Remote Access
description: Headscale control plane, Headplane UI, tag ACLs, SSH key tiers, and Rex login server topology.
---

Remote access across the fleet uses a self-hosted **Headscale** control plane (`hs.prestonperanich.com:9443`) for WireGuard mesh networking (`*.pp-ts`), tiered SSH keys, and **Rex** HTTP-over-tailnet login servers.

## Headscale Control Plane

Configured via `modules/services/headscale.nix` on `pp-router1`:

- **Public endpoint**: `https://hs.prestonperanich.com:9443` (local daemon `127.0.0.1:8085`, gRPC `127.0.0.1:50443`, Prometheus metrics `127.0.0.1:9095`, SQLite WAL `/var/lib/headscale/db.sqlite`).
- **DERP relays**: Uses Tailscale's public DERP map (`https://controlplane.tailscale.com/derpmap/default`); `server.enabled = false`. `headscale.service` orders after `unbound.service` and `blocky.service` so DERP fetches succeed across deploys.
- **Tailnet addressing**: `100.64.0.0/10` and `fd7a:115c:a1e0::/48` (`sequential`), MagicDNS suffix `pp-ts` (`override_local_dns = false`).
- **Private service DNS (`dns.extra_records`)**: `my.headscale.extraRecords` pushes dual-stack answers (`A 100.64.0.1` + `AAAA fd7a:115c:a1e0::1`) for every private split-horizon FQDN (from `privateSubdomains` in `machines/pp-router1/caddy.nix` and `my.splitHorizonProxy.services`) with matching empty per-FQDN `dns.nameservers.split` routes. Tailscale answers them in memory at `100.100.100.100` (immune to ISP/router DNS rebinding filters and IPv4-only `AI_ADDRCONFIG`) while keeping iOS in scoped Mode A and leaving public/tunnel/control-plane records on local DNS.
- **Pinned router IPs**: `pp-router1` expects `100.64.0.1` and `fd7a:115c:a1e0::1`. On any host with `modules/system/tailscale.nix`, `tailscale-ip-verify` checks the assigned tailnet IPs every 5 minutes and alerts if they drift.

### Why Direct WAN `:9443` Instead of Cloudflare Tunnel

Cloudflare proxy and Cloudflare Tunnel strip Tailscale's `Upgrade: tailscale-control-protocol` (TS2021) handshake. Instead:

- `cloudflare-dyndns` maintains a **gray-cloud** (`proxied = false`, IPv4-only) DNS `A` record for `hs.prestonperanich.com`.
- `pp-router1`'s firewall opens WAN TCP `9443` (Headscale via Caddy wildcard listener + CrowdSec middleware + `flush_interval -1`) and UDP `41641` (WireGuard NAT traversal).
- Internal LAN clients resolve `hs.prestonperanich.com` to `10.0.0.1` via Unbound split-horizon DNS.

### `acceptDns` Split (`modules/system/tailscale.nix`)

| Host Role                                                      | `acceptDns` | How `.pp-ts` & Split-Horizon Resolve                            |
| -------------------------------------------------------------- | ----------- | --------------------------------------------------------------- |
| Roaming Darwin workstations (`pp-ml1`), mobile, NixOS desktops | `true`      | `tailscaled` (`100.100.100.100`) directly (`dns.extra_records`) |
| `pp-router1`, `pp-nas1`, `pp-ms1`, headless LAN hosts          | `false`     | Router Unbound (`A` split-horizon + `pp-ts.` forward zone)      |
| `pp-wd1` (Windows) and `pp-wsl1`                               | `false`     | Same, through Windows: WSL inherits `pp-wd1`'s DNS setting      |

Nix does not manage `pp-wd1`; `bin/wsl-keepalive.ps1` turns its Tailscale DNS off. Leave it off: `tag:dev` cannot reach `pp-router1` on `:443`, so the tailnet answers for private services would time out on both hosts and stop their Gitea runners.

## Headplane Admin UI

`modules/services/headplane.nix` runs Headplane on `127.0.0.1:3002`, reverse-proxied at `https://headplane.prestonperanich.com/admin` (`/` redirects `302` to `/admin`).

- Runs in **read-only policy mode** (`integration.proc.enabled = false`); ACLs are managed declaratively in Nix.
- Requires a Headscale API key (90-day expiry) stored in Bitwarden (`Headplane API key: pp-router1`). Renew before expiry on `pp-router1`:

```bash
ssh root@pp-router1.pp-ts 'headscale apikeys create --expiration 90d'
```

## Tag Taxonomy and Zero-Trust ACLs

All 8 tags (`tag:admin`, `tag:agent-host`, `tag:router`, `tag:nas`, `tag:server`, `tag:iot`, `tag:mobile`, `tag:dev`) are owned by `group:admin = [ "pperanich@" ]`. See the full live rule table in [Headscale ACL Policy](/reference/generated/fleet-inventory/#headscale-acl-policy).

Key access boundaries:

- **`tag:admin`** (`pp-ml1`): Full `*:*` reachability across all hosts and ports.
- **`tag:agent-host`** (`pp-ms1`): Outbound SSH (`22`) to `tag:router`, `tag:nas`, `tag:dev` (for `deploy-rs` and `rex -S ssh://`), HTTPS (`443`) to `tag:router`/`tag:nas`, DNS (`53`) to `tag:router`, and TCP `7297` to `100.64.0.4` (`extraAcls` for `hermes` only) — never admitted to keyless `pperanich` Rex on other hosts.
- **`tag:mobile`**: Can reach HTTPS (`443`) and Rex (`7297`/`7298`) on admin, agent-host, router, NAS, and dev hosts, plus DNS (`53`) on the router — **no SSH port 22**.
- **`tag:dev`** (`pp-wsl1`, `pp-wd1`): Only DNS (`53`) and the Gitea-only listener (`8444`) on `pp-router1`, plus TCP `8181` and `9095` on `pp-nas1`.
- **`tag:router` -> `tag:nas` / `tag:agent-host`**: TCP `22` (Borg on NAS) and `443` (Caddy TLS re-proxy to `pp-nas1` and `pp-ms1`).

:::note[Router `tailscale0` Firewall]
On `pp-router1`, `tailscale0` is **not** in `networking.firewall.trustedInterfaces`. Only TCP `22`, `443`, `7297` and UDP/TCP `53` are accepted on `tailscale0`. Standard ICMP `ping` times out by design — verify connectivity with `tailscale ping <host>` instead.
:::

## SSH Key Tiers

Managed in `lib/default.nix` and `lib/ssh-host-keys.nix`:

| Tier             | Nix Definition                                                      | Used For                                                                                                                                                                |
| ---------------- | ------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| User login keys  | `lib.my.sshKeys` (`pp-ml1`, `pp-ms1`)                               | `users.users.pperanich.openssh.authorizedKeys.keys` across hosts (never add untrusted VM/WSL keys)                                                                      |
| Deploy root keys | `lib.my.deploySshKeys` (`pp-ml1`, `pp-ms1`)                         | `users.users.root.openssh.authorizedKeys.keys` for `deploy-rs` on NixOS and `my.remoteDeploy.enable` Darwin hosts ([ADR 0008](/decisions/0008-deploys-log-in-as-root/)) |
| Pinned host keys | `lib.my.sshHostKeys` (`pp-ms1`, `pp-nas1`, `pp-router1`, `pp-wsl1`) | Populates `programs.ssh.knownHosts` via `lib.my.mkKnownHosts` for `<host>`, `<host>.home.arpa`, `<host>.pp-ts` (plus `gitea.prestonperanich.com`)                       |

## Rex Login Server Topology

`modules/shell/rex.nix` runs `rex` login servers directly inside WireGuard (`tailnet://:<port>`, default `7297`) after `tailscale wait`, authenticating peers by Tailscale node tag (`principals`) instead of `tailscale serve` (Headscale 0.28 lacks `tailscale cert`).

| Host                | Endpoint                       | Principals / Auth                                                                             | Notes                                                                          |
| ------------------- | ------------------------------ | --------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| `pp-router1`        | `http://pp-router1.pp-ts:7297` | `tag:admin`, `tag:mobile`                                                                     | Fallback `ssh://pp-router1.pp-ts`                                              |
| `pp-nas1`           | `http://pp-nas1.pp-ts:7297`    | `tag:admin`, `tag:mobile`                                                                     | Fallback `ssh://pp-nas1.pp-ts`                                                 |
| `pp-wsl1`           | `http://pp-wsl1.pp-ts:7297`    | `pperanich`: `tag:admin`, `tag:mobile`; `hermes`: `tag:agent-host`, `tag:admin`, `tag:mobile` | Isolated Linux worker account (`pp-wsl1-hermes` in `init.lua`)                 |
| `pp-wd1`            | `http://pp-wd1.pp-ts:7298`     | Windows host                                                                                  | Port `7298` avoids collision with `pp-wsl1:7297` under WSL mirrored networking |
| `pp-ms1`            | `ssh://pp-ms1.pp-ts`           | Key-only `sshd` (`AllowUsers pperanich root`; `root` via `deploySshKeys`)                     | No Darwin login server                                                         |
| `pp-ms1` (`hermes`) | `http://pp-ms1.pp-ts:7298`     | Tailscale WhoIs (`tag:admin`, `tag:mobile` via Headscale ACL)                                 | Dedicated `org.nixos.hermes-rex` daemon (`pp-ms1-hermes` in `init.lua`)        |
| `pp-ml1`            | —                              | `sshd` disabled                                                                               | Awaits Headscale `0.30.0` (`tailscale cert` + `tailscale serve`)               |

Client configuration is Stow-managed in `home/.config/rex/init.lua` (which binds `cmd+shift+k` to `rex_project_picker`). The host shortcuts above live in `home-profiles/pperanich/rex-hosts.lua`, which only that profile links to `~/.config/rex/hosts.lua`, so a home profile that leaves it out declares no hosts. `homeManager.rex` sets `programs.rex.sshGuard = false` and runs `rex skill setup --session-naming=false` on activation.
