---
title: Router Module
description: Declarative NixOS router framework covering VLANs, nftables firewall, Kea DHCP, Blocky + Unbound DNS, DDNS, SQM, CrowdSec IDS, mDNS/SSDP, CUPS AirPrint, and UniFi.
---

`modules/router/` provides a complete NixOS router stack imported via `modules.nixos.router`. Every `my.router.*` option is documented automatically in [Router Options](/reference/generated/options-router/), and live segment/reservation values are listed in [VLAN Segments & DHCP Reservations](/reference/generated/fleet-inventory/#vlan-segments-and-dhcp-reservations).

## Architecture

```mermaid
flowchart LR
  WAN["WAN (enp4s0)\nDHCP + IPv6 PD"]
  NFT["nftables\n(filterV4, filterV6,\nnatV4, flow_offload, raGuard)"]
  Trunk["br-lan\n(L2 trunk, VLANFiltering=true,\nno L3 IP)"]
  Main["br-main (VLAN 10)\n10.0.0.1/24 (untagged PVID 10)"]
  IoT["br-iot (VLAN 20)\n10.0.20.1/24 (tagged)"]
  Guest["br-guest (VLAN 30)\n10.0.30.1/24 (tagged)"]

  Blocky["Blocky :53\n(per-VLAN denylists)"]
  Unbound["Unbound 127.0.0.1:5335\n(local-zone + DoT)"]
  DoT["Upstream DoT :853\n(Cloudflare + Quad9)"]
  Kea["Kea DHCP4\n+ kea-unbound-sync"]
  CUPS["CUPS Broker\n10.0.0.1:631"]

  WAN <--> NFT <--> Trunk
  Trunk <-->|"v-main / v-main-br"| Main
  Trunk <-->|"v-iot / v-iot-br"| IoT
  Trunk <-->|"v-guest / v-guest-br"| Guest
  Main & IoT & Guest -->|"DNS :53"| Blocky -->|"local/all"| Unbound --> DoT
  Kea -.->|"leases CSV"| Unbound
  Main <-->|"AirPrint"| CUPS -.->|"avahi + IPP\n10.0.20.50"| IoT
```

## Minimal Configuration

`my.router.lan.interfaces` is required (there is no singular `lan.interface` option), and every VLAN segment requires a `vlan` ID (`1`–`4094`):

```nix
{ modules, ... }:
{
  imports = [ modules.nixos.router ];

  my.router = {
    enable = true;
    wan.interface = "enp4s0";
    lan = {
      subnet = "10.0.0";
      interfaces = [ "enp2s0" "enp3s0" ];
    };
    dhcp.enable = true;
    dns.enable = true;
    networks = {
      enable = true;
      segments.main = {
        vlan = 10;
        subnet = "10.0.0";
        isolation = "none";
      };
    };
  };
}
```

## Live VLAN Layout and Traps

`pp-router1` defines three segments (`machines/pp-router1/configuration.nix`):

| Segment | Bridge     | Veth Pair                | VLAN | Subnet         | Isolation                                   | mDNS |
| ------- | ---------- | ------------------------ | ---- | -------------- | ------------------------------------------- | ---- |
| `main`  | `br-main`  | `v-main` / `v-main-br`   | `10` | `10.0.0.0/24`  | `none`                                      | no   |
| `iot`   | `br-iot`   | `v-iot` / `v-iot-br`     | `20` | `10.0.20.0/24` | `internet` (`allowAccessFrom = [ "main" ]`) | yes  |
| `guest` | `br-guest` | `v-guest` / `v-guest-br` | `30` | `10.0.30.0/24` | `full`                                      | no   |

- **UniFi AP untagged Main VLAN 10 trap**: `modules/router/vlans.nix` sets `PVID = 10` and `EgressUntagged = 10` on the physical trunk ports in `br-lan` for the segment matching `lan.subnet` (`main`), while VLANs `20` and `30` are tagged-only. On the UniFi AP, the Main SSID (`PS-Net`) **must** use the untagged `"Default"` network (not a VLAN-10 tagged network). Tagging Wi-Fi frames with VID `10` prevents bridging with the router's untagged egress and silently breaks wired/Wi-Fi multicast, mDNS, and AirPrint.
- **Chromecast same-subnet constraint**: The Google Chromecast SDK enforces a same-subnet check, so `pp-tv1` (`10.0.0.100`) lives on `main` (VLAN `10`) rather than `iot`.

## Sub-Modules and Machine Broker

### Core & Interfaces (`core.nix`, `interfaces.nix`, `vlans.nix`)

- `core.nix` declares base LAN/WAN options, `services`, and computed read-only helpers (`lan.address`, `lan.cidr`, `lan.bridgeName`).
- `interfaces.nix` enables `systemd-networkd` (`networking.useNetworkd = true`), disables NixOS's built-in firewall and `systemd-resolved`, creates `br-lan` (`MulticastSnooping = false`), configures `chrony` NTP for LAN/VLANs/ULA, optional `miniupnpd` (`upnp.enable`, ports `1024-65535` only), optional `debugUplink` (SSH-only rescue uplink), and sysctl/conntrack tuning (`nf_conntrack_max = 262144`, `rp_filter = 1`).
- `vlans.nix` keeps `br-lan` as an L2 `VLANFiltering = true` trunk with no IP address and attaches each L3 VLAN bridge (`br-<name>`) to `br-lan` via a veth pair (`v-<name>` / `v-<name>-br`). Per-segment `reservations` (`hostname`, `mac`, `ip`) feed Kea DHCP and DNS.

### Firewall (`firewall.nix`)

- Builds declarative `nftables` tables `filterV4`, `filterV6`, `natV4`, `flow_offload` (`inet`), and `raGuard` (`bridge` table blocking rogue IPv6 Router Advertisements on LAN/VLAN ports).
- `openPorts.tcp` and `openPorts.udp` both default to `[]`.
- Rate limiting defaults: `icmpRate = "10/second"`, `icmpBurst = 20`, `icmpv6Rate = "20/second"`, `icmpv6Burst = 40`, `newConnRate = "25/second"`, `newConnBurst = 50`, `wanDropLogRate = "30/minute"` (raised to `"120/minute"` when `ids.enable`), `wanDropLogBurst = 20` (raised to `50` by `ids.nix`).
- Supports `trustedInterfaces`, `hairpinNat.enable`, `extraInputRules`, and `extraInputRulesV6`.

### DHCP, DNS, Blocky & DDNS (`dhcp.nix`, `dns.nix`, `blocky.nix`, `ddns.nix`)

- **Kea (`dhcp.nix`)**: `domainName` defaults to `"home.arpa"` (RFC 8375) and supports `searchDomains` (DHCP option 119). Leases are written to `/var/lib/kea/dhcp4-leases.csv` with a UNIX control socket.
- **Unbound (`dns.nix`)**: `localZone` defaults to `"home.arpa."` and `upstreamServers` defaults to Cloudflare (`1.1.1.1@853`, `1.0.0.1@853`) plus Quad9 (`9.9.9.9@853`, `149.112.112.112@853`) over DoT. Supports `privateDomains`, `extraInterfaces`, `extraAccessControl`, `extraLocalData`, `extraLocalZones`, and `magicDnsForwardZone.*`. When `blocky.enable = true`, Unbound retreats to `127.0.0.1:5335`.
- **Blocky (`blocky.nix`)**: Listens on `:53` in front of Unbound (`127.0.0.1:5335`). Conditional mappings forward `localZone`, `privateDomains`, and RFC 1918 / ULA / link-local reverse zones straight to Unbound. `clientGroupsBlock` applies per-VLAN denylists (`ads`, `malware`, and `telemetry` on `isolation = "internet"` segments by default; `pp-router1` configures `default`, `10.0.20.0/24`, and `10.0.30.0/24`). `caching.enable` defaults to `false` so Unbound handles caching and DDNS updates stay fresh. Exposes Prometheus metrics on `127.0.0.1:4000/metrics`, Extended DNS Errors (`ede.enable = true`), and 7-day query logs under `/var/log/blocky`.
- **DDNS (`ddns.nix`)**: `kea-unbound-sync` (`CAP_DAC_READ_SEARCH`, running as `unbound`) parses Kea lease CSVs via an inotify path unit, a 5-minute timer, and Unbound `ExecStartPost`/`ExecStopPost` hooks. The last row Kea wrote for an address decides its name, so a rename or a release removes the old record on the next sync. `isolatedSegmentMode` defaults to `"subdomain"` (`<host>.<seg>.home.arpa`, or `"exclude"`), guards protected static/router hostnames against DHCP hijacking, and asserts `"${cfg.dhcp.domainName}." == dnsCfg.localZone`.

### SQM, Monitoring & IDS (`sqm.nix`, `monitoring.nix`, `ids.nix`)

- **SQM (`sqm.nix`)**: Shapes WAN ingress (via `ifb-wan`) and egress with CAKE (`downloadMbps`, `uploadMbps`, `overhead`).
- **Monitoring (`monitoring.nix`)**: Runs `ntopng` on `127.0.0.1` with `httpPort = 3000` (exposed on `pp-router1` via `https://ntopng.prestonperanich.com`, not direct HTTP).
- **IDS (`ids.nix`)**: Runs CrowdSec (`lapiPort = 8089`, `metricsPort = 6060`, `bouncerMetricsPort = 60601`), nftables firewall bouncer, optional Caddy HTTP bouncer (a new bouncer key restarts Caddy), Caddy/Vaultwarden log parsing, CAPI blocklist enrollment, and Grafana dashboard `21419`.

### mDNS, SSDP Relay & CUPS AirPrint Broker (`mdns.nix`, `ssdp-relay.nix`, `machines/pp-router1/printing.nix`)

- **mDNS (`mdns.nix`)**: Runs Avahi on `br-main` plus `mdns = true` segments (with `publish.hinfo` defaulting to `false`).
- **SSDP Relay (`ssdp-relay.nix`)**: Runs `udp-broadcast-relay-redux` on UDP `1900` (`239.255.255.250`) across `br-main` and `mdns = true` non-`full`-isolation VLAN bridges (when at least 2 interfaces qualify), with optional `allowUnicastReplies` for `sport 1900 -> dport 1024-65535`.
- **CUPS AirPrint broker (`machines/pp-router1/printing.nix`)**: `pp-router1` disables Avahi's cross-VLAN reflector (`reflector = false`) and instead brokers the Canon TR4500 (`10.0.20.50` on `br-iot`) via `cups-browsed` + `cupsd` on `10.0.0.1:631` (`br-main` only). `cupsd` advertises `_print,_universal` (IPP Everywhere) with `nssmdns6 = false` and `FreeBind = true`, avoiding Apple's RFC 6762 section 11 off-subnet rejection without leaking IoT mDNS onto `br-main`.

### UniFi Controller (`unifi.nix`)

- Exposes `my.router.unifi.{enable,extraInterfaces,openFirewall,initialJavaHeapSize,maximumJavaHeapSize,extraJvmOptions}`.
- `extraInterfaces` defaults to `[]` so isolated VLANs cannot reach ports `8080` (inform), `8443` (UI), `6789` (speedtest), `3478/UDP` (STUN), or `10001/UDP` (discovery).
- `pp-router1` pins `services.unifi.mongodbPackage` to `inputs.nixpkgs-mongodb` (MongoDB `7.0.43`) because nixpkgs MongoDB is unfree, uncached, and takes hours to compile on the N150.

See [Troubleshooting](/guides/troubleshooting/#router-vlan-dns-and-tailnet) for live diagnostics (`bridge`, `nft`, `blocky`/`unbound`, and `kea`).
