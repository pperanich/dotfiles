---
title: Router Options
description: Generated NixOS module option reference for my.router.*.
---

Auto-generated from `modules/router/*.nix` via `nixosOptionsDoc`. Regenerate with `bin/gen-docs-reference.sh`.

## Core

### `my.router.debugUplink.enable`

Whether to enable debug uplink interface for development access.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/core.nix`

### `my.router.debugUplink.interface`

Interface to use as debug uplink (gets DHCP from existing router)

- **Type**: `string`
- **Default**: `"enp2s0"`
- **Declared in**: `modules/router/core.nix`

### `my.router.dhcp.enable`

Whether to enable DHCP server (Kea).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/core.nix`

### `my.router.dns.enable`

Whether to enable DNS server (Unbound).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/core.nix`

### `my.router.enable`

Whether to enable router functionality.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/core.nix`

### `my.router.hostname`

Router hostname

- **Type**: `string`
- **Default**: `"docs-eval"`
- **Declared in**: `modules/router/core.nix`

### `my.router.ipv6.enable`

Enable IPv6 support

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/core.nix`

### `my.router.ipv6.ulaPrefix`

ULA prefix for IPv6 (generate unique one)

- **Type**: `string`
- **Default**: `"fd00:1234:5678:9abc"`
- **Declared in**: `modules/router/core.nix`

### `my.router.lan.address`

Router's LAN IP address (computed from subnet)

- **Type**: `string`
- **Read-only**: yes
- **Declared in**: `modules/router/core.nix`

### `my.router.lan.bridgeName`

LAN bridge device name

- **Type**: `string`
- **Read-only**: yes
- **Declared in**: `modules/router/core.nix`

### `my.router.lan.cidr`

LAN network in CIDR notation (computed from subnet)

- **Type**: `string`
- **Read-only**: yes
- **Declared in**: `modules/router/core.nix`

### `my.router.lan.dhcpRange.end`

DHCP range end (last octet)

- **Type**: `integer between 1 and 254 (both inclusive)`
- **Default**: `200`
- **Declared in**: `modules/router/core.nix`

### `my.router.lan.dhcpRange.start`

DHCP range start (last octet)

- **Type**: `integer between 1 and 254 (both inclusive)`
- **Default**: `100`
- **Declared in**: `modules/router/core.nix`

### `my.router.lan.interfaces`

LAN interfaces to bridge into br-lan

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/core.nix`

**Example:**

```nix
[
  "enp2s0"
  "enp3s0"
]
```

### `my.router.lan.subnet`

LAN subnet base (first 3 octets)

- **Type**: `string`
- **Default**: `"10.0.0"`
- **Example**: `"192.168.1"`
- **Declared in**: `modules/router/core.nix`

### `my.router.machines`

Machines with static IPs and port forwarding

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Declared in**: `modules/router/core.nix`

### `my.router.machines.*.ip`

Static IP address (last octet, 1-254)

- **Type**: `integer between 1 and 254 (both inclusive)`
- **Declared in**: `modules/router/core.nix`

### `my.router.machines.*.mac`

MAC address for DHCP reservation (format: XX:XX:XX:XX:XX:XX)

- **Type**: `string matching the pattern ^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$`
- **Declared in**: `modules/router/core.nix`

### `my.router.machines.*.name`

Machine hostname

- **Type**: `string`
- **Declared in**: `modules/router/core.nix`

### `my.router.machines.*.portForwards`

Port forwarding rules for this machine

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Declared in**: `modules/router/core.nix`

### `my.router.machines.*.portForwards.*.port`

Port to forward (1-65535)

- **Type**: `integer between 1 and 65535 (both inclusive)`
- **Declared in**: `modules/router/core.nix`

### `my.router.machines.*.portForwards.*.protocol`

Protocol to forward

- **Type**: `one of "tcp", "udp"`
- **Default**: `"tcp"`
- **Declared in**: `modules/router/core.nix`

### `my.router.nginx.enable`

Whether to enable nginx reverse proxy.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/core.nix`

### `my.router.services`

Services for local DNS resolution

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Declared in**: `modules/router/core.nix`

### `my.router.services.*.name`

Service FQDN for DNS

- **Type**: `string`
- **Declared in**: `modules/router/core.nix`

### `my.router.services.*.target`

Target IP address

- **Type**: `string`
- **Declared in**: `modules/router/core.nix`

### `my.router.upnp.enable`

Whether to enable UPnP/NAT-PMP for automatic port forwarding (gaming, P2P).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/core.nix`

