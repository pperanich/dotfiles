---
title: Fleet Topology
description: Physical and logical network topology, VLAN bridge isolation, naming conventions, and DNS resolution pipeline.
---

`pp-router1` terminates WAN, separates wired and wireless traffic across three VLANs via a 10G trunk, and bridges every host onto the `pp-ts` WireGuard tailnet. For the live host list, DHCP reservations, and exposed vhosts, see the [Fleet & Service Inventory](/reference/generated/fleet-inventory/).

## Network Topology

```mermaid
flowchart TB
  WAN["WAN Internet<br/>(enp4s0 DHCP + IPv6 PD)"]

  subgraph Router["pp-router1 (10.0.0.1 / 100.64.0.1 / fd7a:115c:a1e0::1)"]
    FW["nftables Firewall + CrowdSec IDS"]
    DNS["Blocky :53 -> Unbound :5335<br/>+ Kea DHCPv4 DDNS"]
    BR_LAN["br-lan (L2 VLAN-filtering 10G trunk:<br/>enp1s0f0np0, enp1s0f1np1, enp2s0)"]
    V_MAIN["br-main (VLAN 10, PVID untagged)"]
    V_IOT["br-iot (VLAN 20, tagged)"]
    V_GUEST["br-guest (VLAN 30, tagged)"]
    HS["Headscale :9443 + Caddy :443<br/>+ Cloudflare Tunnel"]
    FW --- BR_LAN
    BR_LAN --- V_MAIN
    BR_LAN --- V_IOT
    BR_LAN --- V_GUEST
    DNS --- V_MAIN
    DNS --- V_IOT
    DNS --- V_GUEST
    HS --- FW
  end

  WAN <--> FW
  BR_LAN -->|"10G Trunk + UniFi AP"| AP["UniFi Switch / AP<br/>(Default untagged = VLAN 10)"]

  subgraph VLAN10["VLAN 10: main (10.0.0.0/24, ULA fd12:3456:789a:bcde::/64)"]
    NAS["pp-nas1 (10.0.0.105)<br/>Split-Horizon Caddy + Apps"]
    WD["pp-wd1 (10.0.0.117)<br/>+ pp-wsl1 (mirrored)"]
    TV["pp-tv1 (10.0.0.100)<br/>LG webOS + Chromecast"]
  end

  subgraph VLAN20["VLAN 20: iot (10.0.20.0/24, mDNS enabled)"]
    PRINTER["pp-printer1 (10.0.20.50)<br/>Canon TR4500 eSCL/AirPrint"]
  end

  subgraph VLAN30["VLAN 30: guest (10.0.30.0/24, full isolation)"]
    GUESTS["Guest Wi-Fi Clients"]
  end

  subgraph Tailnet["Tailnet (.pp-ts: 100.64.0.0/10, fd7a:115c:a1e0::/48)"]
    WORK["pp-ml1 / pp-ms1 (Workstations)"]
    MOBILE["Mobile / Remote Peers"]
  end

  V_MAIN --- VLAN10
  V_IOT --- VLAN20
  V_GUEST --- VLAN30
  HS -.->|"UDP 41641 / TCP 9443"| Tailnet
  NAS -.->|"100.64.0.x"| Tailnet
  WD -.->|"100.64.0.4"| Tailnet
```

## Machine Naming Convention

Hostnames follow `{prefix}-{os}{type}{num}` for workstations or `{prefix}-{role}{num}` for dedicated infrastructure:

| Segment        | Meaning                                 | Examples                                                              |
| -------------- | --------------------------------------- | --------------------------------------------------------------------- |
| Prefix         | `pp` (personal)                         | `pp-*`                                                                |
| OS code        | `l` Linux, `m` macOS, `wsl` WSL         | `pp-ml1`, `pp-ms1`, `pp-wsl1`                                         |
| Type code      | `l` laptop, `d` desktop, `s` studio     | `pp-ml1` (MacBook), `pp-ms1` (Mac Studio), `pp-wd1` (Windows desktop) |
| Dedicated role | `router`, `nas`, `rpi`, `tv`, `printer` | `pp-router1`, `pp-nas1`, `pp-rpi1`, `pp-tv1`, `pp-printer1`           |

## L2/L3 Bridge and VLAN Architecture

When `my.router.networks.enable = true` (`modules/router/vlans.nix`), `pp-router1` separates switching from routing:

