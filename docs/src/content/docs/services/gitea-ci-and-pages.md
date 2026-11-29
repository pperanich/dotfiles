---
title: Gitea, CI, and Git Pages
description: Self-hosted Gitea on pp-router1, pp-wsl1 Actions runners with KVM and sccache WebDAV, and publishing static sites to pages.prestonperanich.com.
---

Code hosting, CI runners, and static documentation hosting span two nodes: `pp-router1` runs Gitea (`modules/services/gitea.nix`) and `git-pages` (`modules/services/git-pages.nix`), while `pp-wsl1` executes Gitea Actions jobs (`modules/services/gitea-runner.nix`) with KVM virtualization and a shared `sccache` WebDAV cache.

Both Gitea and `git-pages` are private to LAN and Tailnet (`pp-ts`); neither is exposed through the Cloudflare Tunnel. See [Service and System Options](/reference/generated/options-services/) for all module options.

## Gitea (`gitea.prestonperanich.com`)

Configured on `pp-router1` via `my.gitea`:

- **Runtime & Storage**: Listens on `127.0.0.1:3001`, backed by SQLite3 under `/var/lib/gitea` with `lfs.enable = true`. Router Caddy (`machines/pp-router1/caddy.nix`) fronts TLS with `request_body { max_size 5G }` and `X-Forwarded-Proto {scheme}`.
- **Access & Privacy**: `DISABLE_REGISTRATION = true`, `REQUIRE_SIGNIN_VIEW = true`, `DEFAULT_KEEP_EMAIL_PRIVATE = true`, `OFFLINE_MODE = true`, `COOKIE_SECURE = true`, and `DEFAULT_THEME = "gitea-dark"`. Actions are enabled with `DEFAULT_ACTIONS_URL = "github"` so bare `uses: actions/checkout@v4` resolves against GitHub.
- **SSH (`git@gitea.prestonperanich.com`)**: `START_SSH_SERVER = false`. System `sshd` handles `Match User git` with `AuthorizedKeysFile /var/lib/gitea/.ssh/authorized_keys` (public-key only, forced `gitea serv` per key, no TTY or forwarding).
- **Mail**: Relays via local Stalwart (`127.0.0.1:25`) with `FROM = "Gitea <gitea@prestonperanich.com>"`.
- **Declarative Admin Bootstrap**: `gitea-admin-bootstrap.service` reads `gitea-admin-password` via `LoadCredential` (`password:/run/secrets/...`), creates `pperanich` on first boot, and idempotently resets the password to match the sops secret on subsequent boots.

## Gitea Actions Runner (`pp-wsl1`)

`pp-wsl1` configures `my.giteaRunner` (`modules/services/gitea-runner.nix`, wrapping `services.gitea-actions-runner`) against `https://gitea.prestonperanich.com` via `tokenSecret = "gitea-runner-token"`:

| Setting                   | Value on `pp-wsl1`                                                                                             | Purpose                                                                         |
| ------------------------- | -------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `capacity`                | `4`                                                                                                            | Max concurrent jobs                                                             |
| Default labels            | `ubuntu-latest`, `ubuntu-24.04` (Docker), `native:host`                                                        | Docker uses `docker.gitea.com/runner-images:*`; `native` runs directly on NixOS |
| `hostPackages` (`native`) | `bash`, `coreutils`, `curl`, `gawk`, `git-pages-cli`, `gitMinimal`, `gnused`, `nix`, `nodejs`, `wget`          | Enables `nix build` and `git-pages-cli` without containers                      |
| `envs`                    | `CARGO_BUILD_JOBS = "6"`, `RUST_MIN_STACK = "16777216"`, `SCCACHE_WEBDAV_ENDPOINT = "http://172.17.0.1:4227/"` | Caps Rust build parallelism per job and points `sccache` at host WebDAV         |
| `containerPrivileged`     | `true`                                                                                                         | Required by `gitea-runner` before `--device /dev/kvm` takes effect              |
| `containerOptions`        | `--device /dev/kvm --volume /var/cache/feedme-seed-corpus:/cache/feedme-seed-corpus`                           | Passes KVM and pre-seeded corpus (~740 MB) into job containers                  |
| `validVolumes`            | `[ "/var/cache/feedme-seed-corpus" ]`                                                                          | Whitelists host mount (`0777` via `systemd.tmpfiles.rules`)                     |

### `sccache` WebDAV Cache

`sccache-webdav.service` on `pp-wsl1` runs `dufs` as system user `sccache` bound strictly to `docker0` (`172.17.0.1:4227`, `--allow-all /var/cache/feedme-sccache`, ordered after `docker.service`).

Jobs opt in explicitly by setting `RUSTC_WRAPPER: sccache` (leaving `SCCACHE_WEBDAV_ENDPOINT` inherited from the runner):

```yaml
env:
  RUSTC_WRAPPER: sccache
```

A daily `sccache-webdav-prune` timer checks `/var/cache/feedme-sccache`; when usage exceeds `30 GiB`, it deletes oldest-atime files until usage drops to `25 GiB` and cleans empty directories. See [pp-wsl1](/hosts/pp-wsl1/) for WSL networking and runner isolation details.

## Git Pages (`pages.prestonperanich.com`)

Self-hosted static documentation and project sites powered by `git-pages` on `pp-router1` (`modules/services/git-pages.nix`), listening on `127.0.0.1:3020` (Prometheus metrics on `127.0.0.1:3022`, `caddyPort = null`).

### URL Layout

`pp-router1` runs `my.gitPages` in single-owner mode (`owner = "pperanich"`), serving every repository under one hostname without a username subdomain:

| Site         | URL                                         | Matching Gitea Repository                                |
| ------------ | ------------------------------------------- | -------------------------------------------------------- |
| Project docs | `https://pages.prestonperanich.com/<repo>/` | `https://gitea.prestonperanich.com/pperanich/<repo>.git` |
| Root index   | `https://pages.prestonperanich.com/`        | `https://gitea.prestonperanich.com/pperanich/pages.git`  |

Adding a new repository's docs requires no NixOS, Caddy, or DNS changes — just publish from Gitea Actions. Setting `my.gitPages.owner = null` switches the module back to multi-owner wildcard routing (`https://<owner>.pages.prestonperanich.com/<repo>/`).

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
