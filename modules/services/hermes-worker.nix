# Isolated NixOS Linux coding worker accounts reached over Rex by a Hermes coordinator.
{ inputs, ... }:
{
  flake.modules.nixos.hermesWorker =
    {
      config,
      lib,
      modules,
      options,
      pkgs,
      utils,
      ...
    }:
    let
      cfg = config.my.hermesWorker;
      inherit (lib) mkOption types;

      forge = lib.my.forgeLogin {
        inherit config lib pkgs;
        module = "hermesWorker";
        scriptPrefix = "hermes-worker";
      };
      inherit (forge) giteaTokenPath githubEnvVars githubGhWrapper;
      teaConfigPath = config.sops.templates."hermes-tea-config.yml".path;

      workerEnvFor =
        user:
        cfg.extraEnv
        // lib.optionalAttrs cfg.gitea.enable {
          HERMES_GITEA_URL = cfg.gitea.baseUrl;
          HERMES_GITEA_TOKEN_FILE = giteaTokenPath;
        }
        // lib.optionalAttrs cfg.github.enable githubEnvVars
        // lib.optionalAttrs cfg.wikiSync.enable {
          HERMES_WIKI_DIR = "/home/${user}/${cfg.wikiSync.targetSubdir}";
        };

      workerGitConfig = pkgs.writeText "hermes-worker-gitconfig" (
        ''
          [user]
            name = ${cfg.gitUserName}
            email = ${cfg.gitUserEmail}
          [init]
            defaultBranch = main
        ''
        + forge.gitConfig
      );
    in
    {
      options.my.hermesWorker = {
        enable = lib.mkEnableOption "isolated Linux coding worker accounts for Hermes";

        users = mkOption {
          type = types.listOf (types.strMatching "[a-z_][a-z0-9_-]*");
          default = [ "hermes" ];
          description = "Dedicated unprivileged Linux worker account names.";
        };

        principals = mkOption {
          type = types.listOf types.str;
          default = [
            "tailscale:tag:agent-host"
            "tailscale:tag:admin"
            "tailscale:tag:mobile"
          ];
          description = "Tailnet principals admitted by the Rex login server to each worker account.";
        };

        gitUserName = mkOption {
          type = types.str;
          default = "Preston Peranich";
          description = "Git user.name written to each worker account's .gitconfig.";
        };

        gitUserEmail = mkOption {
          type = types.str;
          default = "pperanich@gmail.com";
          description = "Git user.email written to each worker account's .gitconfig.";
        };

        wslConfinement = lib.mkEnableOption "WSL interop (/run/WSL) and Windows drive (/mnt) ACL denial for worker accounts";

        homeManager.enable = mkOption {
          type = types.bool;
          default = true;
          description = "Manage each worker account's stowed dotfiles, zsh shell, dev tools, and AI CLI tools via Home Manager (`home-profiles/hermes`).";
        };

        extraEnv = mkOption {
          type = types.attrsOf types.str;
          default = { };
          description = "Extra environment variables exported into each worker account's shell profile.";
        };

        extraPackages = mkOption {
          type = types.listOf types.package;
          default = [ ];
          description = "Extra Nix packages installed on PATH for each worker account.";
        };

        inherit (forge.options) gitea github;

        wikiSync = {
          enable = lib.mkEnableOption "periodic read-only filtered sparse-checkout sync of the Hermes wiki";
          repoUrl = mkOption {
            type = types.nullOr types.str;
            default = null;
            description = "Git HTTPS URL of the wiki repository to sparse-checkout for each worker.";
          };
          targetSubdir = mkOption {
            type = types.strMatching "[A-Za-z0-9._-]+";
            default = "wiki";
            description = "Subdirectory under each worker's home directory receiving the filtered wiki checkout.";
          };
          interval = mkOption {
            type = types.str;
            default = "15m";
            description = "Systemd timer OnUnitActiveSec interval between wiki sync runs.";
          };
          excludePaths = mkOption {
            type = types.listOf types.str;
            default = [
              "personal/"
              "sources/"
              "overview/homelab-topology.md"
            ];
            description = "Wiki-relative paths excluded from the worker sparse-checkout and verified absent on disk.";
          };
        };

        egressFirewall = {
          enable = lib.mkEnableOption "per-UID nftables outbound private-network confinement for worker accounts";
          allowedDnsServers = mkOption {
            type = types.listOf types.str;
            default = [ ];
            description = "Private DNS server IPs workers may query on UDP/TCP 53.";
          };
          allowedTcpEndpoints = mkOption {
            type = types.listOf (
              types.submodule {
                options = {
                  address = mkOption {
                    type = types.str;
                    description = "Allowed private destination IPv4 or IPv6 address.";
                  };
                  port = mkOption {
                    type = types.port;
                    description = "Allowed destination TCP port.";
                  };
                };
              }
            );
            default = [ ];
            description = "Explicit private TCP endpoints workers may connect to.";
          };
          blockedLoopbackPorts = mkOption {
            type = types.listOf types.port;
            default = [ ];
            description = "Loopback TCP ports blocked for worker UIDs (e.g. mirrored host admin ports).";
          };
        };
      };

      config = lib.mkIf cfg.enable (
        lib.mkMerge [
          {
            assertions = [
              {
                assertion = (!cfg.homeManager.enable) || (options ? home-manager);
                message = "my.hermesWorker.homeManager.enable requires the NixOS home-manager module (modules.nixos.base).";
              }
              {
                assertion = (!cfg.wikiSync.enable) || (cfg.wikiSync.repoUrl != null && cfg.wikiSync.repoUrl != "");
                message = "my.hermesWorker.wikiSync.repoUrl must be set when my.hermesWorker.wikiSync.enable is true.";
              }
            ]
            ++ forge.assertions;

            users.users = lib.genAttrs cfg.users (_: {
              isNormalUser = true;
              homeMode = "0700";
              linger = true;
              shell = if cfg.homeManager.enable then pkgs.zsh else pkgs.bash;
              extraGroups =
                lib.optionals cfg.gitea.enable [ "hermes-gitea" ]
                ++ lib.optionals cfg.github.enable [ "hermes-github" ];
              packages =
                lib.optionals (!cfg.homeManager.enable) (
                  [
                    inputs.llm-agents.packages.${pkgs.stdenv.hostPlatform.system}.codex
                    pkgs.git
                    pkgs.ripgrep
                  ]
                  ++ cfg.extraPackages
                )
                ++ lib.optional cfg.gitea.enable pkgs.tea
                ++ lib.optional (cfg.github.enable && !cfg.homeManager.enable) githubGhWrapper;
            });

            systemd.tmpfiles.rules = lib.concatMap (
              user:
              lib.optionals cfg.wslConfinement [
                "a+ /run/WSL - - - - u:${user}:---"
                "a+ /mnt - - - - u:${user}:---"
              ]
              ++ [
                "d /home/${user}/repos 0700 ${user} users -"
                "L+ /home/${user}/.gitconfig - - - - ${workerGitConfig}"
              ]
              ++ lib.optionals cfg.gitea.enable [
                "d /home/${user}/.config 0700 ${user} users -"
                "d /home/${user}/.config/tea 0700 ${user} users -"
                "L+ /home/${user}/.config/tea/config.yml - - - - ${teaConfigPath}"
              ]
            ) cfg.users;
          }
          (lib.optionalAttrs (options ? services.rex.loginServer) {
            services.rex.loginServer.accounts = lib.genAttrs cfg.users (_: {
              inherit (cfg) principals;
            });
          })
          (lib.mkIf cfg.homeManager.enable (
            {
              programs.zsh = {
                enable = lib.mkDefault true;
                enableCompletion = lib.mkDefault false;
              };
            }
            // lib.optionalAttrs (options ? home-manager) {
              home-manager = {
                useUserPackages = lib.mkDefault true;
                extraSpecialArgs.pkgs = lib.mkDefault pkgs;
                users = lib.genAttrs cfg.users (user: {
                  imports = [
                    (
                      { config, lib, ... }:
                      import (lib.my.relativeToRoot "home-profiles/hermes") {
                        inherit (modules) homeManager;
                        inherit config lib;
                      }
                    )
                  ];
                  # Escape workerEnv explicitly so quoted or JSON values stay valid in hm-session-vars.sh.
                  home.packages = cfg.extraPackages ++ lib.optional cfg.github.enable githubGhWrapper;
                  home.sessionVariablesExtra = lib.concatStrings (
                    lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}\n") (workerEnvFor user)
                  );
                });
              };
            }
          ))
          (lib.mkIf cfg.gitea.enable {
            users.groups.hermes-gitea = { };
            sops = {
              secrets.${cfg.gitea.tokenSecret} = {
                owner = "root";
                group = "hermes-gitea";
                mode = "0440";
              };
              templates."hermes-tea-config.yml" = {
                owner = "root";
                group = "hermes-gitea";
                mode = "0440";
                content = forge.teaConfig;
              };
            };
          })
          (lib.mkIf cfg.github.enable {
            users.groups.hermes-github = { };
            sops.secrets = lib.mapAttrs' (
              _: ownerCfg:
              lib.nameValuePair ownerCfg.tokenSecret {
                owner = "root";
                group = "hermes-github";
                mode = "0440";
              }
            ) cfg.github.owners;
          })
          (lib.mkIf cfg.wikiSync.enable {
            systemd.services = builtins.listToAttrs (
              map (
                user:
                let
                  wikiDir = "/home/${user}/${cfg.wikiSync.targetSubdir}";
                in
                lib.nameValuePair "hermes-wiki-sync-${user}" {
                  description = "Sync filtered read-only Hermes wiki for ${user}";
                  after = [
                    "network-online.target"
                    "nscd.service"
                    "tailscaled.service"
                  ]
                  ++ lib.optional cfg.egressFirewall.enable "hermes-worker-egress.service";
                  wants = [ "network-online.target" ];
                  path = [
                    pkgs.git
                    pkgs.coreutils
                    pkgs.hermes-wiki-sync
                  ];
                  environment = {
                    HOME = "/home/${user}";
                    HERMES_WIKI_DIR = wikiDir;
                  }
                  // lib.optionalAttrs cfg.gitea.enable {
                    HERMES_GITEA_URL = cfg.gitea.baseUrl;
                    HERMES_GITEA_TOKEN_FILE = giteaTokenPath;
                  };
                  serviceConfig = {
                    Type = "oneshot";
                    User = user;
                    Group = "users";
                    SupplementaryGroups = lib.optional cfg.gitea.enable "hermes-gitea";
                    ExecStart = lib.concatMapStringsSep " " utils.escapeSystemdExecArg (
                      [
                        (lib.getExe pkgs.hermes-wiki-sync)
                        cfg.wikiSync.repoUrl
                        wikiDir
                      ]
                      ++ cfg.wikiSync.excludePaths
                    );
                  };
                }
              ) cfg.users
            );

            systemd.timers = builtins.listToAttrs (
              map (
                user:
                lib.nameValuePair "hermes-wiki-sync-${user}" {
                  description = "Periodic filtered read-only Hermes wiki sync for ${user}";
                  wantedBy = [ "timers.target" ];
                  timerConfig = {
                    OnActiveSec = "2m";
                    OnUnitActiveSec = cfg.wikiSync.interval;
                    RandomizedDelaySec = "1m";
                  };
                }
              ) cfg.users
            );
          })
          (lib.mkIf cfg.egressFirewall.enable (
            let
              ef = cfg.egressFirewall;
              isV6 = addr: lib.hasInfix ":" addr;
              dnsRule =
                addr:
                let
                  fam = if isV6 addr then "ip6" else "ip";
                in
                "    ${fam} daddr ${addr} meta l4proto { tcp, udp } th dport 53 accept";
              tcpRule =
                ep:
                let
                  fam = if isV6 ep.address then "ip6" else "ip";
                in
                "    ${fam} daddr ${ep.address} tcp dport ${toString ep.port} accept";
              loopPortSet = lib.concatMapStringsSep ", " toString ef.blockedLoopbackPorts;
              nftApply = pkgs.writeShellScript "hermes-worker-egress-apply" ''
                set -euo pipefail
                uids=""
                for u in ${lib.concatMapStringsSep " " lib.escapeShellArg cfg.users}; do
                  uid=$(${pkgs.coreutils}/bin/id -u "$u")
                  uids="''${uids:+$uids, }$uid"
                done
                ${pkgs.nftables}/bin/nft -f - <<EOF
                table inet hermes_worker_egress
                delete table inet hermes_worker_egress
                table inet hermes_worker_egress {
                  set private4 {
                    type ipv4_addr
                    flags interval
                    auto-merge
                    elements = { 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 }
                  }
                  set private6 {
                    type ipv6_addr
                    flags interval
                    auto-merge
                    elements = { fc00::/7, fe80::/10 }
                  }
                  chain output {
                    type filter hook output priority filter - 5; policy accept;
                    meta skuid != { $uids } return
                    ct state established,related accept
                ${lib.optionalString (ef.blockedLoopbackPorts != [ ]) ''
                  ip daddr 127.0.0.0/8 tcp dport { ${loopPortSet} } reject
                  ip6 daddr ::1/128 tcp dport { ${loopPortSet} } reject
                ''}
                ${lib.concatMapStringsSep "\n" dnsRule ef.allowedDnsServers}
                ${lib.concatMapStringsSep "\n" tcpRule ef.allowedTcpEndpoints}
                    ip daddr @private4 reject
                    ip6 daddr @private6 reject
                  }
                }
                EOF
              '';
            in
            {
              systemd.services.hermes-worker-egress = {
                description = "Per-UID nftables egress confinement for Hermes workers";
                after = [ "network-pre.target" ];
                wantedBy = [ "multi-user.target" ];
                restartTriggers = [ nftApply ];
                serviceConfig = {
                  Type = "oneshot";
                  RemainAfterExit = true;
                  ExecStart = nftApply;
                  ExecStop = "${pkgs.nftables}/bin/nft delete table inet hermes_worker_egress";
                };
              };
            }
          ))
        ]
      );
    };
}