### `my.router.wan.interface`

WAN interface name

- **Type**: `string`
- **Default**: `"enp1s0"`
- **Declared in**: `modules/router/core.nix`

### `my.router.wan.useDHCP`

Use DHCP on WAN interface

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/core.nix`

## VLANs and Networks

### `my.router.networks.enable`

Whether to enable unified network segment definitions.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments`

Network segment definitions. All segments must have a VLAN tag.

- **Type**: `attribute set of (submodule)`
- **Default**: `{ }`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.allowAccessFrom`

Other networks that can initiate connections to this one

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/vlans.nix`

**Example:**

```nix
[
  "main"
]
```

### `my.router.networks.segments.<name>.allowAccessTo`

Networks this one can initiate connections to

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/vlans.nix`

**Example:**

```nix
[
  "iot"
]
```

### `my.router.networks.segments.<name>.dhcpRange.end`

DHCP range end (last octet)

- **Type**: `integer between 2 and 254 (both inclusive)`
- **Default**: `200`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.dhcpRange.start`

DHCP range start (last octet)

- **Type**: `integer between 2 and 254 (both inclusive)`
- **Default**: `100`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.isolation`

Network isolation level:
- none: Full access to all networks (trusted)
- internet: Internet access only + explicit allows
- full: Internet only, no inter-network access

- **Type**: `one of "none", "internet", "full"`
- **Default**: `"internet"`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.mdns`

Enable mDNS/service discovery on this network segment.
Allows devices on this VLAN to be discovered via AirPlay, Chromecast, etc.

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.reservations`

Kea DHCPv4 host reservations for this segment (MAC → fixed IP + hostname).

- **Type**: `list of (submodule)`
- **Default**: `[ ]`
- **Example**: `[ { hostname = "pp-printer1"; mac = "f8:a2:6d:00:6c:b2"; ip = 50; } ]`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.reservations.*.hostname`

Hostname for DHCP/DDNS registration (no domain).

- **Type**: `string matching the pattern ^[a-zA-Z0-9-]+$`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.reservations.*.ip`

Reserved IP (last octet only — combined with segment subnet).

- **Type**: `integer between 2 and 254 (both inclusive)`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.reservations.*.mac`

Client MAC address (XX:XX:XX:XX:XX:XX).

- **Type**: `string matching the pattern ^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.subnet`

Subnet base (first 3 octets, e.g., '10.0.20')

- **Type**: `string matching the pattern ^[0-9]+\.[0-9]+\.[0-9]+$`
- **Example**: `"10.0.20"`
- **Declared in**: `modules/router/vlans.nix`

### `my.router.networks.segments.<name>.vlan`

VLAN ID (1-4094). All segments must be tagged.

- **Type**: `integer between 1 and 4094 (both inclusive)`
- **Example**: `20`
- **Declared in**: `modules/router/vlans.nix`

## Firewall

### `my.router.firewall.extraInputRules`

Additional nftables rules injected into the IPv4 input chain

- **Type**: `strings concatenated with "\n"`
- **Default**: `""`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.extraInputRulesV6`

Additional nftables rules injected into the IPv6 input chain

- **Type**: `strings concatenated with "\n"`
- **Default**: `""`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.hairpinNat.enable`

Enable hairpin NAT (NAT reflection) so LAN clients can access WAN-facing services via the router's public IP

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.openPorts.tcp`

TCP ports to open on WAN (empty by default for security)

- **Type**: `list of 16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `[ ]`
- **Declared in**: `modules/router/firewall.nix`

**Example:**

```nix
[
  80
  443
]
```

### `my.router.firewall.openPorts.udp`

UDP ports to open on WAN

- **Type**: `list of 16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `[ ]`
- **Declared in**: `modules/router/firewall.nix`

**Example:**

```nix
[
  51820
]
```

### `my.router.firewall.rateLimiting.enable`

Enable rate limiting on WAN to prevent DoS

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.rateLimiting.icmpBurst`

Per-source-IP WAN ICMPv4 echo-request burst limit

- **Type**: `signed integer`
- **Default**: `20`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.rateLimiting.icmpRate`

Per-source-IP WAN ICMPv4 echo-request rate limit (nftables format)

- **Type**: `string`
- **Default**: `"10/second"`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.rateLimiting.icmpv6Burst`

Per-/64-prefix WAN ICMPv6 echo-request burst limit

