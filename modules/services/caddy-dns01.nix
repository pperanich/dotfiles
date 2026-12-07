# Caddy with Cloudflare DNS-01 ACME: shared plugin pin, API token env
# wiring, and acme_dns global config. Machines add their own vhosts and
# extra globalConfig lines.
_:
let
  mkCaddyPackage =
    {
      pkgs,
      lib,
      crowdsecBouncer ? false,
    }:
    pkgs.caddy.withPlugins {
      # v0.2.4 is the first release that accepts Cloudflare's `cfut_` token format.
      plugins = [
        "github.com/caddy-dns/cloudflare@v0.2.4"
      ]
      ++ lib.optional crowdsecBouncer "github.com/hslatman/caddy-crowdsec-bouncer@v0.15.0";
      # caddy 2.11.9; on a bump, set lib.fakeHash and build to get the new hashes
      hash =
        if crowdsecBouncer then
          "sha256-pRaQvvbFbgHcZKf7z/X1oNheFG8wAFBeWdrtavaMWjM="
        else
          "sha256-rpvV/CHi6aqTqJbMtoSDuOUIENkhOdXwbOiXtOkJEmw=";
    };
in
{
  flake.modules = {
    nixos.caddyDns01 =
      {
        config,
        lib,
        pkgs,
        ...
      }:
      let
        cfg = config.my.caddyDns01;
        mkEnvVar =
          key: "CADDY_SECRET_" + lib.toUpper (lib.replaceStrings [ "-" "/" "." ] [ "_" "_" "_" ] key);
      in
      {
        options.my.caddyDns01 = {
          enable = lib.mkEnableOption "Caddy with Cloudflare DNS-01 certificates";
          crowdsecBouncer = lib.mkEnableOption "CrowdSec HTTP bouncer plugin compiled into Caddy";

          secrets = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            example = [ "sunshine-basic-auth" ];
            description = "sops keys rendered into Caddy's EnvironmentFile; reference via placeholders.<key>.";
          };

          placeholders = lib.mkOption {
            type = lib.types.attrsOf lib.types.str;
            readOnly = true;
            default = lib.genAttrs cfg.secrets (k: "{$" + mkEnvVar k + "}");
            description = "Read-only Caddy env-var placeholders for each key in my.caddyDns01.secrets.";
          };
        };

        config = lib.mkIf cfg.enable (
          lib.mkMerge [
            {
              assertions = [
                {
                  assertion = config.my.cloudflare.envFile != null;
                  message = ''
                    my.caddyDns01 needs Cloudflare API credentials for the DNS-01 solver.
                    Set `my.cloudflare.enable = true;` on this machine — it builds the env
                    file from the sops key named by my.cloudflare.apiTokenSecret.
                  '';
                }
              ];

              my.cloudflare.restartUnits = [ "caddy.service" ];

              services.caddy = {
                enable = true;
                package = mkCaddyPackage {
                  inherit pkgs lib;
                  inherit (cfg) crowdsecBouncer;
                };
                environmentFile = config.my.cloudflare.envFile;
                globalConfig = lib.mkBefore ''
                  acme_dns cloudflare {env.CLOUDFLARE_API_TOKEN}
                '';
              };
            }
            (lib.mkIf (cfg.secrets != [ ]) {
              sops = {
                secrets = lib.genAttrs cfg.secrets (_: { });
                templates."caddy-secrets.env" = {
                  content = lib.concatMapStringsSep "\n" (
                    k: "${mkEnvVar k}=${config.sops.placeholder.${k}}"
                  ) cfg.secrets;
                  restartUnits = [ "caddy.service" ];
                };
              };

              systemd.services.caddy.serviceConfig.EnvironmentFile = [
                config.sops.templates."caddy-secrets.env".path
              ];
            })
          ]
        );
      };

    darwin.caddyDns01 =
      {
        config,
        lib,
        pkgs,
        ...
      }:
      let
        cfg = config.my.caddyDns01;
        caddyPkg = mkCaddyPackage { inherit pkgs lib; };
        mkEnvVar =
          key: "CADDY_SECRET_" + lib.toUpper (lib.replaceStrings [ "-" "/" "." ] [ "_" "_" "_" ] key);
        caddyfile = pkgs.writeText "Caddyfile" (
          ''
            {
              admin off
              acme_dns cloudflare {env.CLOUDFLARE_API_TOKEN}
              ${cfg.globalConfig}
            }
          ''
          + lib.concatStringsSep "\n\n" (
            lib.mapAttrsToList (
              host: vhost:
              let
                safeHost = lib.replaceStrings [ "/" ":" " " ] [ "_" "_" "_" ] host;
              in
              ''
                ${host} {
                  ${lib.optionalString (
                    vhost.listenAddresses != [ ]
                  ) "bind ${lib.concatStringsSep " " vhost.listenAddresses}"}
                  ${lib.optionalString vhost.accessLog ''
                    log {
                      output file ${cfg.logDir}/access-${safeHost}.log {
                        mode 0640
                        roll_size 20MiB
                        roll_keep 5
                      }
                      format json
                    }
                  ''}
                  ${vhost.extraConfig}
                }
              ''
            ) cfg.virtualHosts
          )
        );
        loadEnvLoop = file: ''
          [ -r ${lib.escapeShellArg file} ] || exit 1
          while IFS='=' read -r k v || [ -n "$k" ]; do
            case "$k" in "" | \#*) continue ;; esac
            export "$k=$v"
          done < ${lib.escapeShellArg file}
        '';
        caddyLaunch = pkgs.writeShellScript "caddy-dns01-launch" (
          ''
            set -euo pipefail
            /usr/bin/install -d -m 0750 ${lib.escapeShellArg cfg.stateDir} ${lib.escapeShellArg cfg.logDir}
          ''
          + loadEnvLoop (toString config.my.cloudflare.envFile)
          + lib.optionalString (cfg.secrets != [ ]) (
            loadEnvLoop config.sops.templates."caddy-secrets.env".path
          )
          + ''
            export HOME=${lib.escapeShellArg cfg.stateDir}
            export XDG_DATA_HOME=${lib.escapeShellArg "${cfg.stateDir}/data"}
            export XDG_CONFIG_HOME=${lib.escapeShellArg "${cfg.stateDir}/config"}
            exec ${lib.getExe caddyPkg} run --config ${caddyfile} --adapter caddyfile
          ''
        );
      in
      {
        options.my.caddyDns01 = {
          enable = lib.mkEnableOption "Caddy with Cloudflare DNS-01 certificates";

          secrets = lib.mkOption {
            type = lib.types.listOf lib.types.str;
            default = [ ];
            example = [ "git-broker/basic-auth" ];
            description = "sops keys rendered into Caddy's environment; reference via placeholders.<key>.";
          };

          placeholders = lib.mkOption {
            type = lib.types.attrsOf lib.types.str;
            readOnly = true;
            default = lib.genAttrs cfg.secrets (k: "{$" + mkEnvVar k + "}");
            description = "Read-only Caddy env-var placeholders for each key in my.caddyDns01.secrets.";
          };

          globalConfig = lib.mkOption {
            type = lib.types.lines;
            default = "auto_https disable_redirects";
            description = "Global Caddyfile directives added inside the top-level options block.";
          };

          virtualHosts = lib.mkOption {
            type = lib.types.attrsOf (
              lib.types.submodule {
                options = {
                  listenAddresses = lib.mkOption {
                    type = lib.types.listOf lib.types.str;
                    default = [ ];
                    description = "Optional explicit bind addresses for this virtual host.";
                  };
                  accessLog = lib.mkOption {
                    type = lib.types.bool;
                    default = true;
                    description = "Write rotated JSON access logs for this virtual host.";
                  };
                  extraConfig = lib.mkOption {
                    type = lib.types.lines;
                    default = "";
                    description = "Caddyfile body for this virtual host.";
                  };
                };
              }
            );
            default = { };
            description = "Virtual hosts served by the Darwin Caddy daemon.";
          };

          stateDir = lib.mkOption {
            type = lib.types.str;
            default = "/var/lib/caddy";
            description = "Persistent state directory for Caddy ACME certificates and config.";
          };

          logDir = lib.mkOption {
            type = lib.types.str;
            default = "/var/log/caddy";
            description = "Log directory for Caddy stdout/stderr logs.";
          };
        };

        config = lib.mkIf cfg.enable (
          lib.mkMerge [
            {
              assertions = [
                {
                  assertion = config.my.cloudflare.envFile != null;
                  message = ''
                    my.caddyDns01 needs Cloudflare API credentials for the DNS-01 solver.
                    Set `my.cloudflare.enable = true;` on this machine — it builds the env
                    file from the sops key named by my.cloudflare.apiTokenSecret.
                  '';
                }
              ];

              system.activationScripts.etc.text = lib.mkAfter ''
                /usr/bin/install -d -m 0755 /var/lib
                /usr/bin/install -d -m 0750 ${lib.escapeShellArg cfg.stateDir} ${lib.escapeShellArg cfg.logDir}
              '';

              launchd.daemons.caddy = {
                command = "${caddyLaunch}";
                serviceConfig = {
                  Label = "org.nixos.caddy";
                  RunAtLoad = true;
                  KeepAlive = true;
                  ThrottleInterval = 5;
                  ProcessType = "Background";
                  StandardOutPath = "${cfg.logDir}/caddy.stdout.log";
                  StandardErrorPath = "${cfg.logDir}/caddy.stderr.log";
                };
              };

              # Run after sops-install-secrets (mkAfter=1500) so rotated secrets take effect on switch.
              system.activationScripts.postActivation.text = lib.mkOrder 2000 ''
                if /bin/launchctl print system/org.nixos.caddy >/dev/null 2>&1; then
                  /bin/launchctl kickstart -k system/org.nixos.caddy >/dev/null 2>&1 || true
                fi
              '';
            }
            (lib.mkIf (cfg.secrets != [ ]) {
              sops = {
                secrets = lib.genAttrs cfg.secrets (_: { });
                templates."caddy-secrets.env" = {
                  owner = "root";
                  group = "wheel";
                  mode = "0400";
                  content = lib.concatMapStringsSep "\n" (
                    k: "${mkEnvVar k}=${config.sops.placeholder.${k}}"
                  ) cfg.secrets;
                };
              };
            })
          ]
        );
      };
  };
}
