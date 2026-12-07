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

- **`pp-nas1`**: Backs up `/tank`, `/var/lib`, and `/home` (excluding Immich thumbnails/transcodes and large films/TV directories). Before running Restic, it takes an atomic `zfs snapshot` across `rpool/tank`, `rpool/tank/appdata`, `rpool/tank/backups`, `rpool/var`, and `rpool/home` and reads from those snapshots so multi-file state is point-in-time consistent. It refuses to start unless a finished, non-empty Postgres dump (`all.sql.*`) newer than **26 hours** exists.
- **`pp-router1`**: Sends the same paths and excludes to Google Drive as its Borg job after `sqlite-snapshot` (`my.backup.autoDetectSqlite` + `my.backup.sqliteDatabases` using `pkgs/sqlite-snapshot`'s `sqlite3 ... "VACUUM INTO"`). Self-registering NixOS modules also append to `my.backup.sqliteDatabases` when `autoDetectSqlite = true`.
- **`pp-wsl1`**: Backs up `/home/pperanich` (excluding caches and build outputs).
- **`pp-rpi1`**: Imports the module; disabled until re-imaged.
- **`pp-ms1` (Darwin)**: Uses `modules/services/backup/darwin-restic-gdrive.nix` and `pkgs/restic-gdrive-darwin` (a CDHash-stable ad-hoc-signed `ResticGDriveBackup.app` TCC wrapper that invokes `/etc/restic-gdrive/run` at `04:15`). Runs `sqlite-snapshot` for `hermes`'s `state.db` before backing up `/var/backups/sqlite`, `~hermes/.hermes`, and `/var/lib/git-token-broker/state`, probes with lock-free `restic cat config` (`initialize = false`), prunes, and checks `2%`. Grant **Full Disk Access** to `/Library/Application Support/ResticGDriveBackup/ResticGDriveBackup.app` in System Settings if adding TCC-protected `~/Documents` paths.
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

If the host itself is gone, restore from any machine using `rclone-gdrive-conf` and `restic-gdrive-password` from the password manager:

```bash
RCLONE_CONFIG=./rclone.conf RESTIC_PASSWORD_FILE=./restic-password \
  nix shell nixpkgs#restic nixpkgs#rclone -c restic -r rclone:gdrive:restic-backups/<hostname> snapshots
```

`pp-router1` state can also be restored over the LAN from Borg on `pp-nas1` without internet access:

```bash
ssh -t pperanich@pp-router1.pp-ts 'sudo borg-job-remote list'
```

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
