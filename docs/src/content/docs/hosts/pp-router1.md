---
title: pp-router1
description: Primary x86_64 NixOS router, DNS/DHCP/IDS appliance, Caddy reverse proxy, Headscale control plane, observability hub, and CUPS AirPrint broker.
---

`pp-router1` is the core network appliance (`10.0.0.1` on LAN, `100.64.0.1` / `fd7a:115c:a1e0::1` on the tailnet), combining routing, DNS/DHCP/IDS, public/internal reverse proxying, Headscale, self-hosted core infrastructure, and fleet observability.

## Hardware and OS Baseline

Defined in `machines/pp-router1/{configuration.nix,disko.nix,facter.json}`:

- **Platform & NICs**: `x86_64-linux` Intel N150 (`igc` 2.5G WAN/LAN ports, dual-port Intel `i40e` 10G SFP+, unused `mt7915e` Wi-Fi).
- **Disk (`disko.nix`)**: GPT on `/dev/disk/by-id/nvme-ORICO_RN006218` (`1M` BIOS boot `EF02`, `500M` vfat `/boot`, `ext4` `/`), GRUB installed with `efiInstallAsRemovable = true`.
- **Serial console**: `console=tty0 console=ttyS0,115200n8` with `serial-getty@ttyS0` enabled.
- **Sysctl tuning**: `fq` qdisc + `tcp_congestion_control = "bbr"`, `tcp_slow_start_after_idle = 0`, and `ip_nonlocal_bind = 1` (IPv4/IPv6) so Caddy and Blocky bind tailnet IPs before `tailscaled` finishes starting.

### 10G Trunk (`i40e`) Reliability

Intel `i40e` defaults to 512 RX descriptors and drops bursts on the 10G trunk (`enp1s0f1np1`, PCI `0000:01:00.1`):

- **`10-i40e.link` + `i40e-rx-ring.service`**: Sets `RxBufferSize = 4096` whenever `i40e` attaches or rebinds, and enforces `rx 4096` idempotently on live deploys.
- **`trunk-link-watchdog.service`**: Polls `/sys/class/net/enp1s0f1np1/carrier` every 5 seconds. At `30s` link-down it bounces `ip link set down/up`; at `>=90s` link-down it unbinds and rebinds PCI `0000:01:00.1` on `/sys/bus/pci/drivers/i40e/`.

## Routing, DNS, IDS, and UniFi

| Subsystem         | Module / Config                         | Ports & Details                                                                                                                                    |
| ----------------- | --------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| WAN & LAN bridges | `modules/router/{interfaces,vlans}.nix` | WAN `enp4s0` (DHCP + IPv6 PD); `br-lan` trunk (`enp1s0f0np0`, `enp1s0f1np1`, `enp2s0`) feeding `br-main` (10), `br-iot` (20), `br-guest` (30)      |
| DNS & DDNS        | `modules/router/{blocky,dns,ddns}.nix`  | Blocky (`:53`, HTTP/metrics `:4000`) -> Unbound (`127.0.0.1:5335` DoT); Kea DHCPv4 + `kea-unbound-sync` (`home.arpa.`)                             |
| IDS & traffic     | `modules/router/{ids,monitoring}.nix`   | CrowdSec LAPI (`:8089`), metrics (`:6060`), Caddy bouncer (`:60601`); `ntopng` (`127.0.0.1:3000`)                                                  |
| UniFi controller  | `modules/router/unifi.nix`              | Web `:8443`, inform `:8080`, STUN `3478/udp`, discovery `10001/udp`, speedtest `6789/tcp`; uses pinned `inputs.nixpkgs-mongodb` (MongoDB `7.0.43`) |
| DDNS (`hs`)       | `cloudflare-dyndns`                     | Updates gray-cloud `A` record for `hs.prestonperanich.com` every 5 minutes, from its timer only                                                    |

See [Router Module](/services/router/) for sub-module details and [Router Options](/reference/generated/options-router/) for all `my.router.*` options.

## Reverse Proxy, Tunnel, and Tailnet Control

Configured in `machines/pp-router1/{caddy.nix,configuration.nix}`:

- **Internal Caddy (`:443`)**: Listens on `10.0.0.1`, `100.64.0.1`, and `fd7a:115c:a1e0::1` with `auto_https disable_redirects` (port 80 stays closed) and DNS-01 TLS via `my.caddyDns01`. Re-proxies the services on `pp-nas1` and `pp-ms1` via `my.splitHorizonProxy` (`https://<host>.home.arpa` with `header_up Host {host}` + `tls_server_name`) and serves router-hosted vhosts (`personal-site`, `home`, `grafana`, `ntopng`, `vault`, `vault-admin`, `gitea`, `pages`, `headplane`, `unifi`, and `sunshine` on `pp-wd1.home.arpa:47990` with injected Basic Auth).
- **Cloudflare DNS**: `my.cloudflareDns` declares 22 `AAAA` records (`fd7a:115c:a1e0::1`) plus 3 mail `TXT` records (SPF, DMARC, Resend DKIM).
- **Cloudflare Tunnel (`homelab`)**: Exposes loopback listeners `http://:8224` (`prestonperanich.com`, `www`) and `http://:8223` (`vault.prestonperanich.com`, returning `403` on `/admin*`) with CrowdSec middleware.
- **Headscale & Headplane**: Headscale (`:8085`) exposed publicly via Caddy wildcard `https://hs.prestonperanich.com:9443`; Headplane UI at `https://headplane.prestonperanich.com/admin` (`127.0.0.1:3002`).

See [Networking and Exposure](/architecture/networking-and-exposure/) and [Exposed Services and Vhosts](/reference/generated/fleet-inventory/#exposed-services-and-vhosts).

## Hosted Infrastructure Services

| Service       | Listen Address                     | Purpose & Key Notes                                                                                                                                                             |
| ------------- | ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Vaultwarden   | `127.0.0.1:8222`                   | Password manager (`SIGNUPS_ALLOWED = false`); `/admin` blocked on public tunnel                                                                                                 |
| Gitea         | `127.0.0.1:3001`                   | Self-hosted Git + LFS (`5G` body cap) + Actions                                                                                                                                 |
| `git-pages`   | `127.0.0.1:3020`                   | Static sites at `pages.prestonperanich.com/<repo>/` (metrics `:3022`)                                                                                                           |
| Stalwart      | `127.0.0.1:25`                     | Local SMTP relay forwarding via Resend (`smtp.resend.com:587`)                                                                                                                  |
| Homepage      | `127.0.0.1:8082`                   | Homelab landing page (`machines/pp-router1/homepage.nix`, 23 entries)                                                                                                           |
| Observability | `:9090`, `:3100`, `:3010`, `:9093` | Prometheus (14d), Loki (`10.0.0.1:3100`, 168h, accepts `10.0.0.105`), Grafana (9 dashboards), Alertmanager, Blackbox, `unpoller`, `dropMonitor`, Healthchecks.io deadman switch |

## CUPS AirPrint Broker

`machines/pp-router1/printing.nix` bridges the Canon TR4500 printer on the IoT VLAN (`10.0.20.50`) onto `br-main` for macOS and iOS clients:

- `cups` binds `localhost:631` and `10.0.0.1:631` (`FreeBind = true` on `cups.socket` avoids boot races against `br-main`).
- `cups-browsed` discovers the printer via local Avahi (`BrowseDNSSDSubTypes _print,_universal`, excluding `pp-router1` itself to prevent loops) and forces `printer-is-shared=true` in `postStart` so Apple devices auto-configure IPP Everywhere without drivers.

## Backups and Deployment

- **SQLite snapshots**: The service modules register the `gitea`, `grafana`, `headscale`, and `vaultwarden` databases in `my.backup.sqliteDatabases`; each backup run first snapshots them into `/var/backups/sqlite` and excludes the live files.
- **Borg (`02:00`)**: Pushes to `ssh://borg@pp-nas1.home.arpa/tank/backups/borg/pp-router1`.
- **Restic to Google Drive (`04:00`)**: Pushes the same paths offsite and pings Healthchecks.io. See [Backups and Recovery](/guides/backups-and-recovery/).

Deploy from an admin workstation over the tailnet:

```bash
deploy --hostname pp-router1.pp-ts .#pp-router1
```
