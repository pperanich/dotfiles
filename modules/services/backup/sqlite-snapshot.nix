# Backup tiers: borg-client and borg-server (router to NAS, append-only), restic-gcs and
# restic-gdrive (offsite). Client tiers run the SQLite snapshot command below before reading data.
_: {
  flake.modules.nixos.backup =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.backup;
      sqliteSnapshot = pkgs.callPackage ../../../pkgs/sqlite-snapshot { };

      sqliteSnapshotCommand = lib.optionalString (cfg.sqliteDatabases != { }) (
        lib.escapeShellArgs (
          [
            (lib.getExe sqliteSnapshot)
            "--out-dir"
            cfg.sqliteBackupDir
            "--timeout"
            cfg.sqliteSnapshotTimeout
          ]
          ++ lib.mapAttrsToList (name: path: "${name}=${path}") cfg.sqliteDatabases
        )
      );
    in
    {
      options.my.backup = {
        sqliteDatabases = lib.mkOption {
          type = lib.types.attrsOf lib.types.str;
          default = { };
          example = {
            vaultwarden = "/var/lib/vaultwarden/db.sqlite3";
            gitea = "/var/lib/gitea/data/gitea.db";
            headscale = "/var/lib/headscale/db.sqlite";
            grafana = "/var/lib/grafana/data/grafana.db";
          };
          description = ''
            Mapping of logical database names to live SQLite database file paths to snapshot online before backups.
            Each service module adds its own database here when the service is enabled.
          '';
        };

        sqliteBackupDir = lib.mkOption {
          type = lib.types.path;
          default = "/var/backups/sqlite";
          description = "Root-only directory holding consistent SQLite snapshots.";
        };

        sqliteSnapshotTimeout = lib.mkOption {
          type = lib.types.str;
          default = "15m";
          description = "Upper bound on each database's snapshot, as a coreutils `timeout` duration.";
        };

        sqliteSnapshotCommand = lib.mkOption {
          type = lib.types.str;
          readOnly = true;
          internal = true;
          default = sqliteSnapshotCommand;
          description = "Shell command line that snapshots every configured SQLite database; empty when there are none.";
        };
      };

      config = lib.mkIf (cfg.sqliteDatabases != { }) {
        assertions = lib.mapAttrsToList (name: _: {
          assertion = builtins.match "[a-zA-Z0-9._-]+" name != null;
          message = "my.backup.sqliteDatabases key '${name}' contains invalid characters; use [a-zA-Z0-9._-]+.";
        }) cfg.sqliteDatabases;

        systemd.tmpfiles.rules = [
          "d ${cfg.sqliteBackupDir} 0700 root root -"
        ];
      };
    };
}
