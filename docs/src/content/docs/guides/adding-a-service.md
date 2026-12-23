---
title: Adding a Service
description: End-to-end checklist for adding a NixOS service module, exposing it via router, NAS split-horizon, or Cloudflare Tunnel, and wiring alerts and docs.
---

Use this checklist whenever adding a new self-hosted service across `modules/services/`, `pp-router1`, and `pp-nas1`.

## 1. Choose an Exposure Pathway

| Pathway                         | Where Service Runs         | DNS / Ingress Path                                                                                         | Use When                                                    |
| ------------------------------- | -------------------------- | ---------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| **A: Router-hosted internal**   | `pp-router1` (`127.0.0.1`) | Unbound `A -> 10.0.0.1` + Cloudflare `AAAA -> fd7a:115c:a1e0::1` + Router Caddy                            | Core network, Git, mail, or auth tools                      |
| **B: NAS split-horizon**        | `pp-nas1` (`127.0.0.1`)    | LAN: Unbound `A -> 10.0.0.105` -> NAS Caddy; Tailnet: Router `my.splitHorizonProxy` -> `pp-nas1.home.arpa` | Storage-heavy media, documents, or AI apps                  |
| **C: Public Cloudflare Tunnel** | `pp-router1` (`127.0.0.1`) | Cloudflare Tunnel `homelab` -> loopback Caddy (`http://:<port>`) + CrowdSec                                | Services that must work from untrusted networks without VPN |

See [Networking and Exposure](/architecture/networking-and-exposure/) for traffic diagrams.

## 2. Author the NixOS Module (`modules/services/<name>.nix`)

Follow [Authoring Modules](/tooling/authoring-modules/) so options appear automatically in [Service & System Options](/reference/generated/options-services/):

1. Export `flake.modules.nixos.<name>`.
2. Declare `options.my.<name>` with `enable`, `port`, `address = "127.0.0.1"`, `openFirewall = false`, and `nullOr str` options for any SOPS secret key names (with `assertions` gated on `cfg.enable`).
3. Render runtime secrets via `sops.templates` (with `restartUnits`) or `LoadCredential` (preferred for `DynamicUser = true` units).
4. **SQLite backups**: If the service stores state in SQLite, set `my.backup.sqliteDatabases.<name>` to the database path in the module, under the same `enable` condition as the service and guarded by `options ? my.backup.sqliteDatabases` (see `modules/services/gitea.nix`). The Google Drive job on `pp-nas1` reads ZFS snapshots and skips this list. For a service on `pp-router1`, also add its name and path to the list in `modules/flake-parts/backup-check.nix`, which fails when a registration goes missing.

## 3. Wire the Host and Exposure Pathway

### Pathway A: Router-Hosted Internal (`pp-router1`)

1. Import `modules.nixos.<name>` and enable `my.<name>` in `machines/pp-router1/configuration.nix`.
2. Add a Caddy vhost (`mkProxy "localhost:<port>"` or `mkVhost`) in `machines/pp-router1/caddy.nix`.
3. Add `"<sub>"` to `privateSubdomains` in `machines/pp-router1/caddy.nix` (populates both `my.cloudflareDns.records` `AAAA -> fd7a:115c:a1e0::1` and `my.headscale.extraRecords` `A`+`AAAA`).
4. Add `"<sub>"` to the router split-horizon list in `my.router.dns.extraLocalData` (`machines/pp-router1/configuration.nix`, `A -> 10.0.0.1`).
5. Add the systemd unit name to `my.observability.extraJournalUnits` (`machines/pp-router1/configuration.nix`) if it is not already in `modules/services/observability.nix`'s core list.

### Pathway B: NAS Split-Horizon (`pp-nas1` + `pp-router1`)

