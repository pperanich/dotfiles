# Declarative Cloudflare Access sync for cf-access:-prefixed self-hosted apps.
# Config loads via LoadCredential so allowlist emails stay out of the nix store.
_: {
  flake.modules.nixos.cloudflareAccess =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.cloudflareAccess;
    in
    {
      options.my.cloudflareAccess = {
        enable = lib.mkEnableOption "Declarative Cloudflare Access sync";

        configFile = lib.mkOption {
          type = lib.types.path;
          description = "Path to the sync config JSON (`{ \"apps\": [ ... ] }`), loaded via LoadCredential.";
        };

        interval = lib.mkOption {
          type = lib.types.str;
          default = "12h";
          description = "How often to reconcile Access apps (systemd timer interval).";
        };

        environmentFile = lib.mkOption {
          type = lib.types.nullOr lib.types.path;
          default = config.my.cloudflare.envFile;
          defaultText = lib.literalExpression "config.my.cloudflare.envFile";
          description = "Env file with CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID. Defaults to my.cloudflare.envFile.";
        };
      };

      config = lib.mkIf cfg.enable {
        assertions = [
          {
            assertion = cfg.environmentFile != null;
            message = ''
              my.cloudflareAccess needs Cloudflare API credentials. Set
              `my.cloudflare.enable = true;` on this machine (it builds the env file
              from sops), or point my.cloudflareAccess.environmentFile at your own file.
            '';
          }
          {
            assertion =
              cfg.environmentFile != config.my.cloudflare.envFile || config.my.cloudflare.accountIdSecret != null;
            message = ''
              my.cloudflareAccess needs CLOUDFLARE_ACCOUNT_ID, which the shared
              Cloudflare env file omits until you set
              `my.cloudflare.accountIdSecret = "<sops key>";`.
            '';
          }
        ];

        my.cloudflare.restartUnits = [ "cf-access-sync.service" ];

        systemd = {
          services.cf-access-sync = {
            description = "Sync Cloudflare Access applications";
            wantedBy = [ "multi-user.target" ];
            after = [ "network-online.target" ];
            wants = [ "network-online.target" ];
            serviceConfig = {
              Type = "oneshot";
              EnvironmentFile = cfg.environmentFile;
              LoadCredential = [ "config:${cfg.configFile}" ];
              ExecStart = "${pkgs.cf}/bin/cf access sync --config %d/config --prune --apply";
              DynamicUser = true;
            };
          };

          timers.cf-access-sync = {
            description = "Periodic Cloudflare Access sync";
            wantedBy = [ "timers.target" ];
            timerConfig = {
              OnBootSec = "5min";
              OnUnitActiveSec = cfg.interval;
              RandomizedDelaySec = "5min";
              Persistent = true;
            };
          };
        };
      };
    };
}
