# Privilege-separated short-lived Git token broker daemon and mTLS client modules.
_:
let
  mkSharedBrokerOptions =
    lib:
    let
      inherit (lib) mkOption types;
    in
    {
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

      remoteMtls = {
        enable = lib.mkEnableOption "TLS 1.3 mTLS remote requester API and Gitea proxy";
        requestListen = mkOption {
          type = types.str;
          default = "";
          example = "100.64.0.3:9488";
          description = "Explicit non-wildcard host:port for the mTLS requester API.";
        };
        giteaProxyListen = mkOption {
          type = types.str;
          default = "";
          example = "100.64.0.3:9489";
          description = "Explicit non-wildcard host:port for the mTLS Gitea proxy.";
        };
        giteaProxyPublicUrl = mkOption {
          type = types.str;
          default = "";
          example = "https://100.64.0.3:9489";
          description = "HTTPS origin returned as gitea_proxy_url to mTLS clients.";
        };
        caCertSecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding the PEM CA certificate verifying client certificates.";
        };
        tlsCertSecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding the broker server TLS certificate PEM.";
        };
        tlsKeySecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding the broker server TLS private key PEM.";
        };
        principals = mkOption {
          type = types.attrsOf (
            types.submodule {
              options = {
                enabled = mkOption {
                  type = types.bool;
                  default = true;
                  description = "Whether this client certificate Common Name is accepted.";
                };
                allowedRepos = mkOption {
                  type = types.listOf types.str;
                  default = [ ];
                  description = "Optional narrower owner/repo allowlist for this principal.";
                };
                autoApproveRead = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Optional override; false disables read auto-approval for this principal.";
                };
                autoApproveWrite = mkOption {
                  type = types.nullOr types.bool;
                  default = null;
                  description = "Optional override; false disables guarded Gitea branch/PR write auto-approval for this principal.";
                };
                canListAllMetadata = mkOption {
                  type = types.bool;
                  default = false;
                  description = "Allow GET /v1/requests to return sanitized metadata for all principals.";
                };
                allowedCertSha256 = mkOption {
                  type = types.listOf types.str;
                  default = [ ];
                  description = "Optional hex SHA-256 leaf certificate fingerprint allowlist.";
                };
              };
            }
          );
          default = { };
          description = "Authorized client certificate CNs mapped to per-principal policy.";
        };
      };

      webAuth = {
        enable = lib.mkEnableOption "built-in session cookie and optional TOTP authentication on web UI";
        username = mkOption {
          type = types.str;
          default = "operator";
          description = "Operator username for the built-in web login form.";
        };
        passwordHashSecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding a pbkdf2-sha256 password hash from git-broker hash-password.";
        };
        sessionSecretSecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding a >=16-byte random secret for signing session cookies.";
        };
        totpSecretSecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "Optional SOPS key holding a Base32 RFC 6238 TOTP secret.";
        };
        sessionTtlSeconds = mkOption {
          type = types.ints.positive;
          default = 43200;
          description = "Absolute session cookie lifetime in seconds.";
        };
        idleTtlSeconds = mkOption {
          type = types.ints.positive;
          default = 7200;
          description = "Inactivity timeout for web sessions in seconds.";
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
        enable = lib.mkEnableOption "lease-enforcing Gitea proxy backed by broker bot credentials";
        baseUrl = mkOption {
          type = types.str;
          default = "";
          description = "HTTPS base URL of the Gitea instance.";
        };
        proxyListen = mkOption {
          type = types.str;
          default = "";
          description = "Optional loopback TCP address for the local Gitea proxy (empty when remote-only).";
        };
        botUsername = mkOption {
          type = types.str;
          default = "hermes-bot";
          description = "Dedicated Gitea bot username used on the broker -> Gitea hop.";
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
            actions = [ "read" ];
            statuses = [ "read" ];
          };
          description = "Hard Gitea permission ceiling enforced per-repo by giteaproxy.";
        };
        autoApproveRead = mkOption {
          type = types.bool;
          default = false;
          description = "Automatically approve strictly read-only requests on allowlisted Gitea repos.";
        };
        protectedBranches = mkOption {
          type = types.listOf types.str;
          default = [
            "main"
            "master"
          ];
          description = "Branch names protected from auto-approved Gitea pushes (case-insensitive refs/heads/<name>).";
        };
        integrationBranches = mkOption {
          type = types.listOf types.str;
          default = [ ];
          description = "Integration branch names (e.g. dev) blocked from direct pushes and eligible for guarded PR auto-merge on opted-in repos.";
        };
        autoMergeRepos = mkOption {
          type = types.listOf types.str;
          default = [ ];
          description = "Gitea repos (owner/name) where pull_requests:write leases may queue CI-gated squash auto-merges targeting integrationBranches.";
        };
        autoApproveBranchPush = mkOption {
          type = types.bool;
          default = false;
          description = "Automatically approve Gitea contents:write leases guarded to non-protected refs/heads/* branches.";
        };
        autoApprovePullRequests = mkOption {
          type = types.bool;
          default = false;
          description = "Automatically approve Gitea pull_requests:write leases (merge stays forbidden; /update blocked under branch guard).";
        };
        autoApproveDenyBranchDelete = mkOption {
          type = types.bool;
          default = true;
          description = "Deny remote branch deletions (zero target OID) on branch-guarded auto-approved Gitea leases.";
        };
      };
    };

  mkBrokerJson =
    {
      lib,
      pkgs,
      cfg,
      secretPath,
      requestSocket,
      requesterUid,
      adminSocket,
      webSocket,
      webAllowedUids,
      stateSubdir,
    }:
    (pkgs.formats.json { }).generate "git-token-broker.json" (
      {
        admin_socket = adminSocket;
        web_socket = webSocket;
        web_allowed_uids = webAllowedUids;
        public_url = cfg.web.publicUrl;
        state_dir = stateSubdir;
        admin_uids = cfg.adminUids;
        csrf_secret_file = secretPath cfg.web.csrfSecret;
        default_ttl_seconds = cfg.defaultTtlSeconds;
        max_ttl_seconds = cfg.maxTtlSeconds;
      }
      // lib.optionalAttrs (requestSocket != null) {
        request_socket = requestSocket;
        requester_uid = requesterUid;
      }
      // lib.optionalAttrs cfg.remoteMtls.enable {
        remote_mtls = {
          enabled = true;
          request_listen = cfg.remoteMtls.requestListen;
          ca_file = secretPath cfg.remoteMtls.caCertSecret;
          cert_file = secretPath cfg.remoteMtls.tlsCertSecret;
          key_file = secretPath cfg.remoteMtls.tlsKeySecret;
          principals = lib.mapAttrs (
            _: p:
            {
              inherit (p) enabled;
              can_list_all_metadata = p.canListAllMetadata;
            }
            // lib.optionalAttrs (p.allowedRepos != [ ]) { allowed_repos = p.allowedRepos; }
            // lib.optionalAttrs (p.autoApproveRead != null) { auto_approve_read = p.autoApproveRead; }
            // lib.optionalAttrs (p.autoApproveWrite != null) { auto_approve_write = p.autoApproveWrite; }
            // lib.optionalAttrs (p.allowedCertSha256 != [ ]) { allowed_cert_sha256 = p.allowedCertSha256; }
          ) cfg.remoteMtls.principals;
        }
        // lib.optionalAttrs cfg.gitea.enable {
          gitea_proxy_listen = cfg.remoteMtls.giteaProxyListen;
          gitea_proxy_public_url = cfg.remoteMtls.giteaProxyPublicUrl;
        };
      }
      // lib.optionalAttrs cfg.web.auth.enable {
        web_auth = {
          enabled = true;
          inherit (cfg.web.auth) username;
          password_hash_file = secretPath cfg.web.auth.passwordHashSecret;
          session_secret_file = secretPath cfg.web.auth.sessionSecretSecret;
          session_ttl_seconds = cfg.web.auth.sessionTtlSeconds;
          idle_ttl_seconds = cfg.web.auth.idleTtlSeconds;
        }
        // lib.optionalAttrs (cfg.web.auth.totpSecretSecret != null) {
          totp_secret_file = secretPath cfg.web.auth.totpSecretSecret;
        };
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
          protected_branches = cfg.gitea.protectedBranches;
          integration_branches = cfg.gitea.integrationBranches;
          auto_merge_repos = cfg.gitea.autoMergeRepos;
          auto_approve_branch_push = cfg.gitea.autoApproveBranchPush;
          auto_approve_pull_requests = cfg.gitea.autoApprovePullRequests;
          auto_approve_deny_branch_delete = cfg.gitea.autoApproveDenyBranchDelete;
        };
      }
    );

  mkSharedAssertions =
    {
      lib,
      cfg,
      hasLocalRequester,
      requesterUid,
      webAllowedUids,
    }:
    [
      {
        assertion = hasLocalRequester || cfg.remoteMtls.enable;
        message = "my.gitTokenBroker requires a local requester socket or remoteMtls.enable.";
      }
      {
        assertion = cfg.web.csrfSecret != null;
        message = "my.gitTokenBroker.web.csrfSecret is unset; refuse to start review UI without CSRF protection.";
      }
      {
        assertion = (!hasLocalRequester) || !(builtins.elem requesterUid webAllowedUids);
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
      {
        assertion =
          (!cfg.gitea.enable) || (!cfg.gitea.autoApproveBranchPush) || (cfg.gitea.protectedBranches != [ ]);
        message = "my.gitTokenBroker.gitea.autoApproveBranchPush requires a non-empty protectedBranches list.";
      }
      {
        assertion =
          (!cfg.gitea.enable)
          || (cfg.gitea.autoMergeRepos == [ ])
          || (
            cfg.gitea.integrationBranches != [ ]
            && builtins.all (r: builtins.elem r cfg.gitea.allowedRepos) cfg.gitea.autoMergeRepos
          );
        message = "my.gitTokenBroker.gitea.autoMergeRepos requires non-empty integrationBranches and every repo in allowedRepos.";
      }
      {
        assertion =
          (!cfg.gitea.enable)
          || !(builtins.any (
            ib: builtins.any (pb: lib.toLower ib == lib.toLower pb) cfg.gitea.protectedBranches
          ) cfg.gitea.integrationBranches);
        message = "my.gitTokenBroker.gitea.integrationBranches must not overlap protectedBranches.";
      }
      {
        assertion =
          (!cfg.remoteMtls.enable)
          || (
            cfg.remoteMtls.requestListen != ""
            && cfg.remoteMtls.caCertSecret != null
            && cfg.remoteMtls.tlsCertSecret != null
            && cfg.remoteMtls.tlsKeySecret != null
            && (
              (!cfg.gitea.enable)
              || (
                cfg.remoteMtls.giteaProxyListen != "" && lib.hasPrefix "https://" cfg.remoteMtls.giteaProxyPublicUrl
              )
            )
          );
        message = "my.gitTokenBroker.remoteMtls requires requestListen, ca/cert/key secrets, and Gitea proxy settings when gitea is enabled.";
      }
      {
        assertion =
          (!cfg.web.auth.enable)
          || (cfg.web.auth.passwordHashSecret != null && cfg.web.auth.sessionSecretSecret != null);
        message = "my.gitTokenBroker.web.auth requires passwordHashSecret and sessionSecretSecret.";
      }
    ];

  mkBrokerSecrets =
    {
      lib,
      cfg,
      extraSecretAttrs,
    }:
    let
      owned = {
        owner = cfg.user;
        inherit (cfg) group;
        mode = "0400";
      }
      // extraSecretAttrs;
      opt = cond: key: lib.optionalAttrs (cond && key != null) { ${key} = owned; };
    in
    opt true cfg.web.csrfSecret
    // opt cfg.github.enable cfg.github.privateKeySecret
    // opt cfg.gitea.enable cfg.gitea.botPasswordSecret
    // opt cfg.remoteMtls.enable cfg.remoteMtls.caCertSecret
    // opt cfg.remoteMtls.enable cfg.remoteMtls.tlsCertSecret
    // opt cfg.remoteMtls.enable cfg.remoteMtls.tlsKeySecret
    // opt cfg.web.auth.enable cfg.web.auth.passwordHashSecret
    // opt cfg.web.auth.enable cfg.web.auth.sessionSecretSecret
    // opt cfg.web.auth.enable cfg.web.auth.totpSecretSecret;

  # Parse port from "ip:port" or "[ipv6]:port".
  parsePort = lib: addr: lib.toInt (lib.last (lib.splitString ":" addr));
  parseHost =
    lib: addr:
    let
      parts = lib.splitString ":" addr;
      raw = lib.concatStringsSep ":" (lib.take (lib.length parts - 1) parts);
    in
    lib.removePrefix "[" (lib.removeSuffix "]" raw);

  mkClientModule =
    { defaultGroup }:
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.gitBrokerClient;
      inherit (lib) mkOption types;
      secretPath =
        key: if key != null then config.sops.secrets.${key}.path else "/nonexistent-secret-unset";
      owned = {
        owner = cfg.user;
        inherit (cfg) group;
        mode = "0400";
      };
    in
    {
      options.my.gitBrokerClient = {
        enable = lib.mkEnableOption "remote TLS 1.3 mTLS git-broker client configuration";
        installPackage = mkOption {
          type = types.bool;
          default = true;
          description = "Install pkgs.git-token-broker system-wide.";
        };
        user = mkOption {
          type = types.str;
          default = "hermes";
          description = "Local user owning the mTLS client certificate and key.";
        };
        group = mkOption {
          type = types.str;
          default = defaultGroup;
          description = "Local group owning the mTLS client certificate and key.";
        };
        requestUrl = mkOption {
          type = types.strMatching "https://[^/ ]+(:[0-9]+)?";
          default = "https://broker.example.invalid:9488";
          description = "HTTPS origin of the central broker mTLS requester API.";
        };
        caCertSecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding the broker private CA certificate PEM.";
        };
        clientCertSecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding this worker's mTLS client certificate PEM.";
        };
        clientKeySecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding this worker's mTLS client private key PEM.";
        };
        envVars = mkOption {
          type = types.attrsOf types.str;
          readOnly = true;
          default = lib.optionalAttrs cfg.enable {
            GIT_BROKER_REQUEST_URL = cfg.requestUrl;
            GIT_BROKER_TLS_CA = secretPath cfg.caCertSecret;
            GIT_BROKER_TLS_CERT = secretPath cfg.clientCertSecret;
            GIT_BROKER_TLS_KEY = secretPath cfg.clientKeySecret;
          };
          description = "Read-only environment variables pointing git-broker at the remote mTLS daemon.";
        };
      };

      config = lib.mkIf cfg.enable {
        assertions = [
          {
            assertion = cfg.caCertSecret != null && cfg.clientCertSecret != null && cfg.clientKeySecret != null;
            message = "my.gitBrokerClient requires caCertSecret, clientCertSecret, and clientKeySecret.";
          }
        ];

        environment.systemPackages = lib.optional cfg.installPackage pkgs.git-token-broker;

        sops.secrets =
          lib.optionalAttrs (cfg.caCertSecret != null) { ${cfg.caCertSecret} = owned; }
          // lib.optionalAttrs (cfg.clientCertSecret != null) { ${cfg.clientCertSecret} = owned; }
          // lib.optionalAttrs (cfg.clientKeySecret != null) { ${cfg.clientKeySecret} = owned; };
      };
    };
