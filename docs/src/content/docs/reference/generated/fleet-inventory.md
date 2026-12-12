---
title: Fleet and Service Inventory
description: Nix-derived inventory of fleet hosts, exposed services and vhosts, Headscale ACLs, and VLAN segments.
---

Auto-generated from `machines/`, `deploy.nodes`, `lib.my.sshHostKeys`, and `nixosConfigurations.pp-router1`. Regenerate with `bin/gen-docs-reference.sh`.

## Hosts

| Host | Class | Platform | Deploy Target | Remote Build | LAN IP | SSH Host Key |
| --- | --- | --- | --- | --- | --- | --- |
| `pp-ml1` | darwin | `aarch64-darwin` | - | - | - | - |
| `pp-ms1` | darwin | `aarch64-darwin` | - | - | `10.0.0.50` | `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGK36nhRsZpwtpIy8xawvMKCa+I77gQYdC4LYftnZhGT` |
| `pp-nas1` | nixos | `x86_64-linux` | `pp-nas1.home.arpa` | yes | `10.0.0.105` | `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEgsuBDxHDx8irZVlgID0eevgFTCpbRFKPZRyWFcvgQO` |
| `pp-router1` | nixos | `x86_64-linux` | `pp-router1.home.arpa` | yes | `10.0.0.1` | `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINVgI2U5fF7kf1nwwl7RU0GN7K/4XHCk27obtjhCxqNF` |
| `pp-rpi1` | nixos | `aarch64-linux` | - | - | - | - |
| `pp-wsl1` | nixos | `x86_64-linux` | `pp-wsl1.pp-ts` | yes | - | `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIaVwh21k4QUzFQhImOuO5xtRAHsiEyJgX/NlDLU6iUv` |

## Exposed Services and Vhosts