- **Type**: `signed integer`
- **Default**: `40`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.rateLimiting.icmpv6Rate`

Per-/64-prefix WAN ICMPv6 echo-request rate limit (nftables format)

- **Type**: `string`
- **Default**: `"20/second"`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.rateLimiting.newConnBurst`

Per-source-IP WAN new connection burst limit

- **Type**: `signed integer`
- **Default**: `50`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.rateLimiting.newConnRate`

Per-source-IP WAN new connection rate limit

- **Type**: `string`
- **Default**: `"25/second"`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.trustedInterfaces`

Additional trusted interfaces (VPN, etc.)

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/firewall.nix`

**Example:**

```nix
[
  "zt0"
  "wg0"
]
```

### `my.router.firewall.wanDropLogBurst`

Burst limit for kernel logging of dropped WAN input packets

- **Type**: `signed integer`
- **Default**: `20`
- **Declared in**: `modules/router/firewall.nix`

### `my.router.firewall.wanDropLogRate`

Rate limit for kernel logging of dropped WAN input packets (nftables format)

- **Type**: `string`
- **Default**: `"30/minute"`
- **Declared in**: `modules/router/firewall.nix`

## DHCP

### `my.router.dhcp.domainName`

Domain name for DHCP clients (RFC 8375)

- **Type**: `string`
- **Default**: `"home.arpa"`
- **Declared in**: `modules/router/dhcp.nix`

### `my.router.dhcp.leaseTime`

DHCP lease time in seconds (default 24h)

- **Type**: `signed integer`
- **Default**: `86400`
- **Declared in**: `modules/router/dhcp.nix`

### `my.router.dhcp.searchDomains`

Search domains sent to DHCP clients via option 119

- **Type**: `list of string`
- **Default**: `[ config.my.router.dhcp.domainName ]`
- **Declared in**: `modules/router/dhcp.nix`

## DNS

### `my.router.dns.extraAccessControl`

Additional access-control entries for Unbound (e.g., VPN subnets). Used by Unbound when Blocky is disabled.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/dns.nix`

**Example:**

```nix
[
  "fdb4:63fa:2:aa00::/40 allow"
]
```

### `my.router.dns.extraInterfaces`

Additional addresses for DNS to listen on (e.g., VPN interfaces). Configures Blocky when enabled, otherwise Unbound.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/dns.nix`

**Example:**

```nix
[
  "fdb4:63fa:2:aa00::1"
]
```

### `my.router.dns.extraLocalData`

Additional local-data entries for Unbound (e.g., CNAME aliases)

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/dns.nix`

**Example:**

```nix
[
  "pp-wsl1.home.arpa. CNAME pperanich-wd1.home.arpa."
]
```

### `my.router.dns.extraLocalZones`

Additional local-zone entries for Unbound (e.g., wildcard redirect zones and transparent carve-outs)

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/dns.nix`

**Example:**

```nix
[
  "\"_acme-challenge.pages.example.com.\" transparent"
  "\"pages.example.com.\" redirect"
]
```

### `my.router.dns.localZone`

Local DNS zone name (RFC 8375)

- **Type**: `string`
- **Default**: `"home.arpa."`
- **Declared in**: `modules/router/dns.nix`

### `my.router.dns.magicDnsForwardZone.enable`

Delegate the Tailscale MagicDNS zone (`pp-ts.`) to local tailscaled (`100.100.100.100`).

- **Type**: `boolean`
- **Declared in**: `modules/router/dns.nix`

**Default:**

```nix
(config.my.headscale.enable or false) || (config.services.tailscale.enable or false)
```

### `my.router.dns.magicDnsForwardZone.forwardAddr`

Local Tailscale Quad100 resolver address.

- **Type**: `string`
- **Default**: `"100.100.100.100"`
- **Declared in**: `modules/router/dns.nix`

### `my.router.dns.magicDnsForwardZone.zone`

MagicDNS zone FQDN delegated to local tailscaled.

- **Type**: `string`
- **Default**: `"${config.my.headscale.baseDomain or "pp-ts"}."`
- **Declared in**: `modules/router/dns.nix`

### `my.router.dns.privateDomains`

Domains exempt from DNS rebinding protection (allowed to resolve to private IPs)

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/dns.nix`

**Example:**

```nix
[
  "prestonperanich.com"
]
```

### `my.router.dns.upstreamServers`

Upstream DNS-over-TLS servers (multiple providers for redundancy)

- **Type**: `list of string`
- **Declared in**: `modules/router/dns.nix`

**Default:**