in
{
  flake.modules = {
    nixos.gitTokenBroker =
      {
        config,
        lib,
        pkgs,
        ...
      }:
      let
        cfg = config.my.gitTokenBroker;
        inherit (lib) mkOption types;
        shared = mkSharedBrokerOptions lib;

        stateSubdir = "${cfg.stateDir}/state";
        socketsDir = "${cfg.stateDir}/sockets";
        requestSocket = if cfg.localRequester.enable then "${socketsDir}/req/request.sock" else null;
        adminSocket = "${socketsDir}/adm/admin.sock";
        webSocket = "${socketsDir}/web/web.sock";
        secretPath =
          key: if key != null then config.sops.secrets.${key}.path else "/nonexistent-secret-unset";

        caddyUid = config.ids.uids.caddy;
        effectiveWebUids = if cfg.web.allowedUids != [ ] then cfg.web.allowedUids else [ caddyUid ];

        brokerConfig = mkBrokerJson {
          inherit
            lib
            pkgs
            cfg
            secretPath
            requestSocket
            adminSocket
            webSocket
            stateSubdir
            ;
          requesterUid = cfg.localRequester.uid;
          webAllowedUids = effectiveWebUids;
        };

        bindHost = if cfg.remoteMtls.enable then parseHost lib cfg.remoteMtls.requestListen else "";
        mtlsPorts = lib.optionals cfg.remoteMtls.enable (
          [ (parsePort lib cfg.remoteMtls.requestListen) ]
          ++ lib.optional (cfg.gitea.enable && cfg.remoteMtls.giteaProxyListen != "") (
            parsePort lib cfg.remoteMtls.giteaProxyListen
          )
        );
      in
      {
        options.my.gitTokenBroker = {
          enable = lib.mkEnableOption "the privilege-separated Git token broker daemon";
          user = mkOption {
            type = types.str;
            default = "git-broker";
            description = "Dedicated unprivileged Linux user holding forge credentials.";
          };
          group = mkOption {
            type = types.str;
            default = "git-broker";
            description = "Dedicated Linux group for the token broker daemon.";
          };
          stateDir = mkOption {
            type = types.str;
            default = "/var/lib/git-token-broker";
            description = "Persistent base directory holding private 0700 state/ and sockets/.";
          };
          localRequester = {
            enable = lib.mkEnableOption "local Unix request.sock alongside or instead of mTLS";
            uid = mkOption {
              type = types.int;
              default = 0;
              description = "Kernel-verified peer UID allowed on local request.sock.";
            };
            group = mkOption {
              type = types.str;
              default = "hermes";
              description = "Group allowed to traverse sockets/req.";
            };
          };
          adminGroup = mkOption {
            type = types.str;
            default = "wheel";
            description = "Group allowed to traverse the admin CLI socket directory.";
          };
          adminUids = mkOption {
            type = types.listOf types.int;
            default = [ 1000 ];
            description = "Kernel-verified peer UIDs (in addition to root) allowed on admin.sock.";
          };
          openTailscaleFirewall = mkOption {
            type = types.bool;
            default = true;
            description = "Open configured remoteMtls ports on tailscaleInterface in the host firewall.";
          };
          tailscaleInterface = mkOption {
            type = types.str;
            default = "tailscale0";
            description = "Network interface permitted to reach remoteMtls ports.";
          };
          inherit (shared)
            defaultTtlSeconds
            maxTtlSeconds
            remoteMtls
            github
            gitea
            ;
          web = {
            socketPath = mkOption {
              type = types.str;
              readOnly = true;
              default = webSocket;
              description = "Unix domain socket path for Caddy reverse_proxy to the human review UI.";
            };
            group = mkOption {
              type = types.str;
              default = "caddy";
              description = "Group allowed to traverse sockets/web (reverse proxy group).";
            };
            allowedUids = mkOption {
              type = types.listOf types.int;
              default = [ ];
              description = "Kernel-verified peer UIDs allowed on web.sock (defaults to Caddy UID).";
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
            auth = shared.webAuth;
          };
        };

        config = lib.mkIf cfg.enable {
          assertions =
            mkSharedAssertions {
              inherit lib cfg;
              hasLocalRequester = cfg.localRequester.enable;
              requesterUid = cfg.localRequester.uid;
              webAllowedUids = effectiveWebUids;
            }
            ++ [
              {
                assertion = (!cfg.localRequester.enable) || cfg.localRequester.uid > 0;
                message = "my.gitTokenBroker.localRequester.uid must be a non-root UID when enabled.";
              }
            ];

          users.groups.${cfg.group} = { };
          users.users.${cfg.user} = {
            isSystemUser = true;
            inherit (cfg) group;
            home = cfg.stateDir;
            createHome = false;
            description = "Privilege-Separated Git Token Broker";
          };

          environment.systemPackages = [ pkgs.git-token-broker ];

          sops.secrets = mkBrokerSecrets {
            inherit lib cfg;
            extraSecretAttrs.restartUnits = [ "git-token-broker.service" ];
          };

          systemd.tmpfiles.rules = [
            "d ${cfg.stateDir} 0755 ${cfg.user} root -"
            "d ${stateSubdir} 0700 ${cfg.user} ${cfg.group} -"
            "d ${socketsDir} 0755 ${cfg.user} root -"
            "d ${socketsDir}/web 0750 ${cfg.user} ${cfg.web.group} -"
            "d ${socketsDir}/adm 0750 ${cfg.user} ${cfg.adminGroup} -"
          ]
          ++ lib.optional cfg.localRequester.enable "d ${socketsDir}/req 0750 ${cfg.user} ${cfg.localRequester.group} -";

          systemd.services.git-token-broker = {
            description = "Privilege-Separated Git Token Broker";
            after = [
              "network-online.target"
            ]
            ++ lib.optional cfg.remoteMtls.enable "tailscaled.service";
            wants = [ "network-online.target" ];
            wantedBy = [ "multi-user.target" ];
            restartTriggers = [ brokerConfig ];
            preStart = lib.optionalString cfg.remoteMtls.enable ''
              for _ in $(${pkgs.coreutils}/bin/seq 1 30); do
                if ${pkgs.iproute2}/bin/ip -o addr show | ${pkgs.gnugrep}/bin/grep -Fq ${lib.escapeShellArg bindHost}; then
                  exit 0
                fi
                ${pkgs.coreutils}/bin/sleep 1
              done
              echo "git-token-broker: timed out waiting for bind address ${bindHost}" >&2
              exit 1
            '';
            serviceConfig = {
              User = cfg.user;
              Group = cfg.group;
              WorkingDirectory = stateSubdir;
              ExecStart = "${lib.getExe' pkgs.git-token-broker "git-token-brokerd"} -config ${brokerConfig}";
              Restart = "on-failure";
              RestartSec = 2;
              NoNewPrivileges = true;
              PrivateTmp = true;
              ProtectSystem = "strict";
              ProtectHome = true;
              ReadWritePaths = [ cfg.stateDir ];
              ProtectKernelTunables = true;
              ProtectKernelModules = true;
              ProtectControlGroups = true;
              RestrictNamespaces = true;
              LockPersonality = true;
              RestrictSUIDSGID = true;
              MemoryDenyWriteExecute = true;
              SystemCallArchitectures = "native";
              RestrictAddressFamilies = [
                "AF_UNIX"
                "AF_INET"
                "AF_INET6"
              ]
              ++ lib.optional cfg.remoteMtls.enable "AF_NETLINK";
            };
          };

          networking.firewall.interfaces.${cfg.tailscaleInterface}.allowedTCPPorts = lib.mkIf (
            cfg.remoteMtls.enable && cfg.openTailscaleFirewall
          ) mtlsPorts;
        };
      };

    darwin.gitTokenBroker =
      {
        config,
        lib,
        pkgs,
        ...
      }:
      let
        cfg = config.my.gitTokenBroker;
        inherit (lib) mkOption types;
        shared = mkSharedBrokerOptions lib;

        # Keep sockets under persistent /var/lib (macOS clears /var/run on reboot).
        stateSubdir = "${cfg.stateDir}/state";
        socketsDir = "${cfg.stateDir}/sockets";
        requestSocket = "${socketsDir}/req/request.sock";
        adminSocket = "${socketsDir}/adm/admin.sock";
        webSocket = "${socketsDir}/web/web.sock";
        logDir = "/var/log/git-token-broker";
        secretPath =
          key: if key != null then config.sops.secrets.${key}.path else "/nonexistent-secret-unset";

        brokerConfig = mkBrokerJson {
          inherit
            lib
            pkgs
            cfg
            secretPath
            requestSocket
            adminSocket
            webSocket
            stateSubdir
            ;
          inherit (cfg) requesterUid;
          webAllowedUids = cfg.web.allowedUids;
        };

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
          inherit (shared)
            defaultTtlSeconds
            maxTtlSeconds
            remoteMtls
            github
            ;
          gitea = shared.gitea // {
            proxyListen = mkOption {
              type = types.str;
              default = "127.0.0.1:9486";
              description = "Loopback TCP address for the broker-hosted lease-enforcing Gitea proxy.";
            };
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
            auth = shared.webAuth;
          };
        };

        config = lib.mkIf cfg.enable {
          assertions = mkSharedAssertions {
            inherit lib cfg;
            hasLocalRequester = true;
            inherit (cfg) requesterUid;
            webAllowedUids = cfg.web.allowedUids;
          };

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

          sops.secrets = mkBrokerSecrets {
            inherit lib cfg;
            extraSecretAttrs = { };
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

    nixos.gitBrokerClient = mkClientModule { defaultGroup = "users"; };
    darwin.gitBrokerClient = mkClientModule { defaultGroup = "hermes"; };
  };
}
