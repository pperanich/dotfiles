---
title: Backups and Recovery
description: ZFS snapshots, router-to-NAS Borg, encrypted Restic to Google Drive, SQLite atomic snapshots, host onboarding, restores, and offline USB copies.
---

Fleet backups run across three layers on separate schedules:

| Layer                      | What                                                                                | Where                                                           | Schedule                       |
| -------------------------- | ----------------------------------------------------------------------------------- | --------------------------------------------------------------- | ------------------------------ |
| **ZFS snapshots (Sanoid)** | `rpool/tank`, `tank/appdata`, `tank/backups`, `rpool/home` on `pp-nas1`             | NAS pool (`pp-nas1`)                                            | Hourly, daily, monthly         |
| **Borg**                   | `pp-router1` state (Vaultwarden, Gitea, Headscale, UniFi backups, SQLite snapshots) | Append-only repo on `pp-nas1` (`/tank/backups/borg/pp-router1`) | `02:00`                        |
| **Restic to Google Drive** | Each Linux host's state, encrypted by Restic                                        | `restic-backups/<hostname>` in Google Drive                     | `04:00` (+ up to `45m` jitter) |

`pp-nas1` runs `postgresqlBackup` at `01:15` (writing compressed `all.sql.zstd` to `/tank/backups/postgres`), so the `04:00` Restic run carries both Postgres dumps and the router's `02:00` Borg repo off-site.