```nix
[
  "1.1.1.1@853#cloudflare-dns.com"
  "1.0.0.1@853#cloudflare-dns.com"
  "9.9.9.9@853#dns.quad9.net"
  "149.112.112.112@853#dns.quad9.net"
]
```

## Dynamic DNS

### `my.router.dns.ddns.enable`

Whether to enable dynamic DNS updates from DHCP leases to Unbound.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/ddns.nix`

### `my.router.dns.ddns.extraBlockedHostnames`

Additional hostnames blocked from dynamic DHCP DNS registration.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/ddns.nix`

### `my.router.dns.ddns.isolatedSegmentMode`

How DHCP leases from isolated VLAN segments (`isolation != "none"`) are registered in DNS:
- `subdomain`: register only under `<hostname>.<segment>.<domain>` (e.g. `device.iot.home.arpa`)
- `exclude`: do not register dynamic DNS records for isolated VLAN clients

- **Type**: `one of "subdomain", "exclude"`
- **Default**: `"subdomain"`
- **Declared in**: `modules/router/ddns.nix`

## Blocky

### `my.router.blocky.allowlists`

Named groups of allowlist URLs or inline entries

- **Type**: `attribute set of list of string`
- **Default**: `{ }`
- **Declared in**: `modules/router/blocky.nix`

### `my.router.blocky.caching.enable`

Enable Blocky-level DNS caching. Disabled by default — Unbound already caches. Enabling adds a second cache layer that can delay DDNS propagation (negative cache).

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/router/blocky.nix`

### `my.router.blocky.caching.prefetching`

Prefetch expiring cache entries (only meaningful when caching is enabled)

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/router/blocky.nix`

### `my.router.blocky.clientGroupsBlock`

Per-client/subnet blocking groups. Keys are CIDR subnets, client names,
or "default". Values reference denylist group names.
When empty, defaults are auto-derived from network segments:
IoT-class (isolation=internet) gets aggressive blocking, others get standard.

- **Type**: `attribute set of list of string`
- **Default**: `{ }`
- **Declared in**: `modules/router/blocky.nix`

**Example:**

```nix
{
  default = [ "ads" "malware" ];
  "10.0.20.0/24" = [ "ads" "malware" "telemetry" ];
  "10.0.30.0/24" = [ "ads" "malware" ];
}
```

### `my.router.blocky.denylists`

Named groups of denylist URLs for ad/malware/telemetry blocking

- **Type**: `attribute set of list of string`
- **Declared in**: `modules/router/blocky.nix`

**Default:**

```nix
{
  ads = [
    "https://raw.githubusercontent.com/StevenBlack/hosts/master/hosts"
    "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/pro.txt"
  ];
  malware = [
    "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/tif.mini.txt"
  ];
  telemetry = [
    "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/native.winoffice.txt"
    "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/native.tiktok.extended.txt"
    "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/native.amazon.txt"
    "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/native.apple.txt"
  ];
}
```

### `my.router.blocky.enable`

Whether to enable Blocky DNS ad-blocker (in front of Unbound).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/blocky.nix`

### `my.router.blocky.extraSettings`

Additional raw Blocky settings merged into the configuration. WARNING: can override critical keys (upstreams, ports, conditional) — use with care.

- **Type**: `attribute set of anything`
- **Default**: `{ }`
- **Declared in**: `modules/router/blocky.nix`

### `my.router.blocky.httpPort`

HTTP port for API and Prometheus metrics

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `4000`
- **Declared in**: `modules/router/blocky.nix`

### `my.router.blocky.prometheus.enable`

Enable Prometheus metrics endpoint at /metrics

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/blocky.nix`

### `my.router.blocky.queryLog.enable`

Enable DNS query logging

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/blocky.nix`

### `my.router.blocky.queryLog.retentionDays`

Number of days to retain query logs

- **Type**: `signed integer`
- **Default**: `7`
- **Declared in**: `modules/router/blocky.nix`

### `my.router.blocky.queryLog.type`

Query log output format

- **Type**: `one of "csv", "csv-client", "console", "mysql", "postgresql"`
- **Default**: `"csv"`
- **Declared in**: `modules/router/blocky.nix`

## Traffic Shaping (SQM)

### `my.router.sqm.downloadMbps`

Download speed in Mbps. Set slightly below actual speed (90-95%).
This prevents the ISP's queue from filling up.

- **Type**: `positive integer, meaning >0`
- **Default**: `900`
- **Declared in**: `modules/router/sqm.nix`

### `my.router.sqm.enable`

Whether to enable Smart Queue Management (SQM) for bufferbloat reduction.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/sqm.nix`

