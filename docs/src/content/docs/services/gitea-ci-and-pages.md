---
title: Gitea, CI, and Git Pages
description: Self-hosted Gitea on pp-router1, multi-OS Actions runners across pp-wsl1 (Linux), pp-ms1 (macOS), and pp-wd1 (Windows), and publishing static sites to pages.prestonperanich.com.
---

Code hosting, CI runners, and static documentation hosting span the fleet: `pp-router1` runs Gitea (`modules/services/gitea.nix`) and `git-pages` (`modules/services/git-pages.nix`), while `pp-wsl1` (Linux/Docker/KVM), `pp-ms1` (macOS Apple Silicon), and `pp-wd1` (Windows) execute Gitea Actions jobs.

Both Gitea and `pages.prestonperanich.com` stay private to LAN and Tailnet (`pp-ts`). Read-only external browsing of `git-pages` is exposed separately at `https://share.prestonperanich.com` via Cloudflare Tunnel + declarative Cloudflare Access (`machines/pp-router1/tunnel-apps.nix`). See [Service and System Options](/reference/generated/options-services/) for all module options.

## Gitea (`gitea.prestonperanich.com`)

Configured on `pp-router1` via `my.gitea`:

- **Runtime & Storage**: Listens on `127.0.0.1:3001`, backed by SQLite3 under `/var/lib/gitea` with `lfs.enable = true`. Router Caddy (`machines/pp-router1/caddy.nix`) fronts TLS with `request_body { max_size 5G }` and `X-Forwarded-Proto {scheme}`.
- **Access & Privacy**: `DISABLE_REGISTRATION = true`, `REQUIRE_SIGNIN_VIEW = true`, `DEFAULT_KEEP_EMAIL_PRIVATE = true`, `OFFLINE_MODE = true`, `COOKIE_SECURE = true`, and `DEFAULT_THEME = "gitea-dark"`. Actions are enabled with `DEFAULT_ACTIONS_URL = "github"` so bare `uses: actions/checkout@v4` resolves against GitHub.
- **SSH (`git@gitea.prestonperanich.com`)**: `START_SSH_SERVER = false`. System `sshd` handles `Match User git` with `AuthorizedKeysFile /var/lib/gitea/.ssh/authorized_keys` (public-key only, forced `gitea serv` per key, no TTY or forwarding).
- **Mail**: Relays via local Stalwart (`127.0.0.1:25`) with `FROM = "Gitea <gitea@prestonperanich.com>"`.
- **Declarative Admin Bootstrap**: `gitea-admin-bootstrap.service` reads `gitea-admin-password` via `LoadCredential` (`password:/run/secrets/...`), creates `pperanich` on first boot, and idempotently resets the password to match the sops secret on subsequent boots.

## Gitea Actions Runners

| Host            | OS / Arch            | Isolation & Service Model                                                                         | Labels                                                      | Capacity |
| --------------- | -------------------- | ------------------------------------------------------------------------------------------------- | ----------------------------------------------------------- | -------- |
| `pp-wsl1`       | NixOS `x86_64-linux` | `gitea-runner` (`DynamicUser`, `/var/lib/private/gitea-runner/pp-wsl1`, systemd)                  | `ubuntu-latest`, `ubuntu-24.04` (Docker+KVM), `native:host` | `8`      |
| `pp-ms1`        | macOS `aarch64`      | `_gitea-runner` (UID/GID `503`, hidden, `_developer`, `0700 /var/lib/gitea-runner`, `user/503`)   | `macos-arm64:host`, `macos-latest:host`, `darwin:host`      | `1`      |
| `pp-ms1` (Tart) | macOS `aarch64` VM   | `feedme-ios-gui` Tart VM (guest `Aqua` `gui/501`, key-only SSH, `com.feedme.tart-ios-gui`)        | `pp-ms1-ios-gui:host` (repo-scoped `pperanich/feed-me`)     | `1`      |
| `pp-wd1`        | Windows `x86_64`     | `.\gitea-runner` (non-admin local user, exclusive ACL on `C:\gitea-runner`, NSSM Windows Service) | `windows-x64:host`, `windows-latest:host`                   | `1`      |

### Linux Runner (`pp-wsl1`)

`pp-wsl1` configures `my.giteaRunner` (`modules/services/gitea-runner.nix`, wrapping `services.gitea-actions-runner`) against `https://gitea.prestonperanich.com` via `tokenSecret = "gitea-runner-token"`:

| Setting                   | Value on `pp-wsl1`                                                                                                                        | Purpose                                                                                                   |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| `capacity`                | `8`                                                                                                                                       | Max concurrent jobs                                                                                       |
| Default labels            | `ubuntu-latest`, `ubuntu-24.04` (Docker), `native:host`                                                                                   | Docker uses `docker.gitea.com/runner-images:*`; `native` runs directly on NixOS                           |
| `hostPackages` (`native`) | `bash`, `coreutils`, `curl`, `gawk`, `git-pages-cli`, `gitMinimal`, `gnused`, `nix`, `nodejs`, `wget`                                     | Enables `nix build` and `git-pages-cli` without containers                                                |
| `envs`                    | `CARGO_BUILD_JOBS = "3"`, `CARGO_INCREMENTAL = "0"`, `RUST_MIN_STACK = "16777216"`, `SCCACHE_WEBDAV_ENDPOINT = "http://172.17.0.1:4227/"` | Caps Rust build parallelism per job and points `sccache` at host WebDAV                                   |
| `containerPrivileged`     | `true`                                                                                                                                    | Required by `gitea-runner` before `--device /dev/kvm` takes effect                                        |
| `containerOptions`        | `--device /dev/kvm --shm-size=2g --volume /var/cache/feedme-seed-corpus:/cache/feedme-seed-corpus`                                        | Passes KVM, 2 GiB `/dev/shm` for Playwright/Chromium, and pre-seeded corpus (~740 MB) into job containers |
| `validVolumes`            | `[ "/var/cache/feedme-seed-corpus" ]`                                                                                                     | Whitelists host mount (`0777` via `systemd.tmpfiles.rules`)                                               |

### macOS Runner (`pp-ms1`)

`pp-ms1` uses `flake.modules.darwin.giteaRunner` (`modules/services/gitea-runner.nix`):

- **Dedicated hidden user (`_gitea-runner`, UID/GID `503`)**: Excluded from `staff` and `admin`, added only to Apple's `_developer` group, with private `0700 /var/lib/gitea-runner`. Isolated from both `pperanich` (`~/.ssh`, SOPS keys, Apple signing Keychain) and `hermes` (`~hermes/.hermes`, OAuth tokens), and unaffected by `hermes`'s `pf` egress rules so it reaches `https://gitea.prestonperanich.com` directly.
- **`user/503` Background launchd domain**: Bootstrapped at boot by `org.nixos.gitea-runner-primer` into `user/503` (`LimitLoadToSessionType = "Background"`). Running in a per-user `Background` domain gives jobs access to headless `CoreSimulatorService` (`xcrun simctl`) without needing a second macOS auto-login session. `capacity` stays at `1` so concurrent Xcode jobs never collide on shared DerivedData or named simulator devices.
- **Shared toolchains & local `sccache` WebDAV**: Shares read-only `/Applications/Xcode.app`, `/opt/homebrew/bin`, and `/Library/Android/sdk`, plus Nix packages (`bun`, `jq`, `mise`, `ripgrep`, `rustup`, `sccache`, `git-pages-cli`). `sccacheWebdav.enable = true` runs `dufs` on `127.0.0.1:4227` (`SCCACHE_WEBDAV_ENDPOINT = "http://127.0.0.1:4227/"`) with daily pruning (`20 GiB` -> `15 GiB`).
- **Trust boundary**: Bare-metal UID `503` isolation fits trusted private repositories (no hypervisor boundary against kernel/XPC privilege escalation, and persistent host state between jobs). If `pp-ms1` ever runs untrusted PRs, wrap macOS CI jobs in ephemeral Tart VMs (especially with `--stacked` ASIF overlays on macOS 27+), since macOS jobs only need Xcode/iOS Simulator rather than nested Docker or Android HVF.
- **iOS `XCUITest` Tart Aqua VM (`feedme-ios-gui`)**: Because `hermes` (`uid=502`) owns the host physical `Aqua` console on `pp-ms1`, `XCUITest`-dependent `feed-me` workflows (`ios-release` and `ios-nightly`) run inside a dedicated headless Tart macOS 27.2 VM (`feedme-ios-gui`, 6 CPUs / 10 GiB RAM) that auto-logs into its own guest `Aqua` session (`gui/501`). Host boot persistence uses `com.feedme.tart-ios-gui` (primed by `services.feedme.proxy.nonprodPrimer`), which unlocks `pperanich`'s `login.keychain-db` from `/run/secrets/pperanich-keychain-password` via `Security.framework` `ctypes` (never exposing the password in `ps` argv) before launching `tart run --no-graphics feedme-ios-gui`.

