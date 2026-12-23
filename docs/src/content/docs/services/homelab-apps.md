---
title: Homelab Apps
description: Operational notes for Vaultwarden, Stalwart mail, scanservjs and Paperless, Radicale, Nextcloud vs OpenCloud, media apps, Home Assistant, DocuSeal, Sunshine, webOS, and feed-me.
---

User-facing services run either on `pp-router1` (`127.0.0.1` behind router Caddy) or on `pp-nas1` (`127.0.0.1` behind split-horizon NAS Caddy with `openFirewall = false`). See [Networking and Exposure](/architecture/networking-and-exposure/), [Exposed Services and Vhosts](/reference/generated/fleet-inventory/#exposed-services-and-vhosts), and [Service and System Options](/reference/generated/options-services/) for the generated vhost matrix and option reference.

## Security and Outbound Mail

### Vaultwarden (`vault.prestonperanich.com`, `vault-admin.prestonperanich.com`)

`modules/services/vaultwarden.nix` binds `127.0.0.1:8222` with `SIGNUPS_ALLOWED = false`, `LOGIN_RATELIMIT_SECONDS = 60`, and `LOGIN_RATELIMIT_MAX_BURST = 5`.

- **Hybrid exposure**: `vault.prestonperanich.com` routes through Cloudflare Tunnel (`http://localhost:8223`) with CrowdSec Caddy bouncer enabled; Caddy blocks `/admin*` with `403`. Full admin access is restricted to LAN/Tailnet via `vault-admin.prestonperanich.com`.
- **Argon2id admin token**: `vaultwarden-admin-hash.service` hashes the plaintext `vaultwarden-admin-token` sops secret into `/run/vaultwarden-admin-token.env` before `vaultwarden.service` starts.
- **Workstation CLI**: `flake.modules.homeManager.vaultwarden` installs `bitwarden-cli`.

### Stalwart + Resend (`pp-router1`)

`modules/services/stalwart.nix` runs `pkgs.stalwart_0_15` (`stateVersion = "26.05"`, state directory `/var/lib/stalwart`, user `stalwart`; legacy `/var/lib/stalwart-mail` is obsolete).

- **Loopback relay only**: Listens solely on `127.0.0.1:25` (`ehlo.reject-non-fqdn = false`) so Alertmanager, Gitea, and Vaultwarden submit mail without auth or TLS, and relays outbound mail to `smtp.resend.com:587` (STARTTLS, username `resend`, `LoadCredential = "relay-token"`).
- **DNS authentication**: `machines/pp-router1/caddy.nix` publishes Cloudflare `TXT` records for SPF (`v=spf1 include:_spf.resend.com ~all`), DMARC (`_dmarc`), and Resend DKIM (`default._domainkey`).

## Document Pipeline

### `scanservjs` + Paperless (`scan.prestonperanich.com`, `paperless.prestonperanich.com`)

- **`scanservjs`** (`modules/services/scanservjs.nix`, `127.0.0.1:8080`): Disables mDNS auto-discovery (`discovery = false`) and pins `Canon TR4500` at `http://10.0.20.50/eSCL` (IoT VLAN Kea reservation). Writes scans to `/tank/scans` (`0750`). NAS Caddy fronts `scan.prestonperanich.com` with `basic_auth` (`SCANSERVJS_PASSWORD_HASH`); Blackbox probes it with `http_401`.
- **Paperless-ngx** (`modules/services/paperless.nix`, `127.0.0.1:28981`): Runs with `paperless` in the `scanservjs` group, consuming `/tank/scans/paperless` (`consumptionDirIsPublic = true`, `PAPERLESS_OCR_LANGUAGE = "eng"`, `tesseractLanguages = null`, `1G` Caddy upload limit, `PAPERLESS_URL = "https://paperless.prestonperanich.com"`).

### DocuSeal (`docuseal.prestonperanich.com`)

`modules/services/docuseal.nix` binds `127.0.0.1:3000` with `DynamicUser = true`, `LoadCredential = "secret-key-base:..."`, a `1G` upload cap, and `extraConfig.BINDING = cfg.address` (required because Rails 6+ ignores `HOST` in favor of `BINDING`).

## Sync and Productivity

### Radicale (`dav.prestonperanich.com`)

`modules/services/radicale.nix` binds `127.0.0.1:5232` with data under `/tank/appdata/radicale`.

- Requires `PrivateUsers = lib.mkForce false` so the service can traverse ZFS `/tank` ownership cleanly.
- Uses `auth.type = "http_x_remote_user"` and `web.type = "none"`. NAS Caddy enforces `basic_auth` (`RADICALE_PASSWORD_HASH`), injects `header_up X-Remote-User {http.auth.user.id}`, and redirects `/.well-known/caldav` and `/.well-known/carddav` to `/` (`301`). Blackbox probes it with `http_401`.

### Nextcloud vs OpenCloud (`nextcloud.prestonperanich.com`, `opencloud.prestonperanich.com`)

Both run side-by-side on `pp-nas1` behind `16G` Caddy upload caps while evaluating OpenCloud as a lighter replacement:

| App                             | Bind             | Stack / State                                                                   | Key Operational Notes                                                                                                                                                                                    |
| ------------------------------- | ---------------- | ------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Nextcloud** (`nextcloud.nix`) | `127.0.0.1:8088` | `nextcloud35`, Nginx + PHP-FPM + PostgreSQL + Redis (`/tank/appdata/nextcloud`) | `trustedProxies = [ "127.0.0.1" "::1" ]`, HEIC previews enabled. Must upgrade **one major version per deploy**. Reset passwords with `nextcloud-occ user:resetpassword admin`.                           |
| **OpenCloud** (`opencloud.nix`) | `127.0.0.1:9200` | Single Go binary `opencloud-production` (`/tank/appdata/opencloud`)             | `OC_INSECURE = "true"`, `PROXY_TLS = "false"`, `IDM_ADMIN_PASSWORD` rendered via `opencloud-admin-pass`. Occupies ports `9100-9199` for debug endpoints (`node_exporter` on `pp-nas1` moves to `:9640`). |

## Media Stack (`pp-nas1`)

- **Immich (`immich.prestonperanich.com`, `:2283`)**: `/tank/appdata/immich`, hardware video transcoding enabled, ML container disabled (saves ~2 GB of PyTorch image weight), `50G` upload limit. Restic excludes `/tank/appdata/immich/{thumbs,encoded-video}`.
- **Jellyfin (`jellyfin.prestonperanich.com`, `:8096`)**: Hardware VA-API transcoding via `/dev/dri/renderD128` (`video`/`render` groups), reads `/tank/media/{movies,tv}`. Also serves as the `proxyCanary` target in Blackbox.
- **Navidrome (`navidrome.prestonperanich.com`, `:4533`)**: Reads `/tank/media/music` with Caddy `X-Forwarded-For` trusted proxy headers.
- **Audiobookshelf (`audiobookshelf.prestonperanich.com`, `:8000`)**: Reads `/tank/media/{audiobooks,podcasts}`, `10G` Caddy upload cap.

## Home Automation, Streaming, and Appliances

- **Home Assistant (`hass.prestonperanich.com`, `127.0.0.1:8123`)**: Data under `/tank/appdata/hass`, `trustedProxies = [ "127.0.0.1" "::1" ]`. Reaches IoT devices across VLANs via `main -> iot` firewall permit. `systemd.tmpfiles` pre-creates empty `automations.yaml`, `scenes.yaml`, and `scripts.yaml` so UI `!include` directives never drop HA into recovery mode.
- **Sunshine (`sunshine.prestonperanich.com`)**: Router Caddy proxies to `https://pp-wd1.home.arpa:47990` with `tls_insecure_skip_verify` and injects `Authorization: Basic {$CADDY_SECRET_SUNSHINE_BASIC_AUTH}` from sops `sunshine-basic-auth` so browser access does not prompt twice.
- **LG webOS (`webos-tv` + `webos-devmode-renew`)**:
  - From `pp-ml1`, `webos-tv` pairs `pp-tv1` (`prisoner`), installs the verified Moonlight `.ipk`, and retrieves `/var/luna/preferences/devmode_enabled`.
  - On `pp-nas1`, `modules/services/webos-devmode-renew.nix` runs weekly (`DynamicUser`, `LoadCredential = "session-token:..."`), calling `ResetDevModeSession.dev` + `CheckDevModeSession.dev` and failing if remaining time drops under `100h` so Prometheus/SystemdUnitFailed alerts fire before Dev Mode expires.

## Private Ops (`feed-me`)

`pp-nas1` imports the private `inputs.feed-me.nixosModules.feedmeOps` flake module (`services.feedmeOps`). It runs GlitchTip alongside its own Prometheus, Loki, and Grafana stack under `/tank/appdata/feedme`, dumps GlitchTip backups to `/tank/backups/feedme-glitchtip`, connects via a dedicated Cloudflare Tunnel (`feedme-nas-tunnel-token`), alerts via Resend (`pperanich+feedme@gmail.com`), and exports `config.services.feedmeOps.systemdUnits` into `my.logShipping.keepUnits`.

For private-input isolation guarantees on `feed-me`, see [Private Machines and Templates](/guides/private-machines/).
