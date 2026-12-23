# Document management with OCR and full-text search.
#
# Watches a consumption directory for new files (e.g. scanner output),
# OCRs them, and files them into a searchable archive.
# Access: via Caddy reverse proxy on the router (paperless.prestonperanich.com)
_: {
  flake.modules.nixos.paperless =
    {
      config,
      lib,
      pkgs,
      utils,
      ...
    }:
    let
      cfg = config.my.paperless;
    in
    {
      options.my.paperless = {
        port = lib.mkOption {
          type = lib.types.port;
          default = 28981;
          description = "Port for the paperless web server";
        };

        address = lib.mkOption {
          type = lib.types.str;
          default = "127.0.0.1";
          description = "Address for the paperless web server to listen on";
        };

        dataDir = lib.mkOption {
          type = lib.types.path;
          default = "/var/lib/paperless";
          description = "Directory for paperless data (database, archive, thumbnails)";
        };

        consumptionDir = lib.mkOption {
          type = lib.types.nullOr lib.types.path;
          default = null;
          description = "Directory watched for new documents to ingest";
        };

        domain = lib.mkOption {
          type = lib.types.str;
          example = "paperless.example.com";
          description = "Public domain paperless is served under (sets PAPERLESS_URL for CSRF)";
        };

        passwordFile = lib.mkOption {
          type = lib.types.nullOr lib.types.path;
          default = null;
          description = "File containing the initial admin password";
        };

        openFirewall = lib.mkOption {
          type = lib.types.bool;
          default = false;
          description = "Open the firewall for the paperless web server";
        };

        webhookDigest = {
          enable = lib.mkEnableOption "scheduled signed webhook digest of newly added Paperless documents";
          targetUrl = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "Hermes webhook URL receiving newly scanned Paperless document digests.";
          };
          secretSecret = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "SOPS secret key holding the shared HMAC webhook secret.";
          };
          apiTokenSecret = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "SOPS secret key holding a read-only Paperless DRF API token.";
          };
          onCalendar = lib.mkOption {
            type = lib.types.str;
            default = "*-*-* 19:00:00";
            description = "Systemd OnCalendar schedule for the daily Paperless digest.";
          };
          heartbeatDays = lib.mkOption {
            type = lib.types.ints.unsigned;
            default = 30;
            description = "Days of quiet before sending a synthetic relay heartbeat (0 disables).";
          };
        };
      };

      config = {
        assertions = [
          {
            # Upstream silently skips superuser creation when this is null:
            # paperless comes up with no account to log in with.
            assertion = cfg.passwordFile != null;
            message = ''
              my.paperless.passwordFile is unset, so no superuser would be created
              and the web UI would be unreachable. Point it at a sops secret, e.g.
              `passwordFile = config.sops.secrets.paperless-admin-pass.path;`.
            '';
          }
          {
            assertion =
              (!cfg.webhookDigest.enable)
              || (
                cfg.webhookDigest.targetUrl != null
                && cfg.webhookDigest.secretSecret != null
                && cfg.webhookDigest.apiTokenSecret != null
              );
            message = "my.paperless.webhookDigest requires targetUrl, secretSecret, and apiTokenSecret.";
          }
        ];

        sops.secrets = lib.mkIf cfg.webhookDigest.enable {
          ${cfg.webhookDigest.secretSecret} = { };
          ${cfg.webhookDigest.apiTokenSecret} = { };
        };

        systemd.services.paperless-hermes-digest = lib.mkIf cfg.webhookDigest.enable {
          description = "Signed daily digest of new Paperless documents for Hermes";
          after = [
            "network-online.target"
            "paperless-web.service"
          ];
          wants = [ "network-online.target" ];
          serviceConfig = {
            Type = "oneshot";
            DynamicUser = true;
            StateDirectory = "paperless-hermes-digest";
            LoadCredential = [
              "webhook-secret:${config.sops.secrets.${cfg.webhookDigest.secretSecret}.path}"
              "api-token:${config.sops.secrets.${cfg.webhookDigest.apiTokenSecret}.path}"
            ];
            NoNewPrivileges = true;
            PrivateTmp = true;
            ProtectSystem = "strict";
            ProtectHome = true;
            ExecStart = lib.concatStringsSep " " [
              "${pkgs.hermes-automation}/bin/hermes-webhook-relay"
              "paperless-digest"
              "--paperless-url"
              "http://${cfg.address}:${toString cfg.port}"
              "--host-header"
              (utils.escapeSystemdExecArg cfg.domain)
              "--token-file"
              "%d/api-token"
              "--target-url"
              (utils.escapeSystemdExecArg cfg.webhookDigest.targetUrl)
              "--secret-file"
              "%d/webhook-secret"
              "--state-file"
              "/var/lib/paperless-hermes-digest/state.json"
              "--heartbeat-days"
              (toString cfg.webhookDigest.heartbeatDays)
            ];
          };
        };

        systemd.timers.paperless-hermes-digest = lib.mkIf cfg.webhookDigest.enable {
          description = "Daily Paperless new-document digest timer for Hermes";
          wantedBy = [ "timers.target" ];
          timerConfig = {
            OnCalendar = cfg.webhookDigest.onCalendar;
            Persistent = true;
            RandomizedDelaySec = "2m";
          };
        };

        services.paperless = {
          enable = true;
          inherit (cfg)
            port
            address
            dataDir
            passwordFile
            ;
          consumptionDir = lib.mkIf (cfg.consumptionDir != null) cfg.consumptionDir;
          # Scanner writes as a different user; let the consumer pick files up anyway
          consumptionDirIsPublic = true;
          # All languages: a trimmed list rebuilds tesseract, ocrmypdf and paperless from source
          tesseractLanguages = null;
          settings = {
            PAPERLESS_URL = "https://${cfg.domain}";
            PAPERLESS_OCR_LANGUAGE = "eng";
            PAPERLESS_CONSUMER_RECURSIVE = true;
            PAPERLESS_FILENAME_FORMAT = "{{ created_year }}/{{ correspondent }}/{{ title }}";
          };
        };

        networking.firewall.allowedTCPPorts = lib.mkIf cfg.openFirewall [ cfg.port ];
      };
    };
}
