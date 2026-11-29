{ inputs, ... }:
let
  # Upstream hermes-agent leaves pyproject.toml at 0.0.0 and expects Nix to pass the release tag.
  hermesVersion =
    lib:
    let
      lock = builtins.fromJSON (builtins.readFile (lib.my.relativeToRoot "flake.lock"));
      ref = lock.nodes.${lock.nodes.root.inputs.hermes-agent}.original.ref or "";
      m = builtins.match "v?([0-9]+\\.[0-9]+\\.[0-9]+.*)" ref;
    in
    if m != null then builtins.head m else "0.0.0";
in
{
  flake.modules = {
    nixos.hermesCoordinator =
      {
        config,
        lib,
        options,
        pkgs,
        ...
      }:
      let
        cfg = config.my.hermesCoordinator;
        service = config.services.hermes-agent;
        inherit (lib) mkOption types;
      in
      {
        imports = [ inputs.hermes-agent.nixosModules.default ];

        options.my.hermesCoordinator = {
          enable = lib.mkEnableOption "the Hermes coding coordinator";
          model = mkOption {
            type = types.str;
            description = "Model ID for the ChatGPT subscription.";
          };
          publicUrl = mkOption {
            type = types.strMatching "https://[^/ ]+";
            description = "Private HTTPS origin served by Caddy.";
          };
          username = mkOption {
            type = types.strMatching "[A-Za-z0-9._-]+";
            description = "Webapp login name.";
          };
          passwordHashSecret = mkOption {
            type = types.str;
            description = "SOPS key for the Hermes scrypt password verifier.";
          };
          signingKeySecret = mkOption {
            type = types.str;
            description = "SOPS key for signing Webapp sessions.";
          };
          workerEndpoint = mkOption {
            type = types.str;
            description = "Rex login-server address including the worker account.";
          };
        };

        config = lib.mkIf cfg.enable (
          {
            services.hermes-agent = {
              enable = true;
              package = inputs.hermes-agent.packages.${pkgs.stdenv.hostPlatform.system}.default.override {
                version = hermesVersion lib;
              };
              extraPackages = [ inputs.rex.packages.${pkgs.stdenv.hostPlatform.system}.rex ];
              workingDirectory = "${service.stateDir}/workspace";
              documents."AGENTS.md" = ''
                Use the terminal tool to run `rex --autostart=false -S ${cfg.workerEndpoint}` with a Rex subcommand.
                Run coding tasks in a dedicated worker pane in the requested checkout. Record the checkout,
                Rex session and block IDs with the task so you can reconnect before starting another worker.
                Report the tested revision and result to the originating chat.
                The worker has no push credentials: clone over HTTPS into ~/repos and report diffs instead of pushing.
              '';
              settings = {
                model = {
                  provider = "openai-codex";
                  default = cfg.model;
                };
                webapp = {
                  enabled = true;
                  host = "127.0.0.1";
                  # OpenCloud holds most of 9100-9282 on the NAS, 9120 included.
                  port = 9480;
                  public_url = cfg.publicUrl;
                };
              };
            };
            users.users.${service.user}.packages = [ service.package ];

            sops.secrets.${cfg.passwordHashSecret} = { };
            sops.secrets.${cfg.signingKeySecret} = { };
            sops.templates."hermes-web.env" = {
              owner = "root";
              mode = "0400";
              restartUnits = [ "hermes-agent.service" ];
              content = ''
                HERMES_DASHBOARD_BASIC_AUTH_USERNAME=${cfg.username}
                HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH=${config.sops.placeholder.${cfg.passwordHashSecret}}
                HERMES_DASHBOARD_BASIC_AUTH_SECRET=${config.sops.placeholder.${cfg.signingKeySecret}}
              '';
            };
            systemd.services.hermes-agent = {
              # The upstream environmentFiles option copies its inputs into the backed-up Hermes home.
              serviceConfig.EnvironmentFile = config.sops.templates."hermes-web.env".path;
              restartTriggers = [ (pkgs.writeText "hermes-settings.json" (builtins.toJSON service.settings)) ];
              # The terminal tool runs as this user; hide NAS data (media, phone backups, other services' state).
              serviceConfig = {
                InaccessiblePaths = [ "-/tank" ];
                TemporaryFileSystem = "/var/lib:ro";
                BindPaths = [ service.stateDir ];
                # Idle is about 300 MiB; a runaway session is killed here rather than by the NAS OOM killer.
                MemoryHigh = "768M";
                MemoryMax = "1G";
              };
            };
          }
          // lib.optionalAttrs (options ? my.backup.sqliteDatabases) {
            my.backup.sqliteDatabases = lib.mkIf config.my.backup.autoDetectSqlite {
              hermes = "${service.stateDir}/.hermes/state.db";
            };
          }
        );
      };

    darwin.hermesCoordinator =
      {
        config,
        lib,
        pkgs,
        ...
      }:
      let
        cfg = config.my.hermesCoordinator;
        inherit (lib) mkOption types;
        inherit (pkgs.stdenv.hostPlatform) system;

        # Upstream v0.23.3 pins a Linux pnpm-deps FOD hash; bump on hermes-agent upgrades.
        hermesPkg = inputs.hermes-agent.packages.${system}.default.override (prev: {
          version = hermesVersion lib;
          callPackage =
            fn: args:
            prev.callPackage fn (
              args
              // lib.optionalAttrs (baseNameOf (toString fn) == "lib.nix") {
                fetchPnpmDeps =
                  drvArgs:
                  (prev.callPackage ({ fetchPnpmDeps }: fetchPnpmDeps) { }) (
                    drvArgs
                    // {
                      hash = "sha256-W5V/4xsKZKolR2MQL5GN9GBa7844IPNmKVTTcLaZnvI=";
                    }
                  );
              }
            );
        });
        codexPkg = inputs.llm-agents.packages.${system}.codex;
        rexPkg = inputs.rex.packages.${system}.rex;

        hermesHome = "${cfg.stateDir}/.hermes";
        workspaceDir = "${cfg.stateDir}/workspace";
        reposDir = "${cfg.stateDir}/repos";
        logDir = "${cfg.stateDir}/logs";

        runtimePath =
          lib.makeBinPath [
            hermesPkg
            codexPkg
            rexPkg
            pkgs.git
            pkgs.ripgrep
            pkgs.bash
            pkgs.coreutils
          ]
          + ":/nix/var/nix/profiles/default/bin:/usr/bin:/bin:/usr/sbin:/sbin";

        hermesConfig = (pkgs.formats.yaml { }).generate "hermes-config.yaml" {
          model = {
            provider = "openai-codex";
            default = cfg.model;
          };
          terminal.cwd = workspaceDir;
          webapp = {
            enabled = true;
            host = "127.0.0.1";
            inherit (cfg) port;
            public_url = cfg.publicUrl;
          };
        };

        agentsMd = pkgs.writeText "hermes-AGENTS.md" (
          (
            if cfg.rex.enable then
              ''
                For macOS, Apple Silicon, or general coding tasks, use the terminal tool to run
                `rex --autostart=false` in a dedicated local worker pane in ~/repos (`codex`, `git`,
                and `ripgrep` are installed locally).
              ''
            else
              ''
                For macOS, Apple Silicon, or general coding tasks, work locally in ~/repos.
                `codex`, `git`, and `ripgrep` are installed locally.
              ''
          )
          + lib.optionalString (cfg.workerEndpoint != null) ''
            For Linux, NixOS, Docker, or KVM tasks, use the terminal tool to run
            `rex --autostart=false -S ${cfg.workerEndpoint}` in a dedicated remote worker pane in ~/repos.
          ''
          + ''
            Record the checkout, Rex session, and block IDs with the task so you can reconnect
            before starting another worker.
            Report the tested revision and result to the originating chat.
            Neither this host nor the remote worker has push credentials: clone over HTTPS into
            ~/repos and report diffs instead of pushing.
          ''
        );

        rexServerArgs = [
          "server"
          "run"
          "--state-dir"
          "${cfg.stateDir}/.local/state/rex"
        ]
        ++ lib.optionals (cfg.rex.tailnetPort != null) [
          "--extra-listen"
          "tailnet://:${toString cfg.rex.tailnetPort}"
          "--tailnet-allow-identified"
          "--tailscaled-socket"
          "/var/run/tailscaled.socket"
        ];

        hermesRexLaunch = pkgs.writeShellScript "hermes-rex-launch" (
          ''
            set -euo pipefail
          ''
          + lib.optionalString (cfg.rex.tailnetPort != null) ''
            [ -S /var/run/tailscaled.socket ] || exit 1
            ${pkgs.tailscale}/bin/tailscale ip -4 >/dev/null 2>&1 || exit 1
          ''
          + ''
            exec ${rexPkg}/bin/rex ${lib.escapeShellArgs rexServerArgs}
          ''
        );

        gitConfig = pkgs.writeText "hermes-gitconfig" ''
          [user]
            name = ${cfg.gitUserName}
            email = ${cfg.gitUserEmail}
          [init]
            defaultBranch = main
        '';

        # Embeds config/AGENTS store paths so nix-darwin reloads launchd on config changes.
        hermesLaunch = pkgs.writeShellScript "hermes-coordinator-launch" ''
          set -euo pipefail
          # config=${hermesConfig} agents=${agentsMd} gitconfig=${gitConfig}
          env_file=${lib.escapeShellArg config.sops.templates."hermes-web.env".path}
          [ -r "$env_file" ] || exit 1
          # Read KEY=VALUE literally so `$` in scrypt password hashes is not shell-expanded.
          while IFS='=' read -r k v || [ -n "$k" ]; do
            case "$k" in "" | \#*) continue ;; esac
            export "$k=$v"
          done < "$env_file"
          exec ${hermesPkg}/bin/hermes gateway run --replace --external-supervisor
        '';

        hermesCtl = pkgs.writeShellScriptBin "hermes-ctl" ''
          set -euo pipefail
          cd /
          exec /usr/bin/sudo -Hu ${lib.escapeShellArg cfg.user} \
            /usr/bin/env \
            HOME=${lib.escapeShellArg cfg.stateDir} \
            HERMES_HOME=${lib.escapeShellArg hermesHome} \
            PATH=${lib.escapeShellArg runtimePath} \
            /bin/sh -c 'cd "$1" && shift && exec "$@"' _ ${lib.escapeShellArg workspaceDir} "$@"
        '';

        pfAnchorName = "org.homelab.hermes-egress";
        pfAnchorPath = "/etc/pf.anchors/${pfAnchorName}";
        pfFamily = addr: if lib.hasInfix ":" addr then "inet6" else "inet";

        pfRules = ''
          # Outbound confinement for the isolated Hermes coordinator user.
          table <hermes_private4> const { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10 }
          table <hermes_private6> const { fc00::/7, fe80::/10, fd7a:115c:a1e0::/48 }

          ${lib.optionalString (cfg.rex.enable && cfg.rex.tailnetPort != null) ''
            pass in quick inet proto tcp from 100.64.0.0/10 to 100.64.0.0/10 port ${toString cfg.rex.tailnetPort} keep state
            pass in quick inet6 proto tcp from fd7a:115c:a1e0::/48 to fd7a:115c:a1e0::/48 port ${toString cfg.rex.tailnetPort} keep state
          ''}
          ${lib.concatMapStringsSep "\n" (
            addr:
            "pass out quick ${pfFamily addr} proto { udp, tcp } to ${addr} port 53 user ${toString cfg.uid}"
          ) cfg.pf.allowedDnsServers}
          ${lib.concatMapStringsSep "\n" (
            ep:
            "pass out quick ${pfFamily ep.address} proto tcp to ${ep.address} port ${toString ep.port} user ${toString cfg.uid}"
          ) cfg.pf.allowedTcpEndpoints}

          block return out quick inet to <hermes_private4> user ${toString cfg.uid}
          block return out quick inet6 to <hermes_private6> user ${toString cfg.uid}
        '';

        pfLoadScript = pkgs.writeShellScript "hermes-pf-load" ''
          set -euo pipefail
          # rules=${pkgs.writeText "hermes-pf-rules" pfRules}
          anchor=${lib.escapeShellArg pfAnchorName}
          anchor_file=${lib.escapeShellArg pfAnchorPath}
          if ! /usr/bin/grep -Fq "anchor \"$anchor\"" /etc/pf.conf; then
            printf '\nanchor "%s"\nload anchor "%s" from "%s"\n' "$anchor" "$anchor" "$anchor_file" >> /etc/pf.conf
            /sbin/pfctl -f /etc/pf.conf
          else
            /sbin/pfctl -a "$anchor" -f "$anchor_file"
          fi
          if [ ! -f /var/run/hermes-pf.enabled ] && /sbin/pfctl -E >/dev/null 2>&1; then
            : > /var/run/hermes-pf.enabled
          fi
        '';
      in
      {
        options.my.hermesCoordinator = {
          enable = lib.mkEnableOption "the Hermes coding coordinator";
          model = mkOption {
            type = types.str;
            description = "Model ID for the ChatGPT subscription.";
          };
          publicUrl = mkOption {
            type = types.strMatching "https://[^/ ]+";
            description = "Private HTTPS origin served by Caddy.";
          };
          port = mkOption {
            type = types.port;
            default = 9480;
            description = "Loopback HTTP port of the Hermes Webapp.";
          };
          username = mkOption {
            type = types.strMatching "[A-Za-z0-9._-]+";
            description = "Webapp login name.";
          };
          passwordHashSecret = mkOption {
            type = types.str;
            description = "SOPS key for the Hermes scrypt password verifier.";
          };
          signingKeySecret = mkOption {
            type = types.str;
            description = "SOPS key for signing Webapp sessions.";
          };
          workerEndpoint = mkOption {
            type = types.nullOr types.str;
            default = null;
            description = "Optional remote Rex login-server address for Linux coding tasks.";
          };
          gitUserName = mkOption {
            type = types.str;
            description = "Git user.name written to the coordinator account's .gitconfig.";
          };
          gitUserEmail = mkOption {
            type = types.str;
            description = "Git user.email written to the coordinator account's .gitconfig.";
          };
          user = mkOption {
            type = types.str;
            default = "hermes";
            description = "Dedicated hidden macOS user running the Hermes daemon.";
          };
          group = mkOption {
            type = types.str;
            default = "hermes";
            description = "Dedicated macOS group for the Hermes daemon (isolated from staff).";
          };
          uid = mkOption {
            type = types.int;
            default = 450;
            description = "UID for the dedicated Hermes service user.";
          };
          gid = mkOption {
            type = types.int;
            default = 450;
            description = "GID for the dedicated Hermes service group.";
          };
          stateDir = mkOption {
            type = types.str;
            default = "/var/lib/hermes";
            description = "Private 0700 home and state directory for the Hermes service user.";
          };
          rex = {
            enable = lib.mkOption {
              type = types.bool;
              default = true;
              description = "Run a persistent Rex server under the Hermes service user for local coding sessions.";
            };
            tailnetPort = mkOption {
              type = types.nullOr types.port;
              default = null;
              description = "Optional tailnet TCP port for remote attach via Tailscale WhoIs (admits peers permitted by Headscale ACLs).";
            };
          };
          pf = {
            enable = lib.mkOption {
              type = types.bool;
              default = true;
              description = "Enforce macOS pf per-UID outbound egress confinement for the Hermes user.";
            };
            allowedDnsServers = mkOption {
              type = types.listOf types.str;
              default = [ "100.100.100.100" ];
              description = "DNS server IPs the Hermes user may query on port 53.";
            };
            allowedTcpEndpoints = mkOption {
              type = types.listOf (
                types.submodule {
                  options = {
                    address = mkOption {
                      type = types.str;
                      description = "Allowed private/tailnet destination IP address.";
                    };
                    port = mkOption {
                      type = types.port;
                      description = "Allowed destination TCP port.";
                    };
                  };
                }
              );
              default = [ ];
              description = "Explicit private/tailnet TCP endpoints the Hermes user may reach.";
            };
          };
        };

        config = lib.mkIf cfg.enable (
          lib.mkMerge [
            {
              users = {
                knownGroups = [ cfg.group ];
                knownUsers = [ cfg.user ];
                groups.${cfg.group}.gid = cfg.gid;
                users.${cfg.user} = {
                  inherit (cfg) uid gid;
                  home = cfg.stateDir;
                  createHome = false;
                  isHidden = true;
                  shell = "${pkgs.bash}/bin/bash";
                  description = "Hermes Agent Coordinator";
                };
              };

              environment.systemPackages = [ hermesCtl ];

              sops = {
                secrets.${cfg.passwordHashSecret} = { };
                secrets.${cfg.signingKeySecret} = { };
                templates."hermes-web.env" = {
                  owner = cfg.user;
                  inherit (cfg) group;
                  mode = "0400";
                  content = ''
                    HERMES_DASHBOARD_BASIC_AUTH_USERNAME=${cfg.username}
                    HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH=${config.sops.placeholder.${cfg.passwordHashSecret}}
                    HERMES_DASHBOARD_BASIC_AUTH_SECRET=${config.sops.placeholder.${cfg.signingKeySecret}}
                  '';
                };
              };

              # Provision private state, config, and logs after user creation and before launchd starts.
              system.activationScripts.users.text = lib.mkAfter ''
                /usr/bin/install -d -m 0755 /var/lib
                /usr/bin/install -d -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                  ${lib.escapeShellArg cfg.stateDir} \
                  ${lib.escapeShellArg hermesHome} \
                  ${lib.escapeShellArg "${hermesHome}/cron"} \
                  ${lib.escapeShellArg "${hermesHome}/sessions"} \
                  ${lib.escapeShellArg "${hermesHome}/logs"} \
                  ${lib.escapeShellArg "${hermesHome}/memories"} \
                  ${lib.escapeShellArg "${hermesHome}/plugins"} \
                  ${lib.escapeShellArg workspaceDir} \
                  ${lib.escapeShellArg reposDir} \
                  ${lib.escapeShellArg logDir} \
                  ${lib.escapeShellArg "${cfg.stateDir}/Library/Application Support/rex"} \
                  ${lib.escapeShellArg "${cfg.stateDir}/.local/state/rex"}
                /usr/bin/install -m 0600 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                  ${hermesConfig} ${lib.escapeShellArg "${hermesHome}/config.yaml"}
                /usr/bin/install -m 0600 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                  ${pkgs.writeText "hermes-managed" "nix-darwin"} ${lib.escapeShellArg "${hermesHome}/.managed"}
                /usr/bin/install -m 0644 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                  ${gitConfig} ${lib.escapeShellArg "${cfg.stateDir}/.gitconfig"}
                /bin/ln -sfn ${agentsMd} ${lib.escapeShellArg "${workspaceDir}/AGENTS.md"}
              '';

              launchd.daemons.hermes-agent = {
                serviceConfig = {
                  # Matches upstream macOS launchd label so Hermes's orphan reaper excludes it.
                  Label = "ai.hermes.gateway";
                  ProgramArguments = [ "${hermesLaunch}" ];
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = workspaceDir;
                  RunAtLoad = true;
                  KeepAlive = true;
                  ThrottleInterval = 5;
                  ProcessType = "Background";
                  StandardOutPath = "${logDir}/gateway.stdout.log";
                  StandardErrorPath = "${logDir}/gateway.stderr.log";
                  EnvironmentVariables = {
                    HOME = cfg.stateDir;
                    HERMES_HOME = hermesHome;
                    HERMES_MANAGED = "nix-darwin";
                    PATH = runtimePath;
                  };
                };
              };
            }
            (lib.mkIf cfg.rex.enable {
              launchd.daemons.hermes-rex = {
                serviceConfig = {
                  Label = "org.nixos.hermes-rex";
                  ProgramArguments = [ "${hermesRexLaunch}" ];
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = reposDir;
                  RunAtLoad = true;
                  KeepAlive = true;
                  ThrottleInterval = 5;
                  ProcessType = "Background";
                  StandardOutPath = "${logDir}/rex.stdout.log";
                  StandardErrorPath = "${logDir}/rex.stderr.log";
                  EnvironmentVariables = {
                    HOME = cfg.stateDir;
                    HERMES_HOME = hermesHome;
                    PATH = runtimePath;
                  };
                };
              };
            })
            (lib.mkIf cfg.pf.enable {
              environment.etc."pf.anchors/${pfAnchorName}".text = pfRules;

              launchd.daemons.hermes-pf = {
                serviceConfig = {
                  Label = "org.nixos.hermes-pf";
                  ProgramArguments = [ "${pfLoadScript}" ];
                  RunAtLoad = true;
                  KeepAlive = false;
                };
              };

              system.activationScripts.postActivation.text = lib.mkAfter ''
                ${pfLoadScript}
              '';
            })
          ]
        );
      };
  };
}