1. **On `pp-nas1` (`machines/pp-nas1/configuration.nix`)**:
   - Import `modules.nixos.<name>`, bind the backend to `127.0.0.1` (`openFirewall = false`), and configure `trustedProxies = [ "127.0.0.1" "::1" ]` if the app reads `X-Forwarded-For`.
   - Add the NAS Caddy vhost:
     ```nix
     "${mkSub "<svc>"}" = mkLocalProxy config.my.<svc>.port (mkUpload "1G");
     ```
   - Add the systemd unit (or `<svc>-.*` regex) to `my.logShipping.keepUnits` so Alloy ships logs to `10.0.0.1:3100`.
2. **On `pp-router1`**: Add one entry to `my.splitHorizonProxy.services` in `machines/pp-router1/caddy.nix` (`ms1` instead of `nas` for a service on `pp-ms1`):
   ```nix
   "${mkSub "<svc>"}" = nas;
   ```
   - The entry creates the Unbound `A` record, the Cloudflare `AAAA` record, the Headscale `A`+`AAAA` records, the Caddy re-proxy vhost, and the Blackbox probe. Do not also add the name to `privateSubdomains`, `extraLocalData`, or `httpTargets`.
   - Extend it as `nas // { ... }` when needed: `blackboxPath = "/healthz"` for a health path, `blackboxAuth = true` if the service answers `401` without a login, `giteaWebhook = true` if Gitea delivers webhooks to it.
   - Set upload caps on the NAS vhost only. Router Caddy has no body limit unless a vhost sets `request_body`.

### Pathway C: Public via Cloudflare Tunnel (`pp-router1`)

1. Add a loopback-only Caddy listener in `machines/pp-router1/caddy.nix` (blocking `/admin*` if the service has an admin UI):
   ```nix
   "http://:<port>" = {
     listenAddresses = [ "127.0.0.1" ];
     logFormat = mkLogFile "public-<svc>";
     extraConfig = ''
       ${lib.optionalString caddyCrowdsecEnabled "crowdsec"}
       reverse_proxy localhost:${toString config.my.<svc>.port} {
         header_up X-Forwarded-For {client_ip}
       }
     '';
   };
   ```
2. Add `"${mkSub "<svc>"}" = "http://localhost:<port>";` to `my.cloudflareTunnel.ingress` in `machines/pp-router1/configuration.nix`. Do **not** add the same FQDN to `my.cloudflareDns.records` — `cf-tunnel-dns-sync-on-change` creates and updates the tunnel `CNAME` automatically.
3. For hybrid access (like `vault-admin`), also expose an internal `mkVhost` + split-horizon `A` + `AAAA` on a dedicated internal subdomain.

## 4. Wire Monitoring and Dashboard

1. **Blackbox probe (`machines/pp-router1/configuration.nix`)**: Pathway B entries already have one. For pathways A and C, append `"https://${mkSub "<svc>"}"` (or health path) to `my.observability.blackbox.httpTargets`, or to `authHttpTargets` if the endpoint returns HTTP `401` Basic Auth. This enables `HttpProbeFailing` and `CertExpiringSoon`.
2. **Homepage dashboard (`machines/pp-router1/homepage.nix`)**: Add a `mkDashboardService` block under `Network`, `Media`, or `Services`.

## 5. Add Secrets, Regenerate Docs, and Deploy

```bash
# 1. Populate secrets in the target host's SOPS file
sops --config sops/.sops.yaml sops/machines/<host>.yaml

# 2. Regenerate reference docs & run flake checks
bin/gen-docs-reference.sh
nix fmt
nix flake check --no-build

# 3. Deploy NAS first (if NAS-hosted), then router
deploy --hostname pp-nas1.pp-ts .#pp-nas1
deploy --hostname pp-router1.pp-ts .#pp-router1
```

### Post-Deploy Verification

```bash
dig +short <svc>.prestonperanich.com @10.0.0.1      # Expect 10.0.0.1 (router) or 10.0.0.105 (NAS) on LAN
curl -Is https://<svc>.prestonperanich.com | head -n 5
```

Confirm the new target shows `UP` in Grafana (`Service Health`) and journal entries arrive in Loki (`Logs Overview`).
