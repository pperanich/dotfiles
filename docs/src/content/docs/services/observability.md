---
title: Observability and Alerting
description: Prometheus, Loki, Alloy log shipping, Blackbox probes, Grafana dashboards, Alertmanager, and kernel drop monitoring across the fleet.
---

Fleet telemetry runs centrally on `pp-router1` (`modules/services/observability.nix`), fed by local router exporters and remote shippers on `pp-nas1` (`modules/services/log-shipping.nix`, `modules/services/caddy-log-shipping.nix`, `modules/services/node-metrics.nix`, `modules/services/smart-monitoring.nix`).

All option definitions are auto-generated in [Service and System Options](/reference/generated/options-services/); probed URLs are listed in [Fleet and Service Inventory](/reference/generated/fleet-inventory/#exposed-services-and-vhosts).

## Pipeline Architecture

```mermaid
flowchart LR
  subgraph Sources["Metrics and Logs Sources"]
    RouterExp["pp-router1 Exporters\nnode :9100 · smartctl :9633\ncaddy :2019 · kea · unbound\nblocky :4000 · unpoller :9130\ncrowdsec :6060 / :60601 · git-pages :3022"]
    RouterLogs["pp-router1 Logs\n24+ journal units\nBlocky queries\nnftables kernel drops\nCaddy access logs"]
    NasExp["pp-nas1 Exporters\nnode :9640\nsmartctl :9633\ncaddy :9641"]
    NasLogs["pp-nas1 Shippers\nAlloy logShipping\nAlloy caddyLogShipping\n(21+ journal + feedmeOps units)"]
    DropMon["dropMonitor + nftables\nbpftrace kfree_skb -> .prom\nnft --json counters -> .prom"]
    Blackbox["Blackbox Exporter :9115\nICMP · TCP :853 · DNS :53\n23 HTTP + 2 Auth HTTP\nIPv6 proxyCanary"]
  end

  subgraph Core["pp-router1 Core (10.0.0.1)"]
    Prom["Prometheus\n127.0.0.1:9090 (14d)"]
    Loki["Loki\n10.0.0.1:3100 (168h)\n+ Loki Ruler"]
    AlloyR["Local Alloy\n127.0.0.1:9080"]
    AM["Alertmanager\n127.0.0.1:9093"]
    Deadman["deadman-ping.timer\nevery 5m"]
    Graf["Grafana\n127.0.0.1:3010\n(9 Dashboards)"]
  end

  subgraph Notify["External and LAN Views"]
    Stalwart["Stalwart SMTP :25\n-> Resend -> Email"]
    HC["Healthchecks.io\nDeadman Endpoint"]
    Ntop["ntopng :3000\nntopng.prestonperanich.com"]
  end

  RouterExp --> Prom
  NasExp --> Prom
  DropMon --> RouterExp
  Blackbox --> Prom

  RouterLogs --> AlloyR --> Loki
  NasLogs -->|"HTTP :3100 (br-main)"| Loki

  Prom -->|"alerts (45s resend)"| AM
  Loki -->|"ruler alerts"| AM
  AM --> Stalwart
  Deadman --> HC

  Prom --> Graf
  Loki --> Graf
  AM --> Graf
```

## Prometheus and Scrape Targets

Prometheus binds to `127.0.0.1:9090` with `retentionTime = "14d"`, `scrape_interval = "30s"`, `evaluation_interval = "30s"`, and `--rules.alert.resend-delay=45s` (aligned with Alertmanager's 90-second idle timeout).

A shared `friendlyInstance` relabel step rewrites `127.0.0.1` and `lokiDialHost` to `pp-router1`, and strips domains/ports from remote targets (`pp-nas1:9640` becomes `pp-nas1`). Blackbox jobs bypass this relabeling so `instance` stays the probed URL.

| Job                                     | Target(s)                                                            | Notes                                                                                              |
| --------------------------------------- | -------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| `prometheus`, `grafana`, `alertmanager` | `127.0.0.1:9090`, `:3010`, `:9093`                                   | Core observability self-scrapes                                                                    |
| `loki`                                  | `10.0.0.1:3100`                                                      | Router Loki server                                                                                 |
| `blocky`, `unbound`, `kea`              | `:4000`, exporter, `/run/kea/kea-dhcp4.socket`                       | Kea exporter queries the DHCPv4 socket directly                                                    |
| `headscale`                             | `127.0.0.1:9095`                                                     | Enabled when `my.headscale.enable = true`                                                          |
| `node`                                  | `127.0.0.1:9100`, `pp-nas1:9640`                                     | `pp-nas1` avoids `9100-9199` (occupied by OpenCloud); includes textfile collectors                 |
| `smartctl`                              | `127.0.0.1:9633`, `pp-nas1:9633`                                     | NVMe/SATA SMART metrics via `my.smartMonitoring`                                                   |
| `caddy`                                 | `127.0.0.1:2019`, `pp-nas1:9641`                                     | Drops noisy `handler="metrics"` series; NAS exposes `/metrics` only on `:9641`                     |
| `unpoller`                              | `127.0.0.1:9130`                                                     | UniFi AP/switch telemetry (`influxdb.disable = true`, `save_events = false`, `verify_ssl = false`) |
| `extraLocalTargets`                     | `crowdsec` `:6060`, `crowdsec-bouncer` `:60601`, `git-pages` `:3022` | Self-registered by `modules/router/ids.nix` and `modules/services/git-pages.nix`                   |

### Blackbox Probes and `proxyCanary`

Blackbox Exporter (`127.0.0.1:9115`) runs five probe jobs:

- **`blackbox-icmp`** (`icmp_v4`): `1.1.1.1`, `9.9.9.9`
- **`blackbox-tcp`** (`tcp_connect`): `1.1.1.1:853`, `9.9.9.9:853` (DNS-over-TLS reachability)
- **`blackbox-dns`** (`dns_udp`): `127.0.0.1:53` querying `google.com`
- **`blackbox-http`**: 23 `httpTargets` using `http_2xx` with `fail_if_body_not_matches_regexp = ["(?s)."]` (catches Caddy returning an empty `200` on unmatched vhosts), plus `authHttpTargets` (`https://scan.prestonperanich.com`, `https://dav.prestonperanich.com`) expecting `401` (`http_401`). Services in `my.splitHorizonProxy` register their own target; `blackboxAuth = true` selects `authHttpTargets`
- **`blackbox-proxy-canary`** (`http_via_proxy`): probes `https://[fd7a:115c:a1e0::1]/web/` with `Host` and TLS SNI `jellyfin.prestonperanich.com` over IPv6 to verify router-to-NAS split-horizon Caddy re-proxying

## Loki and Alloy Log Shipping

Loki binds `10.0.0.1:3100` (gRPC `127.0.0.1:9096`) with TSDB v13 + `snappy` chunks and a `168h` (7-day) compactor retention window. On `pp-router1`, `nftables` admits `tcp dport 3100` on `br-main` strictly from `10.0.0.105` (`pp-nas1`).

Alloy runs locally on `pp-router1` (`127.0.0.1:9080`, `systemd-journal` supplementary group) and remotely on `pp-nas1`:

- **Router local (`observability.nix`)**: ships 24 core router journal units plus `extraJournalUnits` (`crowdsec`, `crowdsec-firewall-bouncer`, `crowdsec-caddy-bouncer`, `git-pages`, etc.), Blocky query logs mounted via `BindReadOnlyPaths = [ "-/var/log/private/blocky:/run/blocky-logs" ]` (leading `-` prevents startup failure before Blocky's first run), and kernel messages filtered to `nft6?-` prefixes.
- **NAS journal (`my.logShipping`)**: ships 21 NAS service units plus `config.services.feedmeOps.systemdUnits` to `http://10.0.0.1:3100/loki/api/v1/push` with `max_backoff_retries = 0` so backpressure stalls the cursor instead of dropping logs.
- **Caddy access logs (`my.caddyLogShipping`)**: tails `/var/log/caddy/*.log` (`tail_from_end = true`), skips rotated timestamped files (`.*-YYYY-MM-DDT*.log`), strips `filename`, and derives bounded labels `exposure` (`public`, `internal`, `reproxy`), `site`, `network` (`unknown`, `loopback`, `lan`, `isolated`, `tailnet`, `external`), and `probe` (`^Blackbox[- ]Exporter/`). `pp-nas1` sets `retryForever = true`; `pp-router1` sets `false` because Loki is local.

## Grafana Dashboards

Grafana (`https://grafana.prestonperanich.com`, `127.0.0.1:3010`) uses sops secrets `grafana-admin-password` and `grafana-secret-key` (`$__file{...}`), disables public signups, and provisions `Prometheus`, `Loki`, and `Alertmanager` with `prune = true`.

Systemd `tmpfiles` symlink 8 built-in dashboards from `modules/services/observability-assets/dashboards/` plus 1 CrowdSec dashboard via `extraDashboards` into `/var/lib/grafana/dashboards` (folder `Observability`, UI edits disabled):

| File                     | Title               | Scope                                                                                            |
| ------------------------ | ------------------- | ------------------------------------------------------------------------------------------------ |
| `router-overview.json`   | Router Overview     | Router uptime, CPU, memory, disk, interface throughput/drops, conntrack                          |
| `dns-stack.json`         | DNS and DHCP        | Blocky/Unbound/Kea health, DNS probe latency, blocked ratio, Unbound cache hit rate, DHCP pool   |
| `service-health.json`    | Service Health      | Core scrape targets, Blackbox HTTP/TLS probes, failed core systemd units                         |
| `logs-overview.json`     | Logs Overview       | Loki journal volume by unit and priority, ingestion rates by source                              |
| `wan-remote-access.json` | WAN & Remote Access | WAN new connections, drops, throughput, SSH auth events, top failed IPs, conntrack               |
| `fleet-health.json`      | Fleet Health        | Router & NAS uptime, CPU/DIMM/disk temps, SMART, ZFS pools, cert expiry, backup age, PSI stalls  |
| `web-ingress.json`       | Web Ingress         | Caddy Prometheus metrics: request rates, 5xx errors, p95 latency, in-flight requests by vhost    |
| `site-traffic.json`      | Site Traffic        | Caddy Loki logs: internal vs external traffic, unique IPs, countries, `/admin` probes, top paths |
| `crowdsec-metrics.json`  | CrowdSec Metrics    | Injected by `modules/router/ids.nix`: LAPI decisions, parsers, buckets, acquisition, bouncers    |

## Alerting and Deadman Switch

Alertmanager (`127.0.0.1:9093`) groups alerts by `alertname` (`group_wait = 30s`, `group_interval = 5m`, `repeat_interval = 4h`, `send_resolved = true`) and delivers via local Stalwart (`127.0.0.1:25`, `smtp_require_tls = false`) to `pperanich+alerts@gmail.com`. Because outbound alerts leave `pp-router1` directly over WAN, delivery stays independent of the LAN trunk.

- **Prometheus rules**: cover target health (`ObservabilityTargetDown`), WAN/DNS probes (`RouterIcmpProbeFailing`, `RouterTcpProbeFailing`, `RouterDnsProbeFailing`), resource/hardware limits (`HostLowMemory` accounting for `node_zfs_arc_size`, `HostLowDiskSpace` below 15%, `HostHighCpu` above 90%, `HostCpuHot` above 85 C, `HostMemoryDimmHot` above 55 C on `spd5118`, `DiskSmartFailure`, `DiskMediaErrors`, `DiskSpareLow`, `DiskTemperatureHigh`), ZFS/backups (`ZfsPoolUnhealthy`, `BackupStale`, `BackupMetricMissing`, `ResticBackupStale`, `ResticSnapshotsDropped`), TLS/HTTP (`CertExpiringSoon` under 14 days, `HttpProbeFailing`, `NasProxyPathBroken`), router interfaces (`RouterCoreServiceFailed`, `RouterConntrackHigh`, `RouterInterfaceRxDrops`, `RouterInterfaceTxDrops`, `RouterInterfaceDropReasons`, `InterfaceCarrierLost` on `enp1s0f1np1`, `InterfaceFlapping`, `DhcpPoolNearlyFull`), and `CrowdSecCapiEmpty`.
- **Loki Ruler rules** (when an email address or the webhook is set, symlinked to `/var/lib/loki/rules/fake/observability.yaml`): `UnexpectedInternalSiteClient` (critical), `InternalSiteAuthFailureBurst` (warning), and `IsolatedVlanProbingInternalHttps` (warning on `br-iot` / `br-guest`).
- **Healthchecks.io deadman**: `deadman-ping.timer` fires `2m` after boot and every `5m`, curling `sops.secrets.healthchecks-ping-url` (when `https://*`).

## Drop Monitor, Textfile Exporters, and `ntopng`

- **`dropMonitor` (`netdev-drop-metrics.service`)**: Runs `bpftrace` on `tracepoint:skb:kfree_skb` for `br-lan` and `br-main`, emits `@drops` every 30s, and converts reason IDs via `/sys/kernel/tracing/events/skb/kfree_skb/format` into `/var/lib/prometheus-node-exporter-text/netdev_drops.prom`.
- **`nftables-metrics.timer`**: Runs `nft --json list counters` every 15s into `/var/lib/prometheus-node-exporter-text/nftables.prom`.
- **`my.nodeMetrics` and `my.smartMonitoring`**: Expose `node` (`systemd` + `textfile` collectors) and `smartctl` (`smartd` `autodetect = true`, plus NVMe `/dev/nvme[0-9]*` `disk` group `0640` udev rule).
- **`ntopng` (`modules/router/monitoring.nix`)**: Listens on `127.0.0.1:3000` (proxied at `https://ntopng.prestonperanich.com`, LAN/tailnet-only) for per-flow inspection on `pp-router1`. See [Router Module](/services/router/) for interface integration.

## Verification and Troubleshooting

Run on `pp-router1` unless noted:

```bash
# Check core services
systemctl status prometheus grafana loki alertmanager alloy prometheus-blackbox-exporter

# Verify Prometheus and Loki readiness locally
curl -sf http://127.0.0.1:9090/-/healthy
curl -sf http://127.0.0.1:3100/ready

# Inspect textfile exporter outputs and dropMonitor
ls -la /var/lib/prometheus-node-exporter-text/
systemctl status netdev-drop-metrics

# Test deadman ping manually
systemctl start deadman-ping.service && journalctl -u deadman-ping -n 20

# On pp-nas1: verify Alloy log shipper and metrics exporters
ssh root@pp-nas1.pp-ts 'systemctl status alloy prometheus-node-exporter prometheus-smartctl-exporter'
```

:::caution[Deadman Alert or Missing NAS Logs]
If NAS logs stop appearing in Grafana, verify `10.0.0.105 -> 10.0.0.1:3100` reachability across `br-main` and inspect `journalctl -u alloy` on `pp-nas1`. `logShipping` intentionally stalls its journal cursor (`max_backoff_retries = 0`) until Loki accepts pushes again.
:::