Enrollment on `pp-ms1`:

1. Copy a runner registration token from Gitea (**Site Administration -> Actions -> Runners**) and store it in `sops/machines/pp-ms1.yaml` from the clipboard:
   ```bash
   tok=$(pbpaste)
   sops --config sops/.sops.yaml set sops/machines/pp-ms1.yaml \
     '["gitea-runner-token"]' "$(jq -Rn --arg v "$tok" '$v')"
   unset tok
   ```
2. Set `my.giteaRunner.enable = true;` in `machines/pp-ms1/configuration.nix` and switch (`nh darwin switch . -H pp-ms1`).
3. Verify `sudo launchctl print user/503/org.nixos.gitea-runner` (`state = running`) and confirm isolation (`sudo -u _gitea-runner ls "$HOME"` returns `Permission denied`).

### Windows Runner (`pp-wd1`)

`pp-wd1` runs a native Windows host runner managed by [bin/install-windows-gitea-runner.ps1](/tooling/scripts-and-packages/):

- **Dedicated non-admin local user (`.\gitea-runner`)**: Created with a random 32-character password and `SeServiceLogonRight`, excluded from `Administrators`, with exclusive NTFS ACLs on `C:\gitea-runner` so jobs cannot read your personal Windows profile.
- **NSSM Windows Service (`GiteaRunner`)**: Wraps SHA-256-verified `gitea-runner.exe` (`v6.0.0`) with auto-start at boot, `10 MiB` online log rotation under `C:\gitea-runner\logs\`, local disk `sccache` (`C:\gitea-runner\cache\sccache`, `20G`), and `capacity = 1` (conservative default since `pp-wd1` shares CPU/RAM with `pp-wsl1` and Sunshine).
- **Workflow shell tip**: Pin `defaults.run.shell: pwsh` in Windows jobs (Git Bash is also exposed on the service `PATH` for POSIX steps).

Run once elevated on `pp-wd1` (paste the 40-character Gitea registration token at the hidden prompt, or pass `-FromClipboard`; ensure `bin/wsl-keepalive.ps1` has also disabled AC sleep):

```powershell
powershell -ExecutionPolicy Bypass -File .\bin\install-windows-gitea-runner.ps1 -InstallToolchains
```

### `sccache` WebDAV Cache

- **`pp-wsl1`**: `sccache-webdav.service` runs `dufs` as system user `sccache` bound strictly to `docker0` (`172.17.0.1:4227`, `--allow-all /var/cache/feedme-sccache`), pruned daily (`30 GiB` -> `25 GiB`).
- **`pp-ms1`**: `org.nixos.gitea-runner-sccache-webdav` runs `dufs` as `_gitea-runner` bound to `127.0.0.1:4227`, pruned daily (`20 GiB` -> `15 GiB`).

Jobs opt in explicitly by setting `RUSTC_WRAPPER: sccache` (leaving `SCCACHE_WEBDAV_ENDPOINT` inherited from the runner):

```yaml
env:
  RUSTC_WRAPPER: sccache
```

See [pp-wsl1](/hosts/pp-wsl1/) for WSL networking and runner isolation details.

## Git Pages (`pages.prestonperanich.com`)

Self-hosted static documentation and project sites powered by `git-pages` on `pp-router1` (`modules/services/git-pages.nix`), listening on `127.0.0.1:3020` (Prometheus metrics on `127.0.0.1:3022`, `caddyPort = null`).

### URL Layout

`pp-router1` runs `my.gitPages` in single-owner mode (`owner = "pperanich"`), serving every repository under one hostname without a username subdomain:

| Site         | URL                                         | Matching Gitea Repository                                |
| ------------ | ------------------------------------------- | -------------------------------------------------------- |
| Project docs | `https://pages.prestonperanich.com/<repo>/` | `https://gitea.prestonperanich.com/pperanich/<repo>.git` |
| Root index   | `https://pages.prestonperanich.com/`        | `https://gitea.prestonperanich.com/pperanich/pages.git`  |

