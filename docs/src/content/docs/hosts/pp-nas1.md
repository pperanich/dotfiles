---
title: pp-nas1
description: ZFS-mirrored NixOS NAS hosting split-horizon media, document, cloud, and AI coordinator services with nftables container isolation.
---

`pp-nas1` is the primary storage and application server (`10.0.0.105` on `main` VLAN 10, `pp-nas1.home.arpa`, `pp-nas1.pp-ts`). Every user-facing service binds to `127.0.0.1` behind a local Caddy proxy.

## Hardware and ZFS Layout

Defined in `machines/pp-nas1/{configuration.nix,disko.nix,facter.json}`:

- **Hardware**: `x86_64-linux` BeeLink MeMini, dual Intel `igc` NICs (`enp1s0` and `enp2s0` bridged into `br0` with DHCP reservation `10.0.0.105`), unused `iwlwifi`, two `WD_BLACK SN7100 2TB` NVMe drives.
- **Boot & Pool**: Mirrored `1G` ESPs `/boot` and `/boot2` (`boot.loader.grub.zfsSupport = false` to skip uncached ZFS GRUB builds) and ZFS mirror `rpool` (`compression = zstd`, `atime = off`, `xattr = sa`, `acltype = posixacl`, `normalization = formD`).

| Dataset              | Mountpoint                | Quota / Reservation / Tuning              |
| -------------------- | ------------------------- | ----------------------------------------- |
| `rpool/root/nixos`   | `/` (`canmount = noauto`) | `50G` quota                               |
| `rpool/nix`          | `/nix`                    | `250G` quota                              |
| `rpool/var`          | `/var`                    | `100G` quota                              |
| `rpool/home`         | `/home`                   | —                                         |
| `rpool/tank`         | `/tank`                   | `1500G` reservation                       |
| `rpool/tank/appdata` | `/tank/appdata`           | Service state directories                 |
| `rpool/tank/backups` | `/tank/backups`           | `recordsize = 1M` (Borg + Postgres dumps) |

:::note[Dual-Port Bridge (`br0`)]
`bridges.br0.interfaces = [ "enp1s0" "enp2s0" ]` puts anything plugged into `enp2s0` directly onto VLAN 10 (`main`). See [Backlog](/reference/backlog/).
:::

## Snapshots, PostgreSQL Dumps, and Backups

- **Sanoid** (`services.zfs.autoSnapshot.enable = false`):
  - `appdata`: `24` hourly / `30` daily / `6` monthly.
  - `bulk` (`rpool/tank`, `rpool/tank/backups`): `0` hourly / `14` daily / `3` monthly.
  - `home`: `24` hourly / `14` daily / `3` monthly.
- **PostgreSQL (`01:15`)**: `services.postgresqlBackup` runs `backupAll = true` compressed with `zstd` into `/tank/backups/postgres`.
- **Borg Server (`borgServer`)**: Hosts append-only `borgbackup-repo-pp-router1` at `/tank/backups/borg/pp-router1` (`RequiresMountsFor`).
- **Offsite Restic (`04:00` + 45m jitter)**: Checks `/tank/backups/postgres/all.sql.*` freshness (`maxAgeHours = 26`), takes atomic ZFS snapshots of `rpool/tank`, `rpool/tank/appdata`, `rpool/tank/backups`, `rpool/var`, and `rpool/home` via `restic-gdrive-zfs-snapshot.service` (`StopWhenUnneeded = true`), excludes regenerable caches (`/tank/appdata/immich/{thumbs,encoded-video}`, `/tank/media/{movies,tv}`, `.cache`), and pings Healthchecks.io.

## Split-Horizon Caddy and Firewall

