_: {
  flake.modules.nixos.stalwart =
    {
      config,
      lib,
      pkgs,
      utils,
      ...
    }:
    let
      cfg = config.my.stalwart;
    in
    {
      options.my.stalwart = {
        enable = lib.mkEnableOption "Stalwart mail server for outbound transactional email via Resend";

        hostname = lib.mkOption {
          type = lib.types.str;
          example = "mail.example.com";
          description = "FQDN of the mail server (used in SMTP EHLO)";
        };

        listenAddress = lib.mkOption {
          type = lib.types.str;
          default = "127.0.0.1";
          description = "Address for the SMTP listener (localhost-only by default)";
        };

        listenPort = lib.mkOption {
          type = lib.types.port;
          default = 25;
          description = "Port for the SMTP listener";
        };

        relayCredentialFile = lib.mkOption {
          type = lib.types.path;
          description = "Path to file containing the Resend API key (used as SMTP password)";
        };

        webhookIngress = {
          enable = lib.mkEnableOption "routing matching local recipient addresses to a signed webhook bridge";
          domain = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "Recipient domain routed to the webhook bridge.";
          };
          localPartPrefix = lib.mkOption {
            type = lib.types.str;
            default = "hermes";
            description = "Exact local-part or plus-address prefix routed to the webhook bridge.";
          };
          targetUrl = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "Destination HTTPS webhook URL for the mail bridge.";
          };
          secretSecret = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            description = "SOPS key holding the HMAC V2 secret shared with the webhook receiver.";
          };
          listenPort = lib.mkOption {
            type = lib.types.port;
            default = 2525;
            description = "SMTP port where the mail bridge listens.";
          };
          listenAddresses = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ "127.0.0.1" ];
            description = "Addresses where hermes-mail-bridge listens.";
          };
          relayHost = lib.mkOption {
            type = lib.types.str;
            default = "localhost";
            description = "Hostname Stalwart resolves for the local webhook bridge relay.";
          };
        };
      };

      config = lib.mkIf cfg.enable {
        assertions = lib.optionals cfg.webhookIngress.enable [
          {
            assertion = cfg.webhookIngress.domain != null;
            message = "my.stalwart.webhookIngress.domain must be set when webhook ingress is enabled.";
          }
          {
            assertion = cfg.webhookIngress.targetUrl != null;
            message = "my.stalwart.webhookIngress.targetUrl must be set when webhook ingress is enabled.";
          }
          {
            assertion = cfg.webhookIngress.secretSecret != null;
            message = "my.stalwart.webhookIngress.secretSecret must be set when webhook ingress is enabled.";
          }
        ];

        sops.secrets = lib.mkIf cfg.webhookIngress.enable {
          ${cfg.webhookIngress.secretSecret} = {
            restartUnits = [ "hermes-mail-bridge.service" ];
          };
        };
        services.stalwart = {
          # Explicit: the `stalwart` alias warns that it is pinned to 0.15 (0.16 does not fit the module yet).
          package = pkgs.stalwart_0_15;
          enable = true;

          # 26.05 adopts the upstream user/state-dir rename: user + group
          # "stalwart" and state dir /var/lib/stalwart (was stalwart-mail).
          # Relay-only server (no local mailboxes), so it re-derives its store
          # from the declarative config on first start with a fresh state dir;
          # the old /var/lib/stalwart-mail is orphaned and safe to remove.
          stateVersion = "26.05";

          credentials = {
            "relay-token" = cfg.relayCredentialFile;
          };

          settings = {
            # Allow queue/session/route settings in local TOML config
            config.local-keys = [
              "store.*"
              "directory.*"
              "tracer.*"
              "server.*"
              "!server.blocked-ip.*"
              "!server.allowed-ip.*"
              "storage.*"
              "certificate.*"
              "queue.*"
              "session.*"
              "remote.*"
              "resolver.*"
              "spam-filter.*"
              "webadmin.*"
            ];

            server.hostname = cfg.hostname;

            # Localhost-only SMTP listener — accepts mail from local services only
            server.listener.smtp = {
              protocol = "smtp";
              bind = "${cfg.listenAddress}:${toString cfg.listenPort}";
              tls.implicit = false;
            };

            # Localhost-only — allow non-FQDN EHLO (e.g. vaultwarden sends bare hostname)
            session.ehlo.reject-non-fqdn = false;

            # Relay policy — accept from localhost, reject everything else
            session.rcpt.relay = [
              {
                "if" = "remote_ip == '127.0.0.1'";
                "then" = true;
              }
              { "else" = false; }
            ];

            # Outbound routing — all mail relayed through Resend
            queue = {
              outbound.hostname = cfg.hostname;

              route = {
                resend = {
                  type = "relay";
                  protocol = "smtp";
                  address = "smtp.resend.com";
                  port = 587;
                  tls = {
                    implicit = false;
                    allow-invalid-certs = false;
                  };
                  auth = {
                    username = "resend";
                    secret = "%{file:/run/credentials/stalwart.service/relay-token}%";
                  };
                };
              }
              // lib.optionalAttrs cfg.webhookIngress.enable {
                webhook_ingress = {
                  type = "relay";
                  protocol = "smtp";
                  address = cfg.webhookIngress.relayHost;
                  port = cfg.webhookIngress.listenPort;
                  tls.implicit = false;
                };
              };

              # Route matching Hermes addresses to the local webhook bridge; everything else via Resend
              strategy.route =
                lib.optionals cfg.webhookIngress.enable [
                  {
                    "if" =
                      "rcpt_domain == '${cfg.webhookIngress.domain}' && (rcpt == '${cfg.webhookIngress.localPartPrefix}@${cfg.webhookIngress.domain}' || starts_with(rcpt, '${cfg.webhookIngress.localPartPrefix}+'))";
                    "then" = "'webhook_ingress'";
                  }
                ]
                ++ [
                  {
                    "if" = "is_local_domain('', rcpt_domain)";
                    "then" = "'local'";
                  }
                  { "else" = "'resend'"; }
                ];
            };
          };
        };

        systemd.services.hermes-mail-bridge =
          let
            listenFlags = lib.concatMapStringsSep " " (
              addr:
              let
                fmt = if lib.hasInfix ":" addr then "[${addr}]" else addr;
              in
              "--listen ${utils.escapeSystemdExecArg "${fmt}:${toString cfg.webhookIngress.listenPort}"}"
            ) cfg.webhookIngress.listenAddresses;
          in
          lib.mkIf cfg.webhookIngress.enable {
            description = "Signed Stalwart SMTP-to-webhook bridge for Hermes";
            after = [ "network-online.target" ];
            wants = [ "network-online.target" ];
            wantedBy = [ "multi-user.target" ];
            serviceConfig = {
              DynamicUser = true;
              Restart = "on-failure";
              RestartSec = "5s";
              LoadCredential = "webhook-secret:${config.sops.secrets.${cfg.webhookIngress.secretSecret}.path}";
              ExecStart = "${pkgs.hermes-automation}/bin/hermes-webhook-relay mail-bridge ${listenFlags} --target-url ${utils.escapeSystemdExecArg cfg.webhookIngress.targetUrl} --secret-file %d/webhook-secret";
            };
          };
      };
    };
}
