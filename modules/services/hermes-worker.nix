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
      ...
    }:
    let
      cfg = config.my.hermesWorker;
      inherit (lib) mkOption types;

      giteaTokenPath = config.sops.secrets.${cfg.gitea.tokenSecret}.path;
      teaConfigPath = config.sops.templates."hermes-tea-config.yml".path;

      giteaCredentialHelper = pkgs.writeShellScript "hermes-worker-gitea-credential-helper" ''
        set -euo pipefail
        [ "''${1:-}" = "get" ] || exit 0
        token_file=${lib.escapeShellArg giteaTokenPath}
        [ -r "$token_file" ] || exit 1
        printf 'username=%s\n' ${lib.escapeShellArg cfg.gitea.username}
        printf 'password=%s\n' "$(${pkgs.coreutils}/bin/tr -d '\r\n' < "$token_file")"
      '';

      teaConfigLines = [
        "logins:"
        "  - name: gitea"
        "    url: ${cfg.gitea.baseUrl}"
      ]
      ++ lib.optional (cfg.gitea.sshHost != null) "    ssh_host: ${cfg.gitea.sshHost}"
      ++ [
        "    token: ${config.sops.placeholder.${cfg.gitea.tokenSecret}}"
        "    default: true"
        "    user: ${cfg.gitea.username}"
      ];

      giteaGitLines =
        lib.optionals (cfg.gitea.rewriteFromUrl != null || cfg.gitea.sshHost != null) (
          [ "[url \"${cfg.gitea.baseUrl}/\"]" ]
          ++ lib.optional (cfg.gitea.rewriteFromUrl != null) "  insteadOf = ${cfg.gitea.rewriteFromUrl}/"
          ++ lib.optionals (cfg.gitea.sshHost != null) [
            "  insteadOf = git@${cfg.gitea.sshHost}:"
            "  insteadOf = ssh://git@${cfg.gitea.sshHost}/"
          ]
        )
        ++ [
          "[credential \"${cfg.gitea.baseUrl}\"]"
          "  helper ="
          "  helper = ${giteaCredentialHelper}"
        ];

      githubOwnerCases = lib.concatStringsSep "\n" (
        lib.mapAttrsToList (
          ownerName: ownerCfg:
          "  ${lib.toLower ownerName}) token_file=${
              lib.escapeShellArg config.sops.secrets.${ownerCfg.tokenSecret}.path
            } ;;"
        ) cfg.github.owners
      );

      githubDefaultTokenPath =
        if cfg.github.defaultOwner != null && cfg.github.owners ? ${cfg.github.defaultOwner} then
          config.sops.secrets.${cfg.github.owners.${cfg.github.defaultOwner}.tokenSecret}.path
        else
          "";

      githubEnvVars = lib.mapAttrs' (
        ownerName: ownerCfg:
        lib.nameValuePair (
          "HERMES_GITHUB_TOKEN_FILE_" + lib.toUpper (lib.replaceStrings [ "-" "." ] [ "_" "_" ] ownerName)
        ) config.sops.secrets.${ownerCfg.tokenSecret}.path
      ) cfg.github.owners;

      githubCredentialHelper = pkgs.writeShellScript "hermes-worker-github-credential-helper" ''
        set -euo pipefail
        [ "''${1:-}" = "get" ] || exit 0
        path=""
        while IFS='=' read -r k v; do
          [ -z "$k" ] && break
          [ "$k" = "path" ] && path="$v"
        done
        path="''${path#/}"
        owner=$(printf '%s' "''${path%%/*}" | ${pkgs.coreutils}/bin/tr '[:upper:]' '[:lower:]')
        token_file=""
        case "$owner" in
        ${githubOwnerCases}
        esac
        [ -n "$token_file" ] || exit 0
        [ -r "$token_file" ] || exit 1
        printf 'username=%s\n' ${lib.escapeShellArg cfg.github.username}
        printf 'password=%s\n' "$(${pkgs.coreutils}/bin/tr -d '\r\n' < "$token_file")"
      '';

      githubGhWrapper = lib.hiPrio (
        pkgs.writeShellScriptBin "gh" ''
          set -euo pipefail
          gh_bin=${lib.escapeShellArg "${pkgs.gh}/bin/gh"}
          [ -z "''${GH_TOKEN:-}" ] && [ -z "''${GITHUB_TOKEN:-}" ] || exec "$gh_bin" "$@"
          repo_arg="" prev=""
          for arg in "$@"; do
            if [ "$prev" = "-R" ] || [ "$prev" = "--repo" ]; then repo_arg="$arg"; break; fi
            case "$arg" in
              --repo=*) repo_arg="''${arg#--repo=}"; break ;;
              -R?*) repo_arg="''${arg#-R}"; break ;;
              repos/*/*|/repos/*/*) if [ -z "$repo_arg" ]; then repo_arg="''${arg#/}"; repo_arg="''${repo_arg#repos/}"; fi ;;
              *github.com/*|*github.com:*) [ -z "$repo_arg" ] && repo_arg="$arg" ;;
              -*|.*|/*) ;;
              */*) [ "''${1:-}" = "repo" ] && [ -z "$repo_arg" ] && repo_arg="$arg" ;;
            esac
            prev="$arg"
          done
          [ -z "$repo_arg" ] && repo_arg="''${GH_REPO:-}"
          if [ -z "$repo_arg" ]; then
            origin_url=$(${pkgs.git}/bin/git remote get-url origin 2>/dev/null || true)
            case "$origin_url" in
              *github.com/*|*github.com:*) repo_arg="$origin_url" ;;
              *)
                for r in $(${pkgs.git}/bin/git remote 2>/dev/null || true); do
                  u=$(${pkgs.git}/bin/git remote get-url "$r" 2>/dev/null || true)
                  case "$u" in *github.com/*|*github.com:*) repo_arg="$u"; break ;; esac
                done
                ;;
            esac
          fi
          owner=""
          case "$repo_arg" in
            *github.com/*) owner="''${repo_arg#*github.com/}" ;;
            *github.com:*) owner="''${repo_arg#*github.com:}" ;;
            *://*) owner="" ;;
            */*) owner="$repo_arg" ;;
          esac
          owner=$(printf '%s' "''${owner%%/*}" | ${pkgs.coreutils}/bin/tr '[:upper:]' '[:lower:]')
          token_file=""
          if [ -z "$owner" ]; then
            token_file=${lib.escapeShellArg githubDefaultTokenPath}
          else
            case "$owner" in
            ${githubOwnerCases}
            esac
          fi
          [ -n "$token_file" ] && [ -r "$token_file" ] && GH_TOKEN="$(${pkgs.coreutils}/bin/tr -d '\r\n' < "$token_file")" exec "$gh_bin" "$@"
          exec "$gh_bin" "$@"
        ''
      );

      githubGitLines = [
        "[url \"https://github.com/\"]"
        "  insteadOf = git@github.com:"
        "  insteadOf = ssh://git@github.com/"
        "[credential \"https://github.com\"]"
        "  useHttpPath = true"
        "  helper ="
        "  helper = ${githubCredentialHelper}"
      ];

      workerEnv =
        cfg.extraEnv
        // lib.optionalAttrs cfg.gitea.enable {
          HERMES_GITEA_URL = cfg.gitea.baseUrl;
          HERMES_GITEA_TOKEN_FILE = giteaTokenPath;
        }
        // lib.optionalAttrs cfg.github.enable githubEnvVars;

      workerGitConfig = pkgs.writeText "hermes-worker-gitconfig" (
        ''
          [user]
            name = ${cfg.gitUserName}
            email = ${cfg.gitUserEmail}
          [init]
            defaultBranch = main
        ''
        + lib.optionalString (cfg.gitea.enable || cfg.github.enable) ''
          [credential]
            helper =
        ''
        + lib.optionalString cfg.gitea.enable (lib.concatStringsSep "\n" giteaGitLines + "\n")
        + lib.optionalString cfg.github.enable (lib.concatStringsSep "\n" githubGitLines + "\n")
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

        gitea = {
          enable = lib.mkEnableOption "direct Gitea HTTPS authentication (git, tea, and API token file)";
          baseUrl = mkOption {
            type = types.strMatching "https://[^/ ]+";
            default = "https://${lib.my.homelab.giteaDev.domain}:${toString lib.my.homelab.giteaDev.port}";
            defaultText = lib.literalExpression ''"https://''${lib.my.homelab.giteaDev.domain}:''${toString lib.my.homelab.giteaDev.port}"'';
            description = "Dedicated Gitea HTTPS origin reachable through egress confinement.";
          };
          rewriteFromUrl = mkOption {
            type = types.nullOr (types.strMatching "https://[^/ ]+");
            default = "https://${lib.my.homelab.giteaDev.domain}";
            defaultText = lib.literalExpression ''"https://''${lib.my.homelab.giteaDev.domain}"'';
            description = "Optional standard Gitea HTTPS origin rewritten to baseUrl via git url.insteadOf.";
          };
          sshHost = mkOption {
            type = types.nullOr types.str;
            default = lib.my.homelab.giteaDev.domain;
            defaultText = lib.literalExpression "lib.my.homelab.giteaDev.domain";
            description = "Optional Gitea hostname rewritten from SSH remotes to baseUrl and registered as tea ssh_host.";
          };
          username = mkOption {
            type = types.strMatching "[A-Za-z0-9._-]+";
            default = "hermes-bot";
            description = "Gitea username paired with the scoped personal access token.";
          };
          tokenSecret = mkOption {
            type = types.nullOr types.str;
            default = null;
            description = "SOPS key holding the scoped Gitea personal access token.";
          };
        };

        github = {
          enable = lib.mkEnableOption "direct owner-scoped GitHub HTTPS authentication (git and gh)";
          username = mkOption {
            type = types.strMatching "[A-Za-z0-9._-]+";
            default = "pperanich";
            description = "GitHub username paired with fine-grained personal access tokens.";
          };
          owners = mkOption {
            type = types.attrsOf (
              types.submodule {
                options = {
                  tokenSecret = mkOption {
                    type = types.str;
                    description = "SOPS key holding the fine-grained GitHub PAT for this owner or org.";
                  };
                };
              }
            );
            default = { };
            description = "Per-owner GitHub fine-grained PAT mapping (keyed by GitHub owner/org name).";
          };
          defaultOwner = mkOption {
            type = types.nullOr types.str;
            default = null;
            description = "Optional owner key used by gh when invoked outside a matching GitHub repository.";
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
                assertion = (!cfg.gitea.enable) || (cfg.gitea.tokenSecret != null);
                message = "my.hermesWorker.gitea.tokenSecret is unset; Gitea auth requires a scoped PAT secret.";
              }
              {
                assertion = (!cfg.github.enable) || (cfg.github.owners != { });
                message = "my.hermesWorker.github.owners is empty; GitHub auth requires at least one owner PAT.";
              }
              {
                assertion =
                  (!cfg.github.enable)
                  || (cfg.github.defaultOwner == null)
                  || (cfg.github.owners ? ${cfg.github.defaultOwner});
                message = "my.hermesWorker.github.defaultOwner must match a key in my.hermesWorker.github.owners.";
              }
            ];

            users.users = lib.genAttrs cfg.users (_: {
              isNormalUser = true;
              homeMode = "0700";
              linger = true;
              shell = if cfg.homeManager.enable then pkgs.zsh else pkgs.bash;
              extraGroups =
                lib.optionals cfg.gitea.enable [ "hermes-gitea" ]
                ++ lib.optionals cfg.github.enable [ "hermes-github" ];
              packages =
                lib.optionals (!cfg.homeManager.enable) [
                  inputs.llm-agents.packages.${pkgs.stdenv.hostPlatform.system}.codex
                  pkgs.git
                  pkgs.ripgrep
                ]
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
                users = lib.genAttrs cfg.users (_: {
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
                  home.packages = lib.optional cfg.github.enable githubGhWrapper;
                  home.sessionVariablesExtra = lib.concatStrings (
                    lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}\n") workerEnv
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
                content = lib.concatStringsSep "\n" teaConfigLines + "\n";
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