- **`br-lan` is pure L2**: Bridges physical ports (`enp1s0f0np0`, `enp1s0f1np1`, `enp2s0`) with `VLANFiltering = true` and holds **no IP address**.
- **Per-VLAN L3 bridges**: `br-main` (`VLAN 10`), `br-iot` (`VLAN 20`), and `br-guest` (`VLAN 30`) attach to `br-lan` over veth pairs (`v-<name>` ↔ `v-<name>-br`). Isolating L3 interfaces prevents Kea's raw `PF_PACKET` socket from seeing VLAN-tagged DHCP discovers across segments.
- **IPv6**: `br-main` assigns both global IPv6 prefixes via WAN DHCPv6-PD and a static ULA `fd12:3456:789a:bcde::/64` (`::1` on the router).

See [VLAN Segments and DHCP Reservations](/reference/generated/fleet-inventory/#vlan-segments-and-dhcp-reservations) for current subnets, isolation modes, and static MAC/IP bindings.

:::caution[UniFi AP VLAN 10 Untagged Trap & Chromecast Constraint]

- **`main` (VLAN 10) is untagged on physical ports** (`PVID = 10`, `EgressUntagged = 10` in `modules/router/vlans.nix`). Bind `PS-Net` on the UniFi AP to the AP's untagged **Default** network — tagging it as VLAN 10 silently drops wired ↔ Wi-Fi multicast. `PS-IoT` (VLAN 20) and `PS-Guest` (VLAN 30) are tagged.
- **`pp-tv1` (`10.0.0.100`) stays on `main` (VLAN 10)** because Google's Chromecast protocol rejects cross-subnet casting.
- **`pp-printer1` (`10.0.20.50`) sits on `iot` (VLAN 20)** with `allowAccessFrom = [ "main" ]` and `mdns = true`; `pp-router1` bridges AirPrint announcements onto `br-main` via `cups-browsed` (see [`pp-router1`](/hosts/pp-router1/#cups-airprint-broker)).

:::

## DNS Resolution Pipeline

Every LAN client and tailnet peer resolving through `pp-router1` traverses two local daemons before reaching upstream DoT resolvers:

1. **Blocky (`:53`, `modules/router/blocky.nix`)**: First-hop DNS for all VLANs and `tailscale0` (`100.64.0.1`, `fd7a:115c:a1e0::1`). Applies ad/malware blocklists globally (`default`, `10.0.30.0/24`) plus telemetry blocking on `iot` (`10.0.20.0/24`), resolves `/etc/hosts` (`filterLoopback = true`), and forwards `home.arpa`, `prestonperanich.com`, private reverse zones, and default recursion to Unbound.
2. **Unbound (`127.0.0.1:5335`, `modules/router/dns.nix`)**: Validates DNSSEC over TLS (`1.1.1.1@853`, `1.0.0.1@853`, `9.9.9.9@853`, `149.112.112.112@853`) and serves three internal namespaces:
   - **`home.arpa.`**: Static host reservations plus dynamic Kea leases synced by `kea-unbound-sync` (`modules/router/ddns.nix`). Includes `pp-wsl1.home.arpa. CNAME pp-wd1.home.arpa.` for mirrored WSL networking.
   - **Split-horizon `*.prestonperanich.com` (`A`)**: Points NAS apps to `10.0.0.105` and router apps (plus `hs.prestonperanich.com`) to `10.0.0.1` so LAN traffic skips tailnet re-proxying. See [Networking and Exposure](/architecture/networking-and-exposure/).
   - **`pp-ts.`**: Forwards MagicDNS queries to `pp-router1`'s local `tailscaled` resolver (`100.100.100.100`).

Headscale pushes dual-stack `dns.extra_records` (`100.64.0.1` and `fd7a:115c:a1e0::1`) with empty per-FQDN split routes so roaming tailnet clients resolve private services without hitting ISP DNS rebinding filters. Public DNS retains `AAAA`-only records pointing to `pp-router1`'s tailnet IPv6 (`fd7a:115c:a1e0::1`) as fallback, while `override_local_dns = false` prevents tailnet clients from receiving LAN-only `10.0.0.105` answers.

## CI Runners Across the Fleet

For full runner configuration, labels, and isolation details, see [Gitea CI and Pages](/services/gitea-ci-and-pages/):

- **`pp-wsl1`**: Linux/Docker/KVM Actions runner (`capacity = 8`) plus Rex worker (`:7297`).
- **`pp-ms1`**: Headless macOS Actions runner (`_gitea-runner`, `user/503`) plus the `feedme-ios-gui` Tart Aqua VM runner (`user/501/com.feedme.tart-ios-gui`, label `pp-ms1-ios-gui:host`) for hosted `XCUITest`.
- **`pp-wd1`**: Native Windows NSSM Actions runner (`windows-x64:host`, `windows-latest:host`, `capacity = 1`) plus Rex (`:7298`).