| Domain | Service | Exposure | LAN Target | Public DNS / Tunnel | Blackbox Probe |
| --- | --- | --- | --- | --- | --- |
| `argocd.prestonperanich.com` | Argo CD (GitOps continuous delivery) | LAN + Tailnet (pp-ms1 split-horizon) | `10.0.0.50` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://argocd.prestonperanich.com/healthz` |
| `audiobookshelf.prestonperanich.com` | Audiobookshelf (Audiobooks & podcasts) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://audiobookshelf.prestonperanich.com` |
| `dav.prestonperanich.com` | Radicale (Calendar & contacts sync) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | - |
| `docuseal.prestonperanich.com` | DocuSeal (Document signing) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://docuseal.prestonperanich.com` |
| `feedme-grafana.prestonperanich.com` | FeedMe Grafana (Metrics & dashboards) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://feedme-grafana.prestonperanich.com/api/health` |
| `git-broker.prestonperanich.com` | Git Token Broker (Scoped Git approval queue) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://git-broker.prestonperanich.com/login` |
| `gitea.prestonperanich.com` | Gitea (Self-hosted git) | LAN + Tailnet (Router Caddy) | `10.0.0.1` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://gitea.prestonperanich.com` |
| `grafana.prestonperanich.com` | Grafana (Metrics, logs & alerts), Alertmanager (Alert routing & silences) | LAN + Tailnet (Router Caddy) | `10.0.0.1` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://grafana.prestonperanich.com` |
| `hass.prestonperanich.com` | Home Assistant (Home automation) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://hass.prestonperanich.com` |
| `headplane.prestonperanich.com` | Headplane (Tailnet admin (Headscale)) | LAN + Tailnet (Router Caddy) | `10.0.0.1` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://headplane.prestonperanich.com` |
| `hermes.prestonperanich.com` | Hermes (Coding coordinator) | LAN + Tailnet (pp-ms1 split-horizon) | `10.0.0.50` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://hermes.prestonperanich.com/api/status` |
| `home.prestonperanich.com` | Homepage dashboard | LAN + Tailnet (Router Caddy) | `10.0.0.1` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://home.prestonperanich.com` |
| `hs.prestonperanich.com` | Headscale control plane | Public WAN :9443 + LAN | `10.0.0.1` | Gray-cloud DDNS :9443 | `https://hs.prestonperanich.com:9443/health` |
| `immich.prestonperanich.com` | Immich (Photo & video backup) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://immich.prestonperanich.com` |
| `jellyfin.prestonperanich.com` | Jellyfin (Movies, TV & music streaming) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://jellyfin.prestonperanich.com` |
| `navidrome.prestonperanich.com` | Navidrome (Music server) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://navidrome.prestonperanich.com` |
| `nextcloud.prestonperanich.com` | Nextcloud (File sync & collaboration) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://nextcloud.prestonperanich.com` |
| `ntopng.prestonperanich.com` | ntopng (Network monitoring) | LAN + Tailnet (Router Caddy) | `10.0.0.1` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://ntopng.prestonperanich.com` |
| `opencloud.prestonperanich.com` | OpenCloud (File sync) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://opencloud.prestonperanich.com` |
| `pages.prestonperanich.com` | FeedMe Docs (Architecture & reference docs) | LAN + Tailnet (Router Caddy) | `10.0.0.1` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://pages.prestonperanich.com/.well-known/git-pages-health` |
| `paperless.prestonperanich.com` | Paperless (Document archive & OCR) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://paperless.prestonperanich.com` |
| `prestonperanich.com` | Personal site | Public + LAN (Tunnel + Caddy) | - | Tunnel -&gt; `http://localhost:8224` | `https://prestonperanich.com` |
| `scan.prestonperanich.com` | Scan (Network scanner (Canon TR4500)) | LAN + Tailnet (pp-nas1 split-horizon) | `10.0.0.105` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://scan.prestonperanich.com (auth)` |
| `sunshine.prestonperanich.com` | Sunshine (Game streaming host (pp-wd1)) | LAN + Tailnet (Router Caddy) | `10.0.0.1` | AAAA -&gt; `fd7a:115c:a1e0::1` | - |
| `unifi.prestonperanich.com` | Unifi (Network controller) | LAN + Tailnet (Router Caddy) | `10.0.0.1` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://unifi.prestonperanich.com` |
| `vault-admin.prestonperanich.com` | Vaultwarden Admin (Admin panel (internal only)) | LAN + Tailnet (Router Caddy) | `10.0.0.1` | AAAA -&gt; `fd7a:115c:a1e0::1` | `https://vault-admin.prestonperanich.com` |
| `vault.prestonperanich.com` | Vaultwarden (Password manager) | Public + LAN (Tunnel + Caddy) | - | Tunnel -&gt; `http://localhost:8223` | `https://vault.prestonperanich.com` |
| `www.prestonperanich.com` | Redirect to apex | Public + LAN (Tunnel + Caddy) | - | Tunnel -&gt; `http://localhost:8224` | - |

### Extra Local DNS and Mail TXT Records

| Type | Name | Target / Value |
| --- | --- | --- |
| `CNAME` | `pp-wsl1.home.arpa` | `pp-wd1.home.arpa` |
| `TXT` | `_dmarc.prestonperanich.com` | `v=DMARC1; p=none; rua=mailto:dmarc@prestonperanich.com` |
| `TXT` | `default._domainkey.prestonperanich.com` | `v=DKIM1; k=rsa; p=MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAvnCJ3Oc30P1xR61+fsYkatoEMjENrhXyBCmb6rddMf/6ugdihRoEtZpveJtg/CNtgWx7DZOOMSMhY0vWSKlOXSvC+C8v7zZNIYLTtxMyWqnOu0MtMJvuO+YZVxR9ZmF4vzR3SAWbDw+NTza16Xt2LEjVO1sjlBdhLVPaLNkRRec/86pxsXiD+8BPIaBZV3TziCIHwEkH288xnUG6CB/vNZXBA9nV9NEG78rxXTx4fX6ZGa7VUu5IWxf1RGt6efbKUWMW9C5fJQVFn2lN+KuJI9nwePygSBI7T08tZs+B4KB3XHOXBFDJ9tf3Ah4jksrNxFilFoUjbC2Hd9VqT2NNFQIDAQAB` |
| `TXT` | `prestonperanich.com` | `v=spf1 include:_spf.resend.com ~all` |