Adding a new repository's docs requires no NixOS, Caddy, or DNS changes — just publish from Gitea Actions. Setting `my.gitPages.owner = null` switches the module back to multi-owner wildcard routing (`https://<owner>.pages.prestonperanich.com/<repo>/`).

#### Root Landing Page (`pperanich/pages`) and External Access (`share.prestonperanich.com`)

- **Automatic overview (`pperanich/pages`)**: A dedicated Gitea repository owns `https://pages.prestonperanich.com/`. Its scheduled `sync-sites` Action discovers every active site via Gitea's API + `/.git-pages/health`, opens a PR updating `sites.json` whenever active sites or metadata change, and queues CI-gated squash auto-merge into `main`; pushes to `main` rebuild and publish the root index page.
- **External family/guest access (`https://share.prestonperanich.com`)**: Declared in `machines/pp-router1/tunnel-apps.nix` on loopback `:8225`. Caddy enforces `GET`/`HEAD` only (`405` on write methods), blocks `/.git-pages/*`, rewrites `Host` to `pages.prestonperanich.com`, and sits behind Cloudflare Access managed by `cf-access-sync.service` (`modules/services/cloudflare-access.nix`) using the `pages-share-allowlist` JSON email array in `sops/machines/pp-router1.yaml`.

### Static Site Generator Base Paths

Because project sites live under `/<repo>/`, configure your generator's base path to match the repository name:

| Tool                 | Setting                                                  |
| -------------------- | -------------------------------------------------------- |
| Astro / Starlight    | `base: '/<repo>'` in `astro.config.mjs`                  |
| VitePress            | `base: '/<repo>/'` in `.vitepress/config.ts`             |
| Docusaurus           | `baseUrl: '/<repo>/'` in `docusaurus.config.js`          |
| Hugo                 | `baseURL = 'https://pages.prestonperanich.com/<repo>/'`  |
| MkDocs / Zensical    | `site_url = "https://pages.prestonperanich.com/<repo>/"` |
| mdBook / `cargo doc` | Works with relative paths out of the box                 |

### Limits and Runtime Defaults

- `maxSiteSize = "128MB"`: maximum published site or uploaded archive size.
- `maxManifestSize = "8MB"`: raised above `git-pages`'s `1MB` upstream default so large Rustdoc workspaces publish cleanly.
- `memoryMax = "512M"`: systemd cgroup cap from which `git-pages` derives `GOMEMLIMIT`.
- `auditCollect = true`: logs publication and deletion events with `X-Forwarded-For`.

### Authorization and `GIT_PAGES_TOKEN`

`git-pages` uses `authorization = "gitea"` with `allowed-repository-url-prefixes = ["https://gitea.prestonperanich.com/pperanich/"]`. On `PUT`, `PATCH`, or `DELETE`, `git-pages` reads `Forge-Authorization` and verifies against Gitea's API:

1. `GET /api/v1/repos/pperanich/<repo>` returns `permissions.push == true`.
2. `GET /api/v1/user` identifies the publishing user for the audit log.

Because Gitea's automatic `${{ github.token }}` is denied `/api/v1/user`, publishing uses a user-level Actions secret named `GIT_PAGES_TOKEN`:

1. In Gitea, open **Settings -> Applications -> Access Tokens**.
2. Generate a token with **Read** on `user` and **Read and Write** on `repository`.
3. Store it once as a user-level Actions secret named `GIT_PAGES_TOKEN` so every repository inherits it.

Test authorization non-destructively with `Dry-Run: yes` (expect `200 OK` with `dry-run ok`):

```bash
curl -i -X PUT \
  -H "Dry-Run: yes" \
  -H "Forge-Authorization: token <TOKEN>" \
  -H "Content-Type: application/x-tar" \
  "https://pages.prestonperanich.com/<repo>/"
```

### Publishing Recipes

#### Option 1: Zero-Dependency `tar` + `curl` (Docker or `native`)

```yaml
name: Publish Docs
on:
  push:
    branches: [main]

jobs:
  docs:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Build docs
        run: |
          mkdir -p dist
          cp -r docs/* dist/
      - name: Publish to git-pages
        env:
          TOKEN: ${{ secrets.GIT_PAGES_TOKEN || github.token }}
        run: |
          tar -cf site.tar -C dist .
          curl --fail-with-body -X PUT \
            -H "Forge-Authorization: token ${TOKEN}" \
            -H "Content-Type: application/x-tar" \
            --data-binary @site.tar \
            "https://pages.prestonperanich.com/${{ github.event.repository.name }}/"
```

