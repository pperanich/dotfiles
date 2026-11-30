# Darwin offsite Restic backup to Google Drive via rclone with online SQLite snapshots.
_: {
  flake.modules.darwin.backup =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.backup;
      gdrive = cfg.googleDrive;
      inherit (lib) mkOption types;

      launcherAppRoot = "/Library/Application Support/ResticGDriveBackup";
      launcherAppBundle = "${launcherAppRoot}/ResticGDriveBackup.app";
      launcherBin = "${launcherAppBundle}/Contents/MacOS/restic-gdrive-launcher";

      rcloneServeArgs = "serve restic --stdio --tpslimit ${toString gdrive.tpsLimit} --tpslimit-burst ${toString gdrive.tpsLimit} --drive-chunk-size 128M";
      sqliteSpecs = lib.concatStringsSep "\n" (
        lib.mapAttrsToList (name: path: "${name}=${path}") cfg.sqliteDatabases
      );

      passwordFile =
        if gdrive.passwordSecret != null then config.sops.secrets.${gdrive.passwordSecret}.path else "";
      rcloneConfigFile =
        if gdrive.rcloneConfigSecret != null then
          config.sops.secrets.${gdrive.rcloneConfigSecret}.path
        else
          "";
      healthchecksFile =
        if gdrive.healthchecksPingUrlSecret != null then
          config.sops.secrets.${gdrive.healthchecksPingUrlSecret}.path
        else
          "";

      resticGdriveCli = pkgs.writeShellScriptBin "restic-gdrive" ''
        set -euo pipefail
        export RESTIC_REPOSITORY=${lib.escapeShellArg "rclone:${gdrive.remoteName}:${gdrive.remotePath}"}
        export RESTIC_PASSWORD_FILE=${lib.escapeShellArg passwordFile}
        export RCLONE_CONFIG=${lib.escapeShellArg rcloneConfigFile}
        export RESTIC_CACHE_DIR="/var/cache/restic-gdrive"
        export PATH=${
          lib.makeBinPath [
            pkgs.restic
            pkgs.rclone
          ]
        }:$PATH
        exec ${pkgs.restic}/bin/restic -o ${lib.escapeShellArg "rclone.args=${rcloneServeArgs}"} "$@"
      '';

      runScript = pkgs.writeShellScript "restic-gdrive-run" ''
        set -euo pipefail
        export RESTIC_REPOSITORY=${lib.escapeShellArg "rclone:${gdrive.remoteName}:${gdrive.remotePath}"}
        export RESTIC_PASSWORD_FILE=${lib.escapeShellArg passwordFile}
        export RCLONE_CONFIG=${lib.escapeShellArg rcloneConfigFile}
        export RCLONE_SERVE_ARGS=${lib.escapeShellArg rcloneServeArgs}
        export PACK_SIZE_MIB=${lib.escapeShellArg (toString gdrive.packSizeMiB)}
        export INITIALIZE=${if gdrive.initialize then "1" else "0"}
        export CHECK_READ_DATA_SUBSET=${
          lib.escapeShellArg (if gdrive.checkReadDataSubset != null then gdrive.checkReadDataSubset else "")
        }
        export HEALTHCHECKS_PING_URL_FILE=${lib.escapeShellArg healthchecksFile}
        export SQLITE_BACKUP_DIR=${lib.escapeShellArg (toString cfg.sqliteBackupDir)}
        export SQLITE_SNAPSHOT_TIMEOUT=${lib.escapeShellArg cfg.sqliteSnapshotTimeout}
        export SQLITE_SNAPSHOT_SPECS=${lib.escapeShellArg sqliteSpecs}
        export BACKUP_PATHS=${lib.escapeShellArg (lib.concatStringsSep "\n" gdrive.paths)}
        export BACKUP_EXCLUDES=${lib.escapeShellArg (lib.concatStringsSep "\n" gdrive.exclude)}
        export PRUNE_OPTS=${lib.escapeShellArg (lib.concatStringsSep "\n" gdrive.pruneOpts)}
        export LAUNCHER_APP_BUNDLE=${lib.escapeShellArg launcherAppBundle}
        exec ${lib.getExe pkgs.restic-gdrive-darwin} "$@"
      '';
    in
    {
      options.my.backup = {
        sqliteDatabases = mkOption {
          type = types.attrsOf types.str;
          default = { };
          description = "Logical name to SQLite file path mapping snapshotted online before backup.";
        };

        sqliteBackupDir = mkOption {
          type = types.path;
          default = "/var/backups/sqlite";
          description = "Root-only directory holding consistent online SQLite snapshots.";
        };

        sqliteSnapshotTimeout = mkOption {
          type = types.str;
          default = "15m";
          description = "Upper bound on each SQLite snapshot, as a coreutils timeout duration.";
        };

        googleDrive = {
          enable = lib.mkEnableOption "Restic offsite backup to Google Drive via rclone";

          remoteName = mkOption {
            type = types.str;
            default = "gdrive";
            description = "rclone remote name configured inside rcloneConfigSecret.";
          };

          remotePath = mkOption {
            type = types.str;
            default = "restic-backups/${config.networking.hostName}";
            defaultText = lib.literalExpression ''"restic-backups/''${config.networking.hostName}"'';
            description = "Folder path inside the Google Drive remote for this host's Restic repository.";
          };

          initialize = mkOption {
            type = types.bool;
            default = false;
            description = "Allow automatic `restic init` when `restic cat config` fails. Keep false once initialized.";
          };

          passwordSecret = mkOption {
            type = types.nullOr types.str;
            default = null;
            example = "restic-gdrive-password";
            description = "SOPS key holding the Restic repository password.";
          };

          rcloneConfigSecret = mkOption {
            type = types.nullOr types.str;
            default = null;
            example = "rclone-gdrive-conf";
            description = "SOPS key holding a per-host drive.file-scoped rclone.conf.";
          };

          healthchecksPingUrlSecret = mkOption {
            type = types.nullOr types.str;
            default = null;
            example = "healthchecks-gdrive-ping-url";
            description = "Optional SOPS key holding a Healthchecks.io ping URL.";
          };

          paths = mkOption {
            type = types.listOf types.str;
            default = [ ];
            description = "Filesystem paths to back up to Google Drive.";
          };

          exclude = mkOption {
            type = types.listOf types.str;
            default = [
              ".git/objects/pack/*.idx.tmp"
              "node_modules"
              "target"
              ".direnv"
              ".cache"
              "Library/Caches"
              ".colima"
              ".orbstack"
              ".android/avd"
              "*.xcarchive"
              ".Trash"
              "/nix"
            ];
            description = "Patterns excluded from Google Drive Restic backups.";
          };

          checkReadDataSubset = mkOption {
            type = types.nullOr types.str;
            default = "2%";
            description = "Post-backup `restic check --read-data-subset=<this>`; null skips verification.";
          };

          packSizeMiB = mkOption {
            type = types.ints.positive;
            default = 128;
            description = "Restic target pack size in MiB (128 MiB avoids Google Drive file-creation limits).";
          };

          tpsLimit = mkOption {
            type = types.ints.positive;
            default = 8;
            description = "rclone transactions-per-second limit against the Google Drive API.";
          };

          pruneOpts = mkOption {
            type = types.listOf types.str;
            default = [
              "--keep-daily 7"
              "--keep-weekly 4"
              "--keep-monthly 12"
            ];
            description = "Retention arguments passed to `restic forget --prune`.";
          };

          startHour = mkOption {
            type = types.ints.between 0 23;
            default = 4;
            description = "Local hour of day (0-23) when the daily Google Drive backup triggers.";
          };
        };
      };

      config = lib.mkIf gdrive.enable {
        assertions = [
          {
            assertion = gdrive.passwordSecret != null;
            message = "my.backup.googleDrive.passwordSecret is unset; refusing to configure backup without password.";
          }
          {
            assertion = gdrive.rcloneConfigSecret != null;
            message = "my.backup.googleDrive.rcloneConfigSecret is unset; refusing to configure backup without rclone config.";
          }
          {
            assertion = gdrive.paths != [ ];
            message = "my.backup.googleDrive.paths is empty; specify at least one path to back up.";
          }
        ]
        ++ lib.mapAttrsToList (name: _: {
          assertion = builtins.match "[a-zA-Z0-9._-]+" name != null;
          message = "my.backup.sqliteDatabases key '${name}' contains invalid characters; use [a-zA-Z0-9._-]+.";
        }) cfg.sqliteDatabases;

        sops.secrets = {
          ${gdrive.passwordSecret} = {
            owner = "root";
            mode = "0400";
          };
          ${gdrive.rcloneConfigSecret} = {
            owner = "root";
            mode = "0400";
          };
        }
        // lib.optionalAttrs (gdrive.healthchecksPingUrlSecret != null) {
          ${gdrive.healthchecksPingUrlSecret} = {
            owner = "root";
            mode = "0400";
          };
        };

        environment = {
          systemPackages = [ resticGdriveCli ];
          etc."restic-gdrive/run".source = runScript;
        };

        # Ad-hoc sign the launcher bundle once so nix upgrades keep its TCC Full Disk Access grant.
        system.activationScripts.postActivation.text = lib.mkAfter ''
          /usr/bin/install -d -o root -g wheel -m 0700 ${lib.escapeShellArg (toString cfg.sqliteBackupDir)}
          app_root=${lib.escapeShellArg launcherAppRoot}
          app_bundle=${lib.escapeShellArg launcherAppBundle}
          if [ ! -f "$app_bundle/Contents/Resources/.launcher-v1" ] || ! /usr/bin/codesign --verify "$app_bundle" >/dev/null 2>&1; then
            /usr/bin/install -d -o root -g wheel -m 0755 \
              "$app_root" \
              "$app_bundle" \
              "$app_bundle/Contents" \
              "$app_bundle/Contents/MacOS" \
              "$app_bundle/Contents/Resources"
            /usr/bin/install -o root -g wheel -m 0755 \
              ${lib.escapeShellArg "${pkgs.restic-gdrive-darwin.launcherApp}/ResticGDriveBackup.app/Contents/MacOS/restic-gdrive-launcher"} \
              "$app_bundle/Contents/MacOS/restic-gdrive-launcher"
            /usr/bin/install -o root -g wheel -m 0644 \
              ${lib.escapeShellArg "${pkgs.restic-gdrive-darwin.launcherApp}/ResticGDriveBackup.app/Contents/Info.plist"} \
              "$app_bundle/Contents/Info.plist"
            /usr/bin/touch "$app_bundle/Contents/Resources/.launcher-v1"
            /usr/sbin/chown root:wheel "$app_bundle/Contents/Resources/.launcher-v1"
            /bin/chmod 0644 "$app_bundle/Contents/Resources/.launcher-v1"
            /usr/bin/codesign --force --sign - --identifier com.pperanich.restic-gdrive-backup "$app_bundle"
          fi
        '';

        launchd.daemons.restic-gdrive = {
          serviceConfig = {
            Label = "org.nixos.restic-gdrive";
            # Direct ProgramArguments keeps ResticGDriveBackup.app as the macOS TCC responsible process.
            ProgramArguments = lib.mkForce [ launcherBin ];
            StartCalendarInterval = [
              {
                Hour = gdrive.startHour;
                Minute = 15;
              }
            ];
            StandardOutPath = "/var/log/restic-gdrive.out.log";
            StandardErrorPath = "/var/log/restic-gdrive.err.log";
            ProcessType = "Background";
          };
        };
      };
    };
}