### Proxy Canary

| Server Name | Probe URL |
| --- | --- |
| `jellyfin.prestonperanich.com` | `https://[fd7a:115c:a1e0::1]/web/` |

## Headscale ACL Policy

| # | Action | Protocol | Source | Destination |
| --- | --- | --- | --- | --- |
| 1 | `accept` | `any` | `tag:admin` | `*:*` |
| 2 | `accept` | `any` | `tag:agent-host` | `tag:router:22`, `tag:router:53`, `tag:router:443`, `tag:nas:22`, `tag:nas:443`, `tag:dev:22` |
| 3 | `accept` | `any` | `tag:mobile` | `tag:admin:7297`, `tag:agent-host:443`, `tag:agent-host:7297`, `tag:agent-host:7298`, `tag:router:53`, `tag:router:443`, `tag:router:7297`, `tag:nas:443`, `tag:nas:7297`, `tag:dev:7297`, `tag:dev:7298` |
| 4 | `accept` | `any` | `tag:dev` | `tag:router:53`, `tag:router:8444` |
| 5 | `accept` | `any` | `tag:iot`, `tag:server` | `tag:router:53` |
| 6 | `accept` | `tcp` | `tag:router` | `tag:nas:22`, `tag:nas:443`, `tag:agent-host:443` |
| 7 | `accept` | `tcp` | `tag:agent-host`, `tag:dev` | `tag:nas:8181`, `tag:nas:9095` |
| 8 | `accept` | `tcp` | `tag:agent-host` | `100.64.0.4:7297` |
| 9 | `accept` | `tcp` | `tag:agent-host`, `tag:dev` | `tag:nas:9488`, `tag:nas:9489` |

### Tag Owners and Groups

| Kind | Name | Members / Owners |
| --- | --- | --- |
| Group | `group:admin` | `pperanich@` |
| Tag | `tag:admin` | `group:admin` |
| Tag | `tag:agent-host` | `group:admin` |
| Tag | `tag:dev` | `group:admin` |
| Tag | `tag:iot` | `group:admin` |
| Tag | `tag:mobile` | `group:admin` |
| Tag | `tag:nas` | `group:admin` |
| Tag | `tag:router` | `group:admin` |
| Tag | `tag:server` | `group:admin` |

## VLAN Segments and DHCP Reservations

| Segment | VLAN | Subnet | DHCP Range | Isolation | mDNS | Allowed From | Allowed To |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `main` | `10` | `10.0.0.0/24` | `10.0.0.100 - 10.0.0.200` | `none` | no | - | - |
| `iot` | `20` | `10.0.20.0/24` | `10.0.20.100 - 10.0.20.200` | `internet` | yes | `main` | - |
| `guest` | `30` | `10.0.30.0/24` | `10.0.30.100 - 10.0.30.200` | `full` | no | - | - |

### DHCP Reservations

| Hostname | Segment | IP Address | MAC Address |
| --- | --- | --- | --- |
| `pp-ms1` | `main` | `10.0.0.50` | `36:a8:87:5a:40:38` |
| `pp-nas1` | `main` | `10.0.0.105` | `b2:96:cc:f4:c8:bc` |
| `pp-printer1` | `iot` | `10.0.20.50` | `f8:a2:6d:00:6c:b2` |
| `pp-tv1` | `main` | `10.0.0.100` | `64:cb:e9:19:70:44` |
| `pp-wd1` | `main` | `10.0.0.117` | `18:26:49:40:7d:56` |