The Google Drive tier is configured in `modules/services/backup/restic-gdrive.nix` (`my.backup.googleDrive.enable`; options documented in [Service & System Options](/reference/generated/options-services/#mybackup)). `modules/services/backup/restic-gcs.nix` remains disabled in the repo ([decision 0004](/decisions/0004-google-drive-is-the-only-offsite-tier/)).

## Per-Host Coverage and Snapshots

- **`pp-nas1`**: Backs up `/tank`, `/var/lib`, and `/home` (excluding Immich thumbnails/transcodes and large films/TV directories). Before running Restic, it takes an atomic `zfs snapshot` across `rpool/tank`, `rpool/tank/appdata`, `rpool/tank/backups`, `rpool/var`, and `rpool/home` and reads from those snapshots so multi-file state is point-in-time consistent; it takes no `sqlite-snapshot` copies. It refuses to start unless a finished, non-empty Postgres dump (`all.sql.*`) newer than **26 hours** exists.
- **`pp-router1`**: Sends the same paths and excludes to Google Drive as its Borg job after `sqlite-snapshot` copies every database in `my.backup.sqliteDatabases` with `sqlite3 ... "VACUUM INTO"`. The Gitea, Headscale, observability (Grafana), and Vaultwarden modules each register their own database there when enabled. The excludes for live database files come from the same list, so a database that is not registered stays in the backup as a plain file if its directory is a backup path (`/var/lib/grafana` is not).
- **`pp-wsl1`**: Backs up `/home/pperanich` (excluding caches and build outputs).
- **`pp-rpi1`**: Imports the module; disabled until re-imaged.
- **`pp-ms1` (Darwin)**: Uses `modules/services/backup/darwin-restic-gdrive.nix` and `pkgs/restic-gdrive-darwin` (a CDHash-stable ad-hoc-signed `ResticGDriveBackup.app` TCC wrapper that invokes `/etc/restic-gdrive/run` at `04:15`). Runs `sqlite-snapshot` for `hermes`'s `state.db` before backing up `/var/backups/sqlite` and `~hermes/.hermes`, probes with lock-free `restic cat config` (`initialize = false`), prunes, and checks `2%`. Grant **Full Disk Access** to `/Library/Application Support/ResticGDriveBackup/ResticGDriveBackup.app` in System Settings if adding TCC-protected `~/Documents` paths.
- **`pp-ml1` (Darwin)**: Portable laptop; relies on git and cloud sync rather than scheduled Restic runs.

Every Restic run prunes to 7 daily, 4 weekly, and 12 monthly snapshots and verifies 2% of repository data (`restic check --read-data-subset=2%`).

## Monitoring

- Textfile metrics (`restic_last_success_timestamp_seconds{repo="gdrive"}`, `restic_snapshots_total{repo="gdrive"}`, and `restic_backup_configured`) feed Prometheus on hosts running `node_exporter` (`pp-router1`, `pp-nas1`).
- Alertmanager fires `ResticBackupStale` (after 48 hours without success), `ResticSnapshotsDropped` (snapshot count drop > 3 in two days), `BorgBackupStale`, and `SystemdUnitFailed`.
- Every enabled host also pings Healthchecks.io (`/start`, success, `/fail`) via `healthchecksPingUrlSecret`, which still alerts if `pp-router1` (Prometheus/Alertmanager) is offline or on `pp-wsl1` (no node exporter).

## Google Setup (Once)

All hosts share one Google Cloud project and Desktop OAuth client ([decision 0004](/decisions/0004-google-drive-is-the-only-offsite-tier/)), so any host's OAuth token can list or delete any host's files on Drive while each host's own Restic password keeps contents encrypted per host.

1. In Google Cloud Console, create the project (`pp-backup-nas1`) and enable the **Google Drive API**.
2. Under **Google Auth Platform -> Branding**, set app name `pp-backup`, support email, homepage `https://prestonperanich.com`, privacy policy `https://prestonperanich.com/privacy`, and authorized domain `prestonperanich.com` (do not upload a logo, which triggers brand review).
3. Under **Data access**, add `https://www.googleapis.com/auth/drive.file`, set Audience to **External**, and **Publish** the app (unpushed Testing apps expire refresh tokens after 7 days).
4. Create a **Desktop app** OAuth client and store its client ID and client secret in the password manager.

## Enable a host

1. On an admin Mac (`pp-ml1`, or `pp-ms1` with `SOPS_AGE_KEY_FILE=~/.config/sops/age/yubikey-identity.txt`), authorize the client for the host using base64url JSON (passing plain ID/secret arguments requests full-Drive access instead of `drive.file`):

   ```bash
   req=$(jq -nc --arg id '<client-id>' --arg secret '<client-secret>' \
     '{client_id: $id, client_secret: $secret, scope: "drive.file"}' | base64 | tr '+/' '-_' | tr -d '=\n')
   nix shell nixpkgs#rclone -c rclone authorize drive "$req"
   ```

   Store the resulting ini block as `rclone-gdrive-conf` in `sops/machines/<hostname>.yaml` without writing plaintext to disk (when passed a base64 blob, `rclone authorize` outputs a base64url `eyJ...` blob; base64-decode it and unwrap `.token` if present to get the one-line `{"access_token":...}` JSON):

   ```ini
   [gdrive]
   type = drive
   client_id = <client-id>
   client_secret = <client-secret>
   scope = drive.file
   token = <one-line JSON from rclone authorize>
   ```

2. Generate and store `restic-gdrive-password` (also save in the password manager and emergency sheet):

   ```bash
   openssl rand -base64 32 | tr -d '\n' | jq -Rs . | \
     sops --config sops/.sops.yaml set --value-stdin sops/machines/<hostname>.yaml '["restic-gdrive-password"]'
   ```

3. Create a Healthchecks.io check `gdrive-<hostname>` (period 1 day, grace 2 hours) and store its URL as `healthchecks-gdrive-ping-url`.
4. Enable `my.backup.googleDrive.enable = true` on the host and deploy it.
5. Initialize the Restic repository manually once (`initialize = false` prevents silently creating a blank repo on credential errors):

   ```bash
   ssh -t pperanich@<hostname>.pp-ts 'sudo restic-gdrive init'
   ```

6. Trigger and watch the first backup (the NAS initial upload is ~80 GB), then perform a test restore:

   ```bash
   ssh -t pperanich@<hostname>.pp-ts \
     'sudo systemctl start restic-backups-gdrive; journalctl -fu restic-backups-gdrive'
   ```

## Restore

On any enabled host, `restic-gdrive` wraps the repository, password, and rclone config:

```bash
sudo restic-gdrive snapshots
sudo restic-gdrive ls --recursive latest /tank/appdata/radicale
sudo restic-gdrive restore latest --target /tmp/restore --include /tank/backups/postgres
```

Verify restored files in scratch space (`sqlite3 <file> 'pragma integrity_check'`, `zstd -t` / `zstdcat ... | head`, or `cmp` against immutable files) before stopping the target service and copying data back.

If the host itself is gone, restore from an admin Mac by decrypting `rclone-gdrive-conf` and `restic-gdrive-password` from `sops/machines/<hostname>.yaml` (using `~/.config/sops/age/keys.txt` on `pp-ml1`, or `SOPS_AGE_KEY_FILE=~/.config/sops/age/yubikey-identity.txt` on `pp-ms1`), or from any machine using the credentials on your emergency sheet:

```bash
RCLONE_CONFIG=./rclone.conf RESTIC_PASSWORD_FILE=./restic-password \
  nix shell nixpkgs#restic nixpkgs#rclone -c restic -r rclone:gdrive:restic-backups/<hostname> snapshots
```

`pp-router1` state can also be restored over the LAN from Borg on `pp-nas1` without internet access:

```bash
ssh -t pperanich@pp-router1.pp-ts 'sudo borg-job-remote list'
```

## Vaultwarden Recovery and Export

Bitwarden clients (desktop, mobile, and browser extensions) keep an encrypted local cache of your vault. During a short `pp-router1` outage, locked (not logged-out) clients continue to read saved logins, TOTP codes, and passkeys offline without touching backups.

If `pp-router1` is down long-term and you need to migrate back to `bitwarden.com` or inspect the vault from Google Drive, `vaultwarden-recover` restores `/var/backups/sqlite/vaultwarden.sqlite3` and `/var/lib/vaultwarden` into an isolated `0700` temporary directory, checks `PRAGMA integrity_check`, and runs an ephemeral local `vaultwarden` on `127.0.0.1:8222`:

```bash
# On pp-ml1 (uses ~/.config/sops/age/keys.txt by default):
nix run .#vaultwarden-recover -- export --sops-file sops/machines/pp-router1.yaml

# On pp-ms1 (YubiKey):
SOPS_AGE_KEY_FILE=~/.config/sops/age/yubikey-identity.txt \
  nix run .#vaultwarden-recover -- export --sops-file sops/machines/pp-router1.yaml
```

Add `--strip-2fa` if your Vaultwarden account uses domain-bound WebAuthn/passkey 2FA that will not match `127.0.0.1` (this clears `twofactor` rows only inside the temporary restored copy; your vault data remains encrypted under your master password).

If SOPS and the dotfiles checkout are unavailable, pass plaintext credentials from your emergency sheet instead:

```bash
nix run .#vaultwarden-recover -- export \
  --host pp-router1 \
  --rclone-config ./rclone.conf \
  --restic-password-file ./restic-password
```

### Modes and options

- **`export` (default recovery workflow)**: Logs in interactively via `bw` against `http://127.0.0.1:8222`, writes password-protected `encrypted_json` files (`personal.json` plus one `org-<name>-<id>.json` per organization) into `./vaultwarden-export-<timestamp>/`, copies restored `attachments/` alongside them (unless `--skip-attachments`), logs out, and deletes the temporary workspace. Use `--format json` or `--format csv` only when plaintext output is required.
- **`serve`**: Starts local `vaultwarden` on `http://127.0.0.1:8222` until `Ctrl-C`. On Linux, the nixpkgs Web Vault is bundled automatically; on macOS, `serve` runs API-only by default (connect Bitwarden Desktop, browser extension, or `bw config server http://127.0.0.1:8222`) unless `--web-vault-dir` is supplied.
- **`stage --out-dir <dir>`**: Restores, verifies SQLite, scrubs `config.json`, and writes the ready-to-run data directory without starting `vaultwarden` — useful when moving Vaultwarden to another self-hosted NixOS host.

### Importing back into Bitwarden Cloud

1. `export` defaults to **password-protected** `encrypted_json`, which imports directly into a fresh or existing `bitwarden.com` account (Bitwarden's "account-restricted" encrypted JSON does not work across different accounts/servers, so keep the prompt-supplied encryption password).
2. Import `personal.json` into your personal vault and each `org-*.json` into its target organization vault separately.
3. Bitwarden JSON exports exclude file attachments; re-attach any needed files from the exported `attachments/` directory manually.

### Emergency sheet

Keep a printed offline copy of the bootstrap credentials that cannot live solely inside Vaultwarden:

- Vaultwarden master password and 2FA recovery code
- Google account password and backup verification codes (for the Drive OAuth/backup account)
- `restic-gdrive-password` (or your YubiKey PIN plus the offline age recovery identity)

## Offline copy

Because Google Drive lacks object lock, root compromise on any host could delete all hosts' Drive repositories via its OAuth token. Quarterly, copy each repository to an unplugged USB disk:

```bash
# First time only (shares chunker params so future copies stay incremental):
sudo RCLONE_CONFIG=/run/secrets/rclone-gdrive-conf nix shell nixpkgs#restic nixpkgs#rclone -c \
  restic -r /mnt/usb/restic/<hostname> --password-file <usb-password-file> \
  init --copy-chunker-params --from-repo rclone:gdrive:restic-backups/<hostname> --from-password-file /run/secrets/restic-gdrive-password

# Quarterly incremental copy:
sudo RCLONE_CONFIG=/run/secrets/rclone-gdrive-conf nix shell nixpkgs#restic nixpkgs#rclone -c \
  restic -r /mnt/usb/restic/<hostname> --password-file <usb-password-file> \
  copy --from-repo rclone:gdrive:restic-backups/<hostname> --from-password-file /run/secrets/restic-gdrive-password
```
