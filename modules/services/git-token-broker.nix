# Privilege-separated short-lived Git token broker with human review.
_: {
  flake.modules.darwin.gitTokenBroker =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.gitTokenBroker;
      inherit (lib) mkOption types;

      # Keep sockets under persistent /var/lib (macOS clears /var/run on reboot).
      stateSubdir = "${cfg.stateDir}/state";
      socketsDir = "${cfg.stateDir}/sockets";
      requestSocket = "${socketsDir}/req/request.sock";
      adminSocket = "${socketsDir}/adm/admin.sock";
      webSocket = "${socketsDir}/web/web.sock";
      logDir = "/var/log/git-token-broker";

      secretPath =
        key: if key != null then config.sops.secrets.${key}.path else "/nonexistent-secret-unset";

      brokerConfig = (pkgs.formats.json { }).generate "git-token-broker.json" (
        {
          request_socket = requestSocket;
          admin_socket = adminSocket;
          web_socket = webSocket;
          web_allowed_uids = cfg.web.allowedUids;
          public_url = cfg.web.publicUrl;
          state_dir = stateSubdir;
          requester_uid = cfg.requesterUid;
          admin_uids = cfg.adminUids;
          csrf_secret_file = secretPath cfg.web.csrfSecret;
          default_ttl_seconds = cfg.defaultTtlSeconds;
          max_ttl_seconds = cfg.maxTtlSeconds;
        }
        // lib.optionalAttrs cfg.github.enable {
          github = {
            enabled = true;
            app_id = cfg.github.appId;
            installation_id = cfg.github.installationId;
            repo_installations = cfg.github.repoInstallations;
            private_key_file = secretPath cfg.github.privateKeySecret;
            allowed_repos = cfg.github.allowedRepos;
            allowed_permissions = cfg.github.allowedPermissions;
            auto_approve_read = cfg.github.autoApproveRead;
          };
        }
        // lib.optionalAttrs cfg.gitea.enable {
          gitea = {
            enabled = true;
            base_url = cfg.gitea.baseUrl;
            proxy_listen = cfg.gitea.proxyListen;
            bot_username = cfg.gitea.botUsername;
            bot_password_file = secretPath cfg.gitea.botPasswordSecret;
            allowed_repos = cfg.gitea.allowedRepos;
            allowed_permissions = cfg.gitea.allowedPermissions;
            auto_approve_read = cfg.gitea.autoApproveRead;
          };
        }
      );

      brokerLaunch = pkgs.writeShellScript "git-token-broker-launch" ''
        set -euo pipefail
        # config=${brokerConfig}
        exec ${lib.getExe' pkgs.git-token-broker "git-token-brokerd"} -config ${brokerConfig}
      '';
    in
    {
      options.my.gitTokenBroker = {
        enable = lib.mkEnableOption "the privilege-separated Git token broker daemon";

        user = mkOption {
          type = types.str;
          default = "_git-broker";
          description = "Dedicated unprivileged macOS user holding forge credentials.";
        };
        group = mkOption {
          type = types.str;
          default = "_git-broker";
          description = "Dedicated macOS group for the token broker daemon.";
        };
        uid = mkOption {
          type = types.int;
          default = 451;
          description = "UID for the dedicated token broker service user.";
        };
        gid = mkOption {
          type = types.int;
          default = 451;
          description = "GID for the dedicated token broker service group.";
        };
        stateDir = mkOption {
          type = types.str;
          default = "/var/lib/git-token-broker";
          description = "Persistent base directory holding private 0700 state/ and per-role sockets/.";
        };

        requesterGroup = mkOption {
          type = types.str;
          default = "hermes";
          description = "Group allowed to traverse the requester socket directory.";
        };
        requesterUid = mkOption {
          type = types.int;
          default = 502;
          description = "Kernel-verified peer UID allowed to create and redeem token requests.";
        };
        adminGroup = mkOption {
          type = types.str;
          default = "admin";
          description = "Group allowed to traverse the admin CLI socket directory.";
        };
        adminUids = mkOption {
          type = types.listOf types.int;
          default = [ 501 ];
          description = "Kernel-verified peer UIDs (in addition to root) allowed on admin.sock.";
        };

        defaultTtlSeconds = mkOption {
          type = types.ints.positive;
          default = 900;
          description = "Default lease TTL in seconds when a request omits ttl_seconds.";
        };
        maxTtlSeconds = mkOption {
          type = types.ints.positive;
          default = 3600;
          description = "Hard upper bound on approved lease TTL in seconds.";
        };

        web = {
          socketPath = mkOption {
            type = types.str;
            readOnly = true;
            default = webSocket;
            description = "Unix domain socket path for Caddy reverse_proxy to the human review UI.";
          };
          allowedUids = mkOption {
            type = types.listOf types.int;
            default = [ 0 ];
            description = "Kernel-verified peer UIDs allowed to connect to web.sock (Caddy UID only).";
          };
          publicUrl = mkOption {
            type = types.strMatching "https://[^/ ]+";
            default = "https://git-broker.example.invalid";
            description = "Public HTTPS origin of the review UI printed in approval links.";
          };
          csrfSecret = mkOption {
            type = types.nullOr types.str;
            default = null;
            description = "SOPS key holding a >=16-byte secret for HMAC CSRF form tokens.";
          };
        };

        github = {
          enable = lib.mkEnableOption "GitHub App installation token minting";
          appId = mkOption {
            type = types.str;
            default = "";
            description = "GitHub App ID.";
          };
          installationId = mkOption {
            type = types.int;
            default = 0;
            description = "Default GitHub App installation ID.";
          };
          repoInstallations = mkOption {
            type = types.attrsOf types.int;
            default = { };
            description = "Optional per-repo GitHub App installation ID overrides (owner/repo -> id).";
          };
          privateKeySecret = mkOption {
            type = types.nullOr types.str;
            default = null;
            description = "SOPS key holding the GitHub App RSA private key PEM.";
          };
          allowedRepos = mkOption {
            type = types.listOf types.str;
            default = [ ];
            description = "Explicit owner/repo allowlist for GitHub token minting.";
          };
          allowedPermissions = mkOption {
            type = types.attrsOf (
              types.listOf (
                types.enum [
                  "read"
                  "write"
                ]
              )
            );
            default = {
              contents = [
                "read"
                "write"
              ];
              pull_requests = [
                "read"
                "write"
              ];
              issues = [
                "read"
                "write"
              ];
            };
            description = "Hard GitHub permission ceiling per resource.";
          };
          autoApproveRead = mkOption {
            type = types.bool;
            default = false;
            description = "Automatically approve strictly read-only requests on allowlisted GitHub repos.";
          };
        };

        gitea = {
          enable = lib.mkEnableOption "lease-enforcing Gitea proxy backed by _git-broker credentials";
          baseUrl = mkOption {
            type = types.str;
            default = "";
            description = "HTTPS base URL of the Gitea instance.";
          };
          proxyListen = mkOption {
            type = types.str;
            default = "127.0.0.1:9486";
            description = "Loopback TCP address for the broker-hosted lease-enforcing Gitea proxy.";
          };
          botUsername = mkOption {
            type = types.str;
            default = "hermes-bot";
            description = "Dedicated Gitea bot username used exclusively on the _git-broker -> Gitea hop.";
          };
          botPasswordSecret = mkOption {
            type = types.nullOr types.str;
            default = null;
            description = "SOPS key holding the Gitea bot account password.";
          };
          allowedRepos = mkOption {
            type = types.listOf types.str;
            default = [ ];
            description = "Explicit owner/repo allowlist for Gitea requests.";
          };
          allowedPermissions = mkOption {
            type = types.attrsOf (
              types.listOf (
                types.enum [
                  "read"
                  "write"
                ]
              )
            );
            default = {
              contents = [
                "read"
                "write"
              ];
              pull_requests = [
                "read"
                "write"
              ];
              issues = [
                "read"
                "write"
              ];
            };
            description = "Hard Gitea permission ceiling enforced per-repo by giteaproxy.";
          };
          autoApproveRead = mkOption {
            type = types.bool;
            default = false;
            description = "Automatically approve strictly read-only requests on allowlisted Gitea repos.";
          };
        };
      };

      config = lib.mkIf cfg.enable {
        assertions = [
          {
            assertion = cfg.web.csrfSecret != null;
            message = "my.gitTokenBroker.web.csrfSecret is unset; refuse to start review UI without CSRF protection.";
          }
          {
            assertion = !(builtins.elem cfg.requesterUid cfg.web.allowedUids);
            message = "my.gitTokenBroker.web.allowedUids must not include requesterUid (would allow self-approval).";
          }
          {
            assertion = cfg.github.enable || cfg.gitea.enable;
            message = "my.gitTokenBroker.enable requires at least one of github.enable or gitea.enable.";
          }
          {
            assertion =
              (!cfg.github.enable)
              || (
                cfg.github.privateKeySecret != null
                && cfg.github.appId != ""
                && (cfg.github.installationId > 0 || cfg.github.repoInstallations != { })
                && cfg.github.allowedRepos != [ ]
              );
            message = "my.gitTokenBroker.github requires privateKeySecret, appId, installationId/repoInstallations, and allowedRepos.";
          }
          {
            assertion =
              (!cfg.gitea.enable)
              || (
                cfg.gitea.botPasswordSecret != null
                && lib.hasPrefix "https://" cfg.gitea.baseUrl
                && cfg.gitea.allowedRepos != [ ]
              );
            message = "my.gitTokenBroker.gitea requires botPasswordSecret, an https:// baseUrl, and allowedRepos.";
          }
        ];

        users = {
          knownGroups = [ cfg.group ];
          knownUsers = [ cfg.user ];
          groups.${cfg.group}.gid = cfg.gid;
          users.${cfg.user} = {
            inherit (cfg) uid gid;
            home = cfg.stateDir;
            createHome = false;
            isHidden = true;
            shell = "/usr/bin/false";
            description = "Privilege-Separated Git Token Broker";
          };
        };

        environment.systemPackages = [ pkgs.git-token-broker ];

        # Gate on != null so missing secret options report the assertions above instead of coercing null.
        sops.secrets =
          lib.optionalAttrs (cfg.web.csrfSecret != null) {
            ${cfg.web.csrfSecret} = {
              owner = cfg.user;
              inherit (cfg) group;
              mode = "0400";
            };
          }
          // lib.optionalAttrs (cfg.github.enable && cfg.github.privateKeySecret != null) {
            ${cfg.github.privateKeySecret} = {
              owner = cfg.user;
              inherit (cfg) group;
              mode = "0400";
            };
          }
          // lib.optionalAttrs (cfg.gitea.enable && cfg.gitea.botPasswordSecret != null) {
            ${cfg.gitea.botPasswordSecret} = {
              owner = cfg.user;
              inherit (cfg) group;
              mode = "0400";
            };
          };

        system.activationScripts.users.text = lib.mkAfter ''
          /usr/bin/install -d -m 0755 /var/lib /var/log
          /usr/bin/install -d -m 0755 -o ${lib.escapeShellArg cfg.user} -g wheel \
            ${lib.escapeShellArg cfg.stateDir} \
            ${lib.escapeShellArg socketsDir}
          /usr/bin/install -d -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
            ${lib.escapeShellArg stateSubdir}
          /usr/bin/install -d -m 0750 -o ${lib.escapeShellArg cfg.user} -g wheel \
            ${lib.escapeShellArg logDir} \
            ${lib.escapeShellArg "${socketsDir}/web"}
          /usr/bin/install -d -m 0750 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.requesterGroup} \
            ${lib.escapeShellArg "${socketsDir}/req"}
          /usr/bin/install -d -m 0750 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.adminGroup} \
            ${lib.escapeShellArg "${socketsDir}/adm"}
        '';

        launchd.daemons.git-token-broker = {
          command = "${brokerLaunch}";
          serviceConfig = {
            Label = "org.nixos.git-token-broker";
            UserName = cfg.user;
            GroupName = cfg.group;
            WorkingDirectory = stateSubdir;
            RunAtLoad = true;
            KeepAlive = true;
            ThrottleInterval = 5;
            ProcessType = "Background";
            StandardOutPath = "${logDir}/broker.stdout.log";
            StandardErrorPath = "${logDir}/broker.stderr.log";
          };
        };

        # Run after sops-install-secrets (mkAfter=1500) so rotated keys take effect on switch.
        system.activationScripts.postActivation.text = lib.mkOrder 2000 ''
          if /bin/launchctl print system/org.nixos.git-token-broker >/dev/null 2>&1; then
            /bin/launchctl kickstart -k system/org.nixos.git-token-broker >/dev/null 2>&1 || true
          fi
        '';
      };
    };
}
