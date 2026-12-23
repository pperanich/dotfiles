# Scheduled host-side signed webhook probes pushing GlitchTip alerts and
# weekly backup freshness audits to a Hermes coordinator without exposing NAS/router APIs.
_: {
  flake.modules.nixos.hermesHostProbes =
    {
      config,
      lib,
      pkgs,
      utils,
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
          heartbeatDays = lib.mkOption {
            type = lib.types.ints.unsigned;
            default = 30;
            description = "Days of quiet before sending a synthetic relay heartbeat (0 disables).";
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
                "${pkgs.hermes-automation}/bin/hermes-webhook-relay"
                "glitchtip-watch"
                "--glitchtip-url"
                (utils.escapeSystemdExecArg gt.glitchtipUrl)
              ]
              ++ lib.optionals (gt.hostHeader != "") [
                "--host-header"
                (utils.escapeSystemdExecArg gt.hostHeader)
              ]
              ++ lib.optionals (gt.orgSlug != "") [
                "--org-slug"
                (utils.escapeSystemdExecArg gt.orgSlug)
              ]
              ++ [
                "--token-file"
                "%d/api-token"
                "--target-url"
                (utils.escapeSystemdExecArg gt.targetUrl)
                "--secret-file"
                "%d/webhook-secret"
                "--state-file"
                "/var/lib/hermes-glitchtip-watch/state.json"
                "--heartbeat-days"
                (toString gt.heartbeatDays)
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
                "${pkgs.hermes-automation}/bin/hermes-webhook-relay"
                "backup-audit"
                "--host-label"
                (utils.escapeSystemdExecArg ba.hostLabel)
                "--max-unit-age-hours"
                (toString ba.maxUnitAgeHours)
                "--target-url"
                (utils.escapeSystemdExecArg ba.targetUrl)
                "--secret-file"
                "%d/webhook-secret"
              ]
              ++ lib.concatMap (u: [
                "--unit"
                (utils.escapeSystemdExecArg u)
              ]) ba.units
              ++ lib.concatMap (g: [
                "--fresh-glob"
                (utils.escapeSystemdExecArg g)
              ]) ba.freshGlobs
              ++ lib.concatMap (d: [
                "--disk-path"
                (utils.escapeSystemdExecArg d)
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

  flake.modules.darwin.hermesHostProbes =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.hermesHostProbes;
      ba = cfg.backupAudit;
      bv = cfg.bootVerify;
      secretNames = lib.unique (
        lib.optional (ba.enable && ba.secretSecret != null) ba.secretSecret
        ++ lib.optional (bv.enable && bv.secretSecret != null) bv.secretSecret
      );
    in
    {
      options.my.hermesHostProbes = {
        backupAudit = {
          enable = lib.mkEnableOption "weekly launchd backup freshness and disk audit pushing signed Hermes webhooks";
          hostLabel = lib.mkOption {
            type = lib.types.str;
            default = config.networking.hostName;
            defaultText = lib.literalExpression "config.networking.hostName";
            description = "Host label reported in backup audit webhook payloads.";
          };
          units = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            description = "Launchd job specs (`system/<label>` or `gui/<uid>/<label>`) checked for clean exit.";
          };
          statusFiles = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            description = "Backup status file specs (`path:max_hours`) checked for exit_code=0 and freshness.";
          };
          freshGlobs = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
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
            description = "Maximum allowed age in hours for status-backed checks.";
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
          startWeekday = lib.mkOption {
            type = lib.types.ints.between 0 7;
            default = 0;
            description = "Weekday (0=Sunday) for the weekly backup audit LaunchDaemon.";
          };
          startHour = lib.mkOption {
            type = lib.types.ints.between 0 23;
            default = 8;
            description = "Local hour of day for the weekly backup audit LaunchDaemon.";
          };
          startMinute = lib.mkOption {
            type = lib.types.ints.between 0 59;
            default = 30;
            description = "Minute of hour for the weekly backup audit LaunchDaemon.";
          };
          alwaysSend = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Send a weekly all-clear webhook even when all checks pass.";
          };
        };

        bootVerify = {
          enable = lib.mkEnableOption "post-reboot launchd domain, service, and HTTP health verification webhook";
          hostLabel = lib.mkOption {
            type = lib.types.str;
            default = config.networking.hostName;
            defaultText = lib.literalExpression "config.networking.hostName";
            description = "Host label reported in post-reboot verification webhook payloads.";
          };
          delaySeconds = lib.mkOption {
            type = lib.types.ints.unsigned;
            default = 90;
            description = "Minimum host uptime seconds before running checks after a reboot.";
          };
          retries = lib.mkOption {
            type = lib.types.ints.positive;
            default = 3;
            description = "Maximum verification attempts while slow services finish starting.";
          };
          retryIntervalSeconds = lib.mkOption {
            type = lib.types.ints.unsigned;
            default = 20;
            description = "Seconds to wait between failing verification attempts.";
          };
          launchdDomains = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            description = "Launchd domains (for example `gui/502`) that must be loaded.";
          };
          launchdServices = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            description = "Launchd service specs checked for running or clean exit state.";
          };
          httpUrls = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            description = "Local or proxy HTTP(S) endpoints checked for non-5xx reachability.";
          };
          outputFile = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = "/var/log/hermes-boot-verify.json";
            description = "Optional path where the latest JSON verification receipt is written.";
          };
          targetUrl = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "Hermes webhook URL receiving signed post-reboot verification payloads.";
          };
          secretSecret = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "SOPS secret key holding the shared HMAC webhook secret.";
          };
          alwaysSend = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Send a verification webhook even when all post-reboot checks pass.";
          };
        };
      };

      config = {
        assertions = [
          {
            assertion = (!ba.enable) || (ba.targetUrl != null && ba.secretSecret != null);
            message = "my.hermesHostProbes.backupAudit requires targetUrl and secretSecret.";
          }
          {
            assertion = (!bv.enable) || (bv.targetUrl != null && bv.secretSecret != null);
            message = "my.hermesHostProbes.bootVerify requires targetUrl and secretSecret.";
          }
        ];

        sops.secrets = lib.genAttrs secretNames (_: {
          owner = lib.mkDefault "root";
          mode = lib.mkDefault "0400";
        });

        launchd.daemons.hermes-backup-audit = lib.mkIf ba.enable {
          serviceConfig = {
            Label = "org.nixos.hermes-backup-audit";
            ProgramArguments = [
              "${pkgs.hermes-automation}/bin/hermes-webhook-relay"
              "backup-audit"
              "--platform"
              "launchd"
              "--host-label"
              ba.hostLabel
              "--max-unit-age-hours"
              (toString ba.maxUnitAgeHours)
              "--target-url"
              ba.targetUrl
              "--secret-file"
              config.sops.secrets.${ba.secretSecret}.path
            ]
            ++ lib.concatMap (u: [
              "--unit"
              u
            ]) ba.units
            ++ lib.concatMap (s: [
              "--status-file"
              s
            ]) ba.statusFiles
            ++ lib.concatMap (g: [
              "--fresh-glob"
              g
            ]) ba.freshGlobs
            ++ lib.concatMap (d: [
              "--disk-path"
              d
            ]) ba.diskPaths
            ++ lib.optional ba.alwaysSend "--always-send";
            StartCalendarInterval = [
              {
                Weekday = ba.startWeekday;
                Hour = ba.startHour;
                Minute = ba.startMinute;
              }
            ];
            StandardOutPath = "/var/log/hermes-backup-audit.out.log";
            StandardErrorPath = "/var/log/hermes-backup-audit.err.log";
            ProcessType = "Background";
          };
        };

        launchd.daemons.hermes-boot-verify = lib.mkIf bv.enable {
          serviceConfig = {
            Label = "org.nixos.hermes-boot-verify";
            ProgramArguments = [
              "${pkgs.hermes-automation}/bin/hermes-webhook-relay"
              "boot-verify"
              "--host-label"
              bv.hostLabel
              "--delay-seconds"
              (toString bv.delaySeconds)
              "--retries"
              (toString bv.retries)
              "--retry-interval"
              (toString bv.retryIntervalSeconds)
              "--target-url"
              bv.targetUrl
              "--secret-file"
              config.sops.secrets.${bv.secretSecret}.path
            ]
            ++ lib.optionals (bv.outputFile != null) [
              "--output-file"
              bv.outputFile
            ]
            ++ lib.concatMap (d: [
              "--launchd-domain"
              d
            ]) bv.launchdDomains
            ++ lib.concatMap (s: [
              "--launchd-service"
              s
            ]) bv.launchdServices
            ++ lib.concatMap (u: [
              "--http-url"
              u
            ]) bv.httpUrls
            ++ lib.optional bv.alwaysSend "--always-send";
            RunAtLoad = true;
            StandardOutPath = "/var/log/hermes-boot-verify.out.log";
            StandardErrorPath = "/var/log/hermes-boot-verify.err.log";
            ProcessType = "Background";
          };
        };
      };
    };
}