### `my.router.sqm.overhead`

Link layer overhead in bytes. Common values:
- 0: Ethernet (default)
- 8: PPPoE
- 44: ATM/ADSL

- **Type**: `signed integer`
- **Default**: `0`
- **Example**: `44`
- **Declared in**: `modules/router/sqm.nix`

### `my.router.sqm.uploadMbps`

Upload speed in Mbps. Set slightly below actual speed (90-95%).
This is usually the more important setting for bufferbloat.

- **Type**: `positive integer, meaning >0`
- **Default**: `40`
- **Declared in**: `modules/router/sqm.nix`

## Monitoring

### `my.router.monitoring.dnsMode`

DNS resolution mode:
0 - Decode DNS and resolve local IPs only
1 - Decode DNS and resolve all IPs
2 - Decode DNS but don't resolve
3 - Don't decode DNS/MDNS/HTTP/TLS

- **Type**: `one of 0, 1, 2, 3`
- **Default**: `1`
- **Declared in**: `modules/router/monitoring.nix`

### `my.router.monitoring.enable`

Whether to enable network monitoring with ntopng.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/monitoring.nix`

### `my.router.monitoring.httpPort`

Port for ntopng web interface

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `3000`
- **Declared in**: `modules/router/monitoring.nix`

### `my.router.monitoring.interfaces`

Interfaces to monitor. Empty list means auto-detect
(LAN bridge and WAN).

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/monitoring.nix`

**Example:**

```nix
[
  "br-lan"
  "eth0"
]
```

### `my.router.monitoring.localNetworks`

Local networks for ntopng to recognize as internal

- **Type**: `list of string`
- **Declared in**: `modules/router/monitoring.nix`

**Default:**

```nix
[
  "10.0.0.0/24"
]
```

### `my.router.monitoring.retentionDays`

Days to retain flow data

- **Type**: `signed integer`
- **Default**: `30`
- **Declared in**: `modules/router/monitoring.nix`

## Intrusion Detection (CrowdSec)

### `my.router.ids.bouncerMetricsPort`

Loopback TCP port for the firewall bouncer Prometheus metrics.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `60601`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.caddyBouncer.bouncerName`

Bouncer name registered with CrowdSec LAPI.

- **Type**: `non-empty string`
- **Default**: `"caddy-bouncer"`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.caddyBouncer.enable`

Whether to enable CrowdSec HTTP bouncer inside Caddy (enforces bans on Cloudflare Tunnel and HTTP vhosts).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.caddyBouncer.metricsInterval`

Interval for pushing Caddy bouncer metrics to LAPI.

- **Type**: `string`
- **Default**: `"15m"`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.caddyBouncer.tickerInterval`

Interval for streaming decision deltas from LAPI.

- **Type**: `string`
- **Default**: `"15s"`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.caddyLogs.enable`

Whether to enable parse Caddy JSON access logs with crowdsecurity/caddy.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.caddyLogs.files`

Caddy JSON access log paths or globs to acquire.

- **Type**: `list of string`
- **Declared in**: `modules/router/ids.nix`

**Default:**

```nix
[
  "/var/log/caddy/access-*.log"
]
```

### `my.router.ids.enable`

Whether to enable CrowdSec intrusion detection and prevention.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.enableCapi`

Auto-register with CrowdSec Central API (CAPI) for the community blocklist.

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.extraAcquisitions`

Additional CrowdSec log acquisition entries.

- **Type**: `list of (YAML 1.1 value)`
- **Default**: `[ ]`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.extraCollections`

Additional CrowdSec Hub collections to install.

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.firewallBouncer.denyAction`

nftables verdict for banned source IPs.

- **Type**: `one of "DROP", "REJECT"`
- **Default**: `"DROP"`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.firewallBouncer.denyLog`

Emit kernel log entries for packets dropped by the bouncer.

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.firewallBouncer.enable`

Enforce CrowdSec bans in kernel nftables.

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.firewallBouncer.hooks`

Netfilter hooks managed by the firewall bouncer.

- **Type**: `list of (one of "input", "forward")`
- **Declared in**: `modules/router/ids.nix`

**Default:**

```nix
[
  "input"
  "forward"
]
```

### `my.router.ids.firewallBouncer.priority`

nftables hook priority (negative runs before standard filter chains at 0).

- **Type**: `signed integer`
- **Default**: `-10`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.lapiPort`