#### Option 2: `git-pages-cli` on `native`

`git-pages-cli` is pre-installed in `pp-wsl1`'s `native:host` `hostPackages`:

```yaml
jobs:
  docs:
    runs-on: native
    steps:
      - uses: actions/checkout@v4
      - run: nix build .#docs -o dist
      - name: Publish to git-pages
        env:
          GIT_PAGES_TOKEN: ${{ secrets.GIT_PAGES_TOKEN || github.token }}
        run: |
          git-pages-cli \
            "https://pages.prestonperanich.com/${{ github.event.repository.name }}/" \
            --upload-dir dist \
            --pretty-urls \
            --comment "${{ github.sha }}"
```

#### Option 3: Official `git-pages/action`

```yaml
- uses: https://codeberg.org/git-pages/action@v2
  with:
    site: https://pages.prestonperanich.com/${{ github.event.repository.name }}/
    token: ${{ secrets.GIT_PAGES_TOKEN || github.token }}
    source: dist/
    strict: true
    pretty-urls: true
    comment: ${{ github.sha }}
```

#### This Repository's Starlight Workflow (`.gitea/workflows/docs.yml`)

This repository builds its Astro Starlight site with `bun` (`oven-sh/setup-bun@v2` pinned via `docs/package.json`), runs `bun run check`, builds with `DOCS_SITE` and `DOCS_BASE` set dynamically from `${{ github.event.repository.name }}`, and uploads `docs/dist` with `tar` + `curl`:

```yaml
- uses: oven-sh/setup-bun@v2
  with:
    bun-version-file: docs/package.json
- name: Install docs dependencies
  working-directory: docs
  run: bun install --frozen-lockfile
- name: Check Starlight docs hygiene
  working-directory: docs
  run: bun run check
- name: Build Starlight docs
  working-directory: docs
  env:
    DOCS_SITE: https://pages.prestonperanich.com/${{ github.event.repository.name }}/
    DOCS_BASE: /${{ github.event.repository.name }}
  run: bun run build
- name: Publish to git-pages
  env:
    TOKEN: ${{ secrets.GIT_PAGES_TOKEN || github.token }}
  run: |
    tar -cf /tmp/site.tar -C docs/dist .
    curl --fail-with-body -X PUT \
      -H "Forge-Authorization: token ${TOKEN}" \
      -H "Content-Type: application/x-tar" \
      --data-binary @/tmp/site.tar \
      "https://pages.prestonperanich.com/${{ github.event.repository.name }}/"
```

### Unpublishing and Site Features

- **Unpublish a site**:
  ```bash
  curl --fail-with-body -X DELETE \
    -H "Forge-Authorization: token <TOKEN>" \
    "https://pages.prestonperanich.com/<repo>/"
  ```
- **Redirects (`_redirects`)**: Place a Netlify-style `_redirects` file in the site root (for example `/* /index.html 200` for SPA routing, or legacy path mappings as in `docs/public/_redirects`).
- **Custom 404**: Place `404.html` in the site root.
- **Health endpoints**: Each published site responds `200 ok` at `/.git-pages/health`; router Blackbox probes `https://pages.prestonperanich.com/.well-known/git-pages-health` for TLS and vhost health.

### Operations and Troubleshooting

| Concern                              | Location / Command                                                                               |
| ------------------------------------ | ------------------------------------------------------------------------------------------------ |
| Service status & logs (`pp-router1`) | `systemctl status git-pages`, `journalctl -u git-pages -f` (shipped to Loki)                     |
| Prometheus metrics                   | `127.0.0.1:3022/metrics` (`job="git-pages"`, auto-wired into `my.observability`)                 |
| State & backups                      | `/var/lib/private/git-pages/data` (`DynamicUser = true`), backed up nightly by Borg and Restic   |
| Runner status (`pp-wsl1`)            | `systemctl status 'gitea-runner-pp\x2dwsl1' sccache-webdav`                                      |
| `401`/`403` on publish               | Confirm `GIT_PAGES_TOKEN` has Read `user` + Read/Write `repository` and test with `Dry-Run: yes` |
| Manifest upload rejected             | Check `my.gitPages.maxManifestSize` (currently `8MB`) and `maxSiteSize` (`128MB`)                |
