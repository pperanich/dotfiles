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

      workerGitConfig = pkgs.writeText "hermes-worker-gitconfig" ''
        [user]
          name = ${cfg.gitUserName}
          email = ${cfg.gitUserEmail}
        [init]
          defaultBranch = main
      '';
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
      };

      config = lib.mkIf cfg.enable (
        lib.mkMerge [
          {
            assertions = [
              {
                assertion = (!cfg.homeManager.enable) || (options ? home-manager);
                message = "my.hermesWorker.homeManager.enable requires the NixOS home-manager module (modules.nixos.base).";
              }
            ];

            users.users = lib.genAttrs cfg.users (_: {
              isNormalUser = true;
              homeMode = "0700";
              linger = true;
              shell = if cfg.homeManager.enable then pkgs.zsh else pkgs.bash;
              packages = lib.optionals (!cfg.homeManager.enable) [
                inputs.llm-agents.packages.${pkgs.stdenv.hostPlatform.system}.codex
                pkgs.git
                pkgs.ripgrep
              ];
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
              environment.pathsToLink = [ "/share/rexpick" ];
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
                });
              };
            }
          ))
        ]
      );
    };
}