Loopback TCP port for CrowdSec Local API (avoids UniFi inform on 8080).

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `8089`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.metricsPort`

Loopback TCP port for CrowdSec Prometheus metrics.

- **Type**: `16 bit unsigned integer; between 0 and 65535 (both inclusive)`
- **Default**: `6060`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.simulation`

Run CrowdSec in simulation mode (detect and record alerts without enforcing bans).

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.vaultwardenLogs.enable`

Whether to enable parse Vaultwarden auth logs with Dominic-Wagner/vaultwarden.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/ids.nix`

### `my.router.ids.whitelistCidrs`

Extra CIDRs whitelisted from CrowdSec parsing/bans (RFC1918 and loopback are already whitelisted).

- **Type**: `list of string`
- **Declared in**: `modules/router/ids.nix`

**Default:**

```nix
[
  "100.64.0.0/10"
  "fc00::/7"
  "fe80::/10"
]
```

## mDNS

### `my.router.mdns.enable`

Whether to enable mDNS/Avahi for local device discovery (.local domains).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/mdns.nix`

### `my.router.mdns.extraInterfaces`

Additional interfaces to allow mDNS traffic on

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/mdns.nix`

**Example:**

```nix
[
  "wg0"
  "zt0"
]
```

### `my.router.mdns.publish.addresses`

Publish IP addresses

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/mdns.nix`

### `my.router.mdns.publish.domain`

Publish domain name

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/mdns.nix`

### `my.router.mdns.publish.enable`

Publish local services via mDNS

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/mdns.nix`

### `my.router.mdns.publish.hinfo`

Publish OS and CPU HINFO record via mDNS

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/router/mdns.nix`

### `my.router.mdns.publish.workstation`

Publish workstation service (usually not needed for router)

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/router/mdns.nix`

### `my.router.mdns.reflector`

Enable mDNS reflector to forward mDNS between interfaces.
Required for devices on different network segments to discover each other.

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/mdns.nix`

## SSDP Relay

### `my.router.ssdp.allowUnicastReplies`

Allow tightly-scoped SSDP unicast UDP replies (sport 1900 -&gt; ephemeral
1024-65535 on LAN client IPs, excluding the router) from discovery VLANs.
Disabled by default to avoid stateless cross-VLAN UDP holes.

- **Type**: `boolean`
- **Default**: `false`
- **Declared in**: `modules/router/ssdp-relay.nix`

### `my.router.ssdp.enable`

Whether to enable SSDP relay for cross-VLAN device discovery (Chromecast, DIAL).

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/ssdp-relay.nix`

## UniFi Controller

### `my.router.unifi.enable`

Whether to enable Unifi controller for managing Ubiquiti access points.

- **Type**: `boolean`
- **Default**: `false`
- **Example**: `true`
- **Declared in**: `modules/router/unifi.nix`

### `my.router.unifi.extraInterfaces`

Additional interfaces allowed to access the UniFi controller ports.
Defaults to empty so isolated VLANs (IoT, Guest) cannot reach the
admin UI (:8443) or device inform endpoint (:8080).

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/unifi.nix`

**Example:**

```nix
[
  "br-mgmt"
]
```

### `my.router.unifi.extraJvmOptions`

Extra JVM options for the Unifi controller

- **Type**: `list of string`
- **Default**: `[ ]`
- **Declared in**: `modules/router/unifi.nix`

**Example:**

```nix
[
  "-Xlog:gc"
]
```

### `my.router.unifi.initialJavaHeapSize`

Initial Java heap size in MB. If null, JVM auto-detects.
Recommended: 1024 for small deployments, 2048 for 100+ devices.

- **Type**: `null or signed integer`
- **Default**: `null`
- **Example**: `1024`
- **Declared in**: `modules/router/unifi.nix`

### `my.router.unifi.maximumJavaHeapSize`

Maximum Java heap size in MB. If null, JVM auto-detects.
Recommended: 2048 for small deployments, 4096 for 100+ devices.

- **Type**: `null or signed integer`
- **Default**: `null`
- **Example**: `2048`
- **Declared in**: `modules/router/unifi.nix`

### `my.router.unifi.openFirewall`

Open firewall ports for Unifi controller on LAN interfaces.
This opens ports for device adoption (8080), discovery (10001),
STUN (3478), and web UI (8443).

- **Type**: `boolean`
- **Default**: `true`
- **Declared in**: `modules/router/unifi.nix`
