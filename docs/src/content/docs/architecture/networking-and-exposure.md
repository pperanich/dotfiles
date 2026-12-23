---
title: Networking and Exposure
description: Three service exposure pathways, split-horizon TLS between pp-router1 and pp-nas1, Cloudflare Tunnel provisioning, and WAN Headscale ingress.
---

Services are exposed through **three** pathways depending on who needs access and which wire protocol is required.

| Pathway                   | Transport                         | Access From                  | DNS                                                                                           | Reverse Proxy                                           | WAN Ports               |
| ------------------------- | --------------------------------- | ---------------------------- | --------------------------------------------------------------------------------------------- | ------------------------------------------------------- | ----------------------- |
| **Private Split-Horizon** | Caddy + LAN / Tailnet             | LAN, Tailnet                 | Unbound `A` (LAN), Headscale `extra_records` `A`+`AAAA` (Tailnet; Cloudflare `AAAA` fallback) | Router Caddy / NAS Caddy                                | None                    |
| **Public Tunnel**         | Cloudflare Tunnel (`cloudflared`) | Internet                     | Cloudflare `CNAME` to tunnel                                                                  | `cloudflared` -> Router Caddy (`:8223`/`:8224`/`:8225`) | None                    |
| **Direct WAN (`:9443`)**  | Caddy TLS + WireGuard             | Internet (Tailscale clients) | Cloudflare gray-cloud DDNS (`hs.prestonperanich.com`)                                         | Router Caddy `:9443` -> Headscale `:8085`               | TCP `9443`, UDP `41641` |

