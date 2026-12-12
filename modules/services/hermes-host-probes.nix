# Scheduled host-side signed webhook probes pushing GlitchTip alerts and
# weekly backup freshness audits to a Hermes coordinator without exposing NAS/router APIs.
_: {
  flake.modules.nixos.hermesHostProbes =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.hermesHostProbes;
      gt = cfg.glitchtipWatch;
      ba = cfg.backupAudit;
    in
    {
      options.my.hermesHostProbes = {
        glitchtipWatch = {
          enable = lib.mkEnableOption "scheduled local GlitchTip issue poller pushing signed webhooks to Hermes";
          glitchtipUrl = lib.mkOption {
            type = lib.types.str;
            default = "http://127.0.0.1:8180";
            description = "Loopback HTTP URL of the GlitchTip web container.";
          };
          hostHeader = lib.mkOption {
            type = lib.types.str;
            default = "";
            description = "Optional Host header sent to GlitchTip.";
          };
          orgSlug = lib.mkOption {
            type = lib.types.str;
            default = "";
            description = "GlitchTip organization slug (empty auto-discovers the first accessible org).";
          };
          targetUrl = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "Hermes webhook URL receiving signed GlitchTip issue alerts.";
          };
          secretSecret = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "SOPS secret key holding the shared HMAC webhook secret.";
          };
          apiTokenSecret = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "SOPS secret key holding a read-only GlitchTip Bearer API token.";
          };
          onCalendar = lib.mkOption {
            type = lib.types.str;
            default = "*:0/10";
            description = "Systemd OnCalendar schedule for GlitchTip issue polling.";
          };
        };

        backupAudit = {
          enable = lib.mkEnableOption "scheduled backup freshness and disk audit pushing signed webhooks to Hermes";
          hostLabel = lib.mkOption {
            type = lib.types.str;
            default = config.networking.hostName;
            description = "Host label reported in backup audit webhook payloads.";
          };
          units = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            description = "Backup systemd service units checked for recent success.";
          };
          freshGlobs = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            example = [ "/tank/backups/postgres:all.sql.*:26" ];
            description = "Backup dump globs (`dir:pattern:max_hours`) checked for non-empty freshness.";
          };
          diskPaths = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ "/" ];
            description = "Mount paths checked for disk headroom during backup audits.";
          };
          maxUnitAgeHours = lib.mkOption {
            type = lib.types.ints.positive;
            default = 30;
            description = "Maximum allowed age in hours since each backup unit last exited cleanly.";
          };
          targetUrl = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "Hermes webhook URL receiving signed backup audit payloads.";
          };
          secretSecret = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "SOPS secret key holding the shared HMAC webhook secret.";
          };
          onCalendar = lib.mkOption {
            type = lib.types.str;
            default = "Sun *-*-* 08:00:00";
            description = "Systemd OnCalendar schedule for weekly backup freshness audits.";
          };
          alwaysSend = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Send a weekly all-clear webhook even when all checks pass (dead-man proof).";
          };
        };
      };

      config = {
        assertions = [
          {
            assertion =
              (!gt.enable) || (gt.targetUrl != null && gt.secretSecret != null && gt.apiTokenSecret != null);
            message = "my.hermesHostProbes.glitchtipWatch requires targetUrl, secretSecret, and apiTokenSecret.";
          }
          {
            assertion = (!ba.enable) || (ba.targetUrl != null && ba.secretSecret != null);
            message = "my.hermesHostProbes.backupAudit requires targetUrl and secretSecret.";
          }
        ];

        sops.secrets =
          lib.optionalAttrs gt.enable {
            ${gt.secretSecret} = { };
            ${gt.apiTokenSecret} = { };
          }
          // lib.optionalAttrs ba.enable {
            ${ba.secretSecret} = { };
          };

        systemd.services.hermes-glitchtip-watch = lib.mkIf gt.enable {
          description = "Signed local GlitchTip issue watcher for Hermes";
          after = [ "network-online.target" ];
          wants = [ "network-online.target" ];
          serviceConfig = {
            Type = "oneshot";
            DynamicUser = true;
            StateDirectory = "hermes-glitchtip-watch";
            LoadCredential = [
              "webhook-secret:${config.sops.secrets.${gt.secretSecret}.path}"
              "api-token:${config.sops.secrets.${gt.apiTokenSecret}.path}"
            ];
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ProtectHome = true;
            ExecStart = lib.concatStringsSep " " (
              [
                "${pkgs.hermes-webhook-relay}/bin/hermes-webhook-relay"
                "glitchtip-watch"
                "--glitchtip-url"
                (lib.escapeShellArg gt.glitchtipUrl)
              ]
              ++ lib.optionals (gt.hostHeader != "") [
                "--host-header"
                (lib.escapeShellArg gt.hostHeader)
              ]
              ++ lib.optionals (gt.orgSlug != "") [
                "--org-slug"
                (lib.escapeShellArg gt.orgSlug)
              ]
              ++ [
                "--token-file"
                "%d/api-token"
                "--target-url"
                (lib.escapeShellArg gt.targetUrl)
                "--secret-file"
                "%d/webhook-secret"
                "--state-file"
                "/var/lib/hermes-glitchtip-watch/state.json"
              ]
            );
          };
        };

        systemd.timers.hermes-glitchtip-watch = lib.mkIf gt.enable {
          description = "GlitchTip issue watcher timer for Hermes";
          wantedBy = [ "timers.target" ];
          timerConfig = {
            OnCalendar = gt.onCalendar;
            Persistent = true;
          };
        };

        systemd.services.hermes-backup-audit = lib.mkIf ba.enable {
          description = "Weekly backup freshness and disk audit for Hermes";
          after = [ "network-online.target" ];
          wants = [ "network-online.target" ];
          path = [ pkgs.systemd ];
          serviceConfig = {
            Type = "oneshot";
            LoadCredential = [
              "webhook-secret:${config.sops.secrets.${ba.secretSecret}.path}"
            ];
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ProtectHome = true;
            ExecStart = lib.concatStringsSep " " (
              [
                "${pkgs.hermes-webhook-relay}/bin/hermes-webhook-relay"
                "backup-audit"
                "--host-label"
                (lib.escapeShellArg ba.hostLabel)
                "--max-unit-age-hours"
                (toString ba.maxUnitAgeHours)
                "--target-url"
                (lib.escapeShellArg ba.targetUrl)
                "--secret-file"
                "%d/webhook-secret"
              ]
              ++ lib.concatMap (u: [
                "--unit"
                (lib.escapeShellArg u)
              ]) ba.units
              ++ lib.concatMap (g: [
                "--fresh-glob"
                (lib.escapeShellArg g)
              ]) ba.freshGlobs
              ++ lib.concatMap (d: [
                "--disk-path"
                (lib.escapeShellArg d)
              ]) ba.diskPaths
              ++ lib.optional ba.alwaysSend "--always-send"
            );
          };
        };

        systemd.timers.hermes-backup-audit = lib.mkIf ba.enable {
          description = "Weekly backup audit timer for Hermes";
          wantedBy = [ "timers.target" ];
          timerConfig = {
            OnCalendar = ba.onCalendar;
            Persistent = true;
            RandomizedDelaySec = "5m";
          };
        };
      };
    };
}