- **Firewall (`nftables`)**: Opens TCP `443` on LAN (`:80` stays closed because Nextcloud's nginx binds loopback `:80` and `auto_https disable_redirects` is enabled). Exporter ports `9633` (`smartctl`), `9640` (`node`), and `9641` (`caddy`) are restricted strictly to `ip saddr 10.0.0.1`.
- **Trusted proxies**: `trusted_proxies static 127.0.0.1/32 ::1/128 10.0.0.1/32` with `trusted_proxies_strict` and `header_up X-Forwarded-For {client_ip}`. Loopback backends trust only `127.0.0.1`/`::1` while still seeing real client IPs from both direct LAN requests and `pp-router1` tailnet re-proxying.

## Docker and `container-isolation`

Docker runs with `autoPrune.enable = true`, `log-driver = "local"`, and public DNS `[ "1.1.1.1" "1.0.0.1" ]` (because containers are blocked from querying `10.0.0.1`).

`networking.nftables.tables.container-isolation` (`inet` family) enforces:

- **Forward drops**: Blocks `docker0`, `br-*`, and `podman*` interfaces from reaching IPv4 `private4` (`10.0.0.0/8`, `100.64.0.0/10`, `169.254.0.0/16`, `172.16.0.0/12`, `192.168.0.0/16`) and IPv6 `private6` (`::1/128`, `::ffff:0:0/96`, `fc00::/7`, `fd7a:115c:a1e0::/48`, `fe80::/10`, `ff00::/8`).
- **Host input drop**: Drops `ct state new` traffic from container bridges to the NAS host.

## Hosted Services and Telemetry

Every application below is reverse-proxied at `https://<subdomain>.prestonperanich.com`:

| Subdomain        | Backend (`127.0.0.1`)        | Data / Notes                                                             |
| ---------------- | ---------------------------- | ------------------------------------------------------------------------ |
| `immich`         | Immich (`:2283`)             | `/tank/appdata/immich`; HW transcoding enabled, ML off; `50G` cap        |
| `nextcloud`      | Nextcloud (`:8088`)          | `/tank/appdata/nextcloud`; `nextcloud35` + PostgreSQL + Redis; `16G` cap |
| `opencloud`      | OpenCloud (`:9200`)          | `/tank/appdata/opencloud`; `16G` cap; occupies ports `9100-9199`         |
| `dav`            | Radicale (`:5232`)           | `/tank/appdata/radicale`; Caddy `basic_auth` + `X-Remote-User`           |
| `scan`           | `scanservjs` (`:8080`)       | Canon TR4500 (`10.0.20.50/eSCL`) -> `/tank/scans`; Caddy `basic_auth`    |
| `paperless`      | Paperless (`:28981`)         | `/tank/appdata/paperless`; consumes `/tank/scans/paperless`; `1G` cap    |
| `docuseal`       | DocuSeal (`:3000`)           | `DynamicUser`, `LoadCredential`; `1G` cap                                |
| `hass`           | Home Assistant (`:8123`)     | `/tank/appdata/hass`; reaches IoT VLAN via `main -> iot`                 |
| `jellyfin`       | Jellyfin (`:8096`)           | `/tank/media/{movies,tv}`; VAAPI `/dev/dri/renderD128`                   |
| `navidrome`      | Navidrome (`:4533`)          | `/tank/media/music`                                                      |
| `audiobookshelf` | Audiobookshelf (`:8000`)     | `/tank/media/{audiobooks,podcasts}`; `10G` cap                           |
| `hermes`         | Hermes Coordinator (`:9480`) | Connects to `hermes-worker@100.64.0.4:7297`                              |
| `openclaw`       | OpenClaw (`:18789`)          | Connects to `openclaw-worker@100.64.0.4:7297`                            |

Additional host units:

- **`webosDevmodeRenew`**: Weekly timer renewing LG webOS Dev Mode on `pp-tv1`.
- **`feedmeOps`** (private `inputs.feed-me`): GlitchTip + Prometheus/Loki/Grafana + Alertmanager + Cloudflare Tunnel under `/tank/appdata/feedme` (backups in `/tank/backups/feedme-glitchtip`).
- **Telemetry shipping**: `logShipping` (Alloy -> `http://10.0.0.1:3100`) ships 21 core/database units plus `feedmeOps.systemdUnits`; `caddyLogShipping` (`retryForever = true`) classifies client networks; `nodeMetrics` listens on `:9640` (avoiding OpenCloud's `9100-9199` range) and `smartMonitoring` on `:9633`.

See [Homelab Apps](/services/homelab-apps/) and [AI Agents](/services/ai-agents/) for app-level operational runbooks.

Deploy from an admin workstation over the tailnet:

```bash
deploy --hostname pp-nas1.pp-ts .#pp-nas1
```