See the [Fleet & Service Inventory](/reference/generated/fleet-inventory/#exposed-services-and-vhosts) for the live list of exposed domains, LAN targets, public DNS/tunnel mappings, and Blackbox probes.

## Traffic Flows

```mermaid
flowchart LR
  LAN["LAN Client\n(Unbound A -> 10.0.0.105 / 10.0.0.1)"]
  Tail["Tailnet Client\n(Headscale extra_records -> 100.64.0.1 / fd7a:115c:a1e0::1)"]
  Net["Public Internet\n(Tunnel CNAME / Gray-Cloud DDNS)"]

  subgraph Router["pp-router1 (10.0.0.1 / 100.64.0.1)"]
    RCaddy["Router Caddy :443\n(LAN + Tailnet IPs)"]
    RCaddyWan["Router Caddy :9443\n(all interfaces)"]
    TunnelCaddy["Router Caddy :8223 / :8224 / :8225\n(127.0.0.1 + CrowdSec)"]
    Cloudflared["cloudflared\n(outbound tunnel)"]
    Headscale["Headscale\n127.0.0.1:8085"]
    RApps["Router Services\n(Vaultwarden, Gitea, Grafana, ...)"]
  end

  subgraph NAS["pp-nas1 (10.0.0.105)"]
    NCaddy["NAS Caddy :443\n(auto_https disable_redirects)"]
    NApps["NAS Services\n(127.0.0.1 loopback,\nopenFirewall = false)"]
  end

  LAN -->|"Direct TLS :443\n(no hairpin)"| NCaddy
  LAN -->|"TLS :443"| RCaddy
  Tail -->|"TLS over tailscale0"| RCaddy
  RCaddy -->|"TLS re-proxy\npp-nas1.home.arpa\nHost: {host}"| NCaddy
  RCaddy -->|"localhost"| RApps
  NCaddy -->|"127.0.0.1\nX-Forwarded-For"| NApps
  Net -->|"Cloudflare Edge"| Cloudflared -->|"127.0.0.1"| TunnelCaddy --> RApps
  Net -->|"TCP :9443 (TS2021)"| RCaddyWan --> Headscale
```

## 1. Private Split-Horizon (LAN and Tailnet)

NAS-hosted services (`jellyfin`, `immich`, `nextcloud`, etc.) and `pp-ms1`'s `hermes` service are reachable under one `*.prestonperanich.com` name with TLS on every wire hop and zero LAN hairpinning through `pp-router1`.

### How DNS Splits by Client Location

| Client                                    | Resolver                                      | Answer                                      | Traffic Path                                                                   |
| ----------------------------------------- | --------------------------------------------- | ------------------------------------------- | ------------------------------------------------------------------------------ |
| LAN device                                | Router Unbound (from DHCP)                    | `A 10.0.0.105` (NAS) or `10.0.0.1` (router) | Direct through switch to NAS or router Caddy `:443`.                           |
| Tailnet device (`acceptDns = true`)       | Headscale `extra_records` (`100.100.100.100`) | `A 100.64.0.1` + `AAAA fd7a:115c:a1e0::1`   | Over `tailscale0` to router Caddy `:443`, then TLS re-proxy to NAS/host Caddy. |
| Tailnet device (without MagicDNS)         | Public DNS (fallback)                         | `AAAA fd7a:115c:a1e0::1`                    | Over `tailscale0` to router Caddy `:443`, then TLS re-proxy to NAS/host Caddy. |
| LAN device using external DNS (`8.8.8.8`) | Public DNS                                    | `AAAA fd7a:115c:a1e0::1`                    | Unreachable from LAN unless on tailnet (public zone has no `A` record).        |

Unbound serves the split-horizon `A` records via `my.router.dns.extraLocalData`. Because Unbound uses transparent local-zone semantics, queries for names with local `A` records return `NODATA` for `AAAA`, keeping IPv6-capable LAN clients from routing via the tailnet ULA. On the tailnet, Headscale serves the same private FQDNs directly via `dns.extra_records` (`A 100.64.0.1` + `AAAA fd7a:115c:a1e0::1`) paired with empty per-FQDN `dns.nameservers.split` routes, keeping resolution immune to upstream DNS rebinding filters and IPv4-only `AI_ADDRCONFIG` quirks while leaving public/tunnel/control-plane records on normal OS DNS.

### Binding, Loopback Isolation, and Proxy Trust

- **Router Caddy (`machines/pp-router1/caddy.nix`)**: `mkVhost` binds `[ routerIp, routerTailscaleIpv4, routerTailscaleIpv6 ]` (`10.0.0.1`, `100.64.0.1`, `fd7a:115c:a1e0::1`) and emits `Strict-Transport-Security`. A separate LAN + tailnet listener on TCP `8444` serves `gitea.prestonperanich.com` exclusively (rewriting upstream `:443` `Location` redirects back to `:8444`) so `tag:dev` nodes and egress-confined `hermes` accounts reach Gitea without reaching any other `:443` vhost. `machines/pp-router1/configuration.nix` sets `net.ipv4.ip_nonlocal_bind = 1` and `net.ipv6.ip_nonlocal_bind = 1` so Caddy and Blocky bind before `tailscale0` comes up. `globalConfig` sets `auto_https disable_redirects` (avoiding `:80` `EADDRINUSE` alongside the wildcard `:9443` listener), `trusted_proxies static 127.0.0.1/32 ::1/128`, and `client_ip_headers Cf-Connecting-Ip X-Forwarded-For` so LAN/tailnet peers cannot spoof forwarded headers.
- **Router-to-host TLS re-proxy (`my.splitHorizonProxy`)**: One entry per service in `machines/pp-router1/caddy.nix` creates the re-proxy vhost, the Unbound, Cloudflare, and Headscale records, and the Blackbox probe. The vhost dials `https://pp-nas1.home.arpa` (or `pp-ms1.home.arpa`) with `tls_server_name ${fqdn}` and `header_up Host {host}`. Caddy >= 2.9 rewrites `Host` to the upstream dial address on HTTPS upstreams, so omitting `header_up Host {host}` causes NAS Caddy to serve empty `200` responses. Dialing `pp-nas1.home.arpa` instead of `${fqdn}` prevents the router from self-looping into its own vhost. Each re-proxy writes a separate `/var/log/caddy/reproxy-${fqdn}.log` so tailnet traffic is not double-counted with `pp-nas1`.
- **NAS Caddy and service confinement (`machines/pp-nas1/configuration.nix`)**: All user-facing HTTP services bind to `127.0.0.1` with `openFirewall = false` (Nextcloud Nginx binds `127.0.0.1:8088`, not port `80`). The NAS firewall opens TCP `443` and `22` on LAN, plus exporter ports `9633`, `9640`, and `9641` restricted to `10.0.0.1`. NAS Caddy sets `auto_https disable_redirects` (so `:80` stays closed; use `https://` explicitly), `trusted_proxies static 127.0.0.1/32 ::1/128 10.0.0.1/32`, `trusted_proxies_strict`, `Strict-Transport-Security`, and `header_up X-Forwarded-For {client_ip}` in `mkLocalProxy`. Backends such as Nextcloud and Home Assistant therefore trust only `127.0.0.1` and `::1` while still receiving the real client IP.

### Certificates and Automated DNS Sync

- **DNS-01 TLS (`modules/services/caddy-dns01.nix`)**: Uses `pkgs.caddy.withPlugins` with `caddy-dns/cloudflare` (`cfut_` tokens) and optional `caddy-crowdsec-bouncer`. Both `pp-router1` and `pp-nas1` obtain independent Let's Encrypt certificates via `cloudflare-api-token`. Blackbox probes verify certs and trigger `CertExpiringSoon` under 14 days remaining.
- **Cloudflare credentials (`modules/services/cloudflare-credentials.nix`)**: `my.cloudflare` renders `/run/secrets/rendered/cloudflare.env` (`CLOUDFLARE_API_TOKEN` and optional `CLOUDFLARE_ACCOUNT_ID`) and restarts registered units (`cf-dns-sync.service`, `cf-tunnel-dns-sync.service`, `caddy.service`).
- **DNS record sync (`modules/services/cloudflare-dns.nix`)**: `cf-dns-sync.service` runs `cf dns sync --prune --apply` on boot/activation and every 12 hours, managing only records tagged `managed-by:cf-dns` (leaving DDNS `hs.prestonperanich.com` untouched). On `pp-router1`, `mkDnsRecords` (router-terminated names in `privateSubdomains`) and `my.splitHorizonProxy` publish `AAAA`-only records pointing to `fd7a:115c:a1e0::1`.

## 2. Public Pathway (Cloudflare Tunnel)

`cloudflared` establishes an outbound connection from `pp-router1` to Cloudflare's edge with no inbound WAN ports.

- **Localhost Caddy listeners (`machines/pp-router1/caddy.nix`, `machines/pp-router1/tunnel-apps.nix`)**: `my.cloudflareTunnel.ingress` in `machines/pp-router1/configuration.nix` routes `prestonperanich.com` / `www.prestonperanich.com` to `http://localhost:8224` and `vault.prestonperanich.com` to `http://localhost:8223`. Both listeners bind `127.0.0.1`, apply CrowdSec (`crowdsec`), and `:8223` explicitly blocks `/admin*` with `403 Forbidden`. Administrative access to Vaultwarden uses the private `vault-admin.prestonperanich.com` vhost on `:443` only. Externally gated services live in `machines/pp-router1/tunnel-apps.nix`, which wires the localhost Caddy listener, tunnel ingress, and declarative Cloudflare Access allowlist (`modules/services/cloudflare-access.nix`, `cf-access-sync.service`) together — currently `share.prestonperanich.com` on `:8225` (read-only `GET`/`HEAD` proxy to `git-pages`, blocking `/.git-pages/*`, gated by the `pages-share-allowlist` sops secret). `cf-tunnel-dns-sync` orders after `cf-access-sync` so the Access gate is reconciled before DNS is published.
- **Boot resilience & DNS sync (`modules/services/cloudflare-tunnel.nix`)**: `cloudflared-tunnel-<uuid>` orders after `blocky.service` with `StartLimitIntervalSec = 0` and `RestartSec = "10s"` so transient boot DNS gaps do not exhaust systemd start limits. `cf-tunnel-dns-sync` runs `cf tunnel sync-dns` on activation and every 12 hours. A changed `credentialsSecret` restarts the tunnel on activation, because `cloudflared` reads it only at startup.

### One-Time Tunnel Provisioning

Because `services.cloudflared` keys systemd units and paths on the tunnel UUID at Nix evaluation time, `machines/pp-router1/cf-tunnel.json` (plaintext `{ tunnelId, tunnelName }`) and `sops/cloudflared-tunnel.json` (sops-encrypted credentials) must be committed before deploying. An assertion blocks builds that still use the nil UUID placeholder.

```bash
nix develop
export CLOUDFLARE_API_TOKEN="your-token"      # Tunnel:Edit + DNS:Edit
export CLOUDFLARE_ACCOUNT_ID="your-account-id"

# Dry run, then apply
cf tunnel sync --name homelab --hostname vault.prestonperanich.com --zone prestonperanich.com
cf tunnel sync --name homelab --hostname vault.prestonperanich.com --zone prestonperanich.com --apply

git add machines/pp-router1/cf-tunnel.json sops/cloudflared-tunnel.json
git commit -m "feat: provision cloudflare tunnel"
deploy --hostname pp-router1.pp-ts .#pp-router1
```

Re-running `cf tunnel sync` is idempotent and safe when adding new tunnel hostnames.

| Situation                               | Outcome                                                                       |
| --------------------------------------- | ----------------------------------------------------------------------------- |
| Tunnel exists, metadata + creds present | Verifies match, updates CNAMEs if needed                                      |
| Tunnel exists, metadata missing         | Reconstructs `cf-tunnel.json` from API                                        |
| Tunnel exists, creds missing            | **Fatal** — tunnel secret cannot be recovered; delete tunnel and re-provision |
| No tunnel, stale metadata + creds       | Pass `--force` to overwrite and re-create                                     |

## 3. Direct WAN (`:9443` for Headscale)

Headscale (`hs.prestonperanich.com:9443`) cannot sit behind Cloudflare Tunnel or orange-cloud proxying because Cloudflare strips Tailscale's `TS2021` `Upgrade: tailscale-control-protocol` handshake. Instead:

- `services.cloudflare-dyndns` updates `hs.prestonperanich.com` with the router's public IPv4 (gray-cloud DNS).
- `machines/pp-router1/configuration.nix` opens WAN TCP `9443` and UDP `41641` (WireGuard direct peer NAT traversal).
- `machines/pp-router1/caddy.nix` defines the `:9443` vhost without `listenAddresses` so it binds all interfaces, proxies to `127.0.0.1:8085` with `flush_interval -1`, and enables `crowdsec`.

## Where Configuration Lives

| Concern                                                                                                                                              | Location                                          |
| ---------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| Router Caddy vhosts (`mkVhost`, `mkProxy`, `:8223`, `:8224`, `:9443`), `my.splitHorizonProxy.services` & `my.cloudflareDns`                          | `machines/pp-router1/caddy.nix`                   |
| Externally gated tunnel apps (`:8225` `share.prestonperanich.com` + Cloudflare Access allowlists)                                                    | `machines/pp-router1/tunnel-apps.nix`             |
| Router `my.cloudflareTunnel.ingress`, `my.router.dns.extraLocalData` and Blackbox targets for router-terminated names, WAN ports, `ip_nonlocal_bind` | `machines/pp-router1/configuration.nix`           |
| NAS Caddy vhosts (`mkLocalProxy`), upload caps, loopback service config, firewall                                                                    | `machines/pp-nas1/configuration.nix`              |
| DNS-01 Caddy, Cloudflare credentials/DNS/Tunnel modules                                                                                              | `modules/services/{caddy-dns01,cloudflare-*}.nix` |

For step-by-step instructions on adding a new router-hosted, NAS split-horizon, or public-tunnel service, see [Adding a Service](/guides/adding-a-service/).
