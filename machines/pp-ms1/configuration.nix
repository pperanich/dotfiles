# Host configuration for pp-ms1 (macOS desktop - Apple Studio M5 Max)
{
  inputs,
  config,
  lib,
  modules,
  pkgs,
  ...
}:
let
  inherit (lib.my.homelab) mkSub rexWorker;
in
{
  imports = [
    inputs.feed-me.darwinModules.proxy
  ]
  ++ (with modules.darwin; [
    # Core system configuration
    base
    sops
    tailscale

    # User setup
    pperanich

    # Development environment
    rust

    # Window management
    sketchybar

    # Container runtime
    colima

    # Local split-horizon TLS + isolated Hermes coordinator + Honcho + token broker + CI runner + backups
    cloudflareCredentials
    caddyDns01
    hermesCoordinator
    honcho
    gitBrokerClient
    giteaRunner
    backup
  ]);

  # Stationary desktop: accept hardened key-only SSH (and Rex over SSH).
  services.openssh.enable = true;

  # Always-on desktop: recover unattended after power loss and never drop gui/502 to sleep.
  power = {
    restartAfterFreeze = true;
    restartAfterPowerFailure = true;
    sleep = {
      computer = "never";
      display = 10;
      harddisk = "never";
    };
  };

  # Shared read-only Android SDK root for both pperanich and hermes (managed by pperanich).
  home-manager.users.pperanich.home.sessionVariables = {
    ANDROID_HOME = "/Library/Android/sdk";
    ANDROID_SDK_ROOT = "/Library/Android/sdk";
  };

  homebrew = {
    # Keep remote deploy-rs activations fast and non-interactive (upgrade manually with brew).
    onActivation = {
      autoUpdate = false;
      upgrade = false;
    };
    brews = [
      "mise"
      "xcodegen"
      "openjdk@17"
      "binaryen"
      "wabt"
      "swiftformat"
      "swiftlint"
    ];
    casks = [
      "android-commandlinetools"
      "android-ndk"
    ];
  };

  my = {
    remoteDeploy.enable = true;

    # M5 Max (36 GB RAM, 1 TB SSD): size Colima above the shared laptop defaults.
    colima = {
      cpus = 6;
      memory = 16;
      disk = 150;
    };

    cloudflare.enable = true;

    hermesCoordinator = {
      enable = true;
      guiUser = true;
      autoLockConsole = true;
      writableConfig = true;
      homeManager.enable = true;
      uid = 502;
      gid = 502;
      stateDir = "/Users/hermes";
      androidSdkDir = "/Library/Android/sdk";
      extraPathDirs = [
        "/opt/homebrew/bin"
        "/opt/homebrew/sbin"
      ];
      extraPackages = with pkgs; [
        mise
        sops
        age
        rustup
        git-token-broker
        hermes-automation
      ];
      extraPythonPackages = pyPkgs: [
        (pkgs.honcho-ai.override { targetPythonPackages = pyPkgs; })
      ];
      extraAgentsMd = lib.optionalString config.my.gitBrokerClient.enable ''
        You hold no ambient push credentials. Always fetch latest `origin/main` before branching.
        On Gitea (`--forge gitea`), `git-broker exec` auto-approves read leases (`contents:read`,
        `actions:read`, `statuses:read`), pushes to non-`main`/`master` branches (`contents:write`,
        branch deletes and tags blocked), and opening/updating/reviewing PRs (`pull_requests:write`,
        PR merges forbidden). For Gitea REST API calls inside `git-broker exec` (including PRs,
        `/actions/runs`, `/actions/jobs/{id}/logs`, and `/actions/artifacts/{id}/zip`), pass mTLS
        client certs `--cacert "$GIT_BROKER_TLS_CA" --cert "$GIT_BROKER_TLS_CERT" --key "$GIT_BROKER_TLS_KEY"`
        and `-H "Authorization: token $GIT_BROKER_TOKEN"` against `"$GIT_BROKER_GITEA_PROXY_URL/api/v1/repos/..."`.
        Pushes to `main`/`master` (`--branch main`), tag pushes (`--branch refs/tags/...`), branch
        deletes, `issues:write`, and all GitHub (`--forge github`) leases still require explicit
        human approval. If a request is rejected, read the feedback and adjust before requesting again.
      '';
      colima = {
        enable = true;
        cpus = 4;
        memory = 8;
        disk = 60;
      };
      model = "gpt-6.3-astra";
      publicUrl = "https://${mkSub "hermes"}";
      username = "operator";
      operatorUsers = [ "pperanich" ];
      passwordHashSecret = "hermes/web-password-hash";
      signingKeySecret = "hermes/web-signing-key";
      workerEndpoint = "http://${rexWorker.users.hermes}@${rexWorker.address}:${toString rexWorker.port}";
      gitUserName = "Preston Peranich";
      gitUserEmail = "pperanich@gmail.com";
      rex = {
        enable = true;
        tailnetPort = 7298;
      };
      webhook.enable = true;
      profileScripts = {
        ops = {
          "gitea-ci-watch.py" = "${pkgs.hermes-automation}/share/hermes-scripts/gitea-ci-watch.py";
          "worker-disk-watch.py" = "${pkgs.hermes-automation}/share/hermes-scripts/worker-disk-watch.py";
          "hermes-hygiene-watch.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/hermes-hygiene-watch.py";
          "gitea-weekly-digest.py" = "${pkgs.hermes-automation}/share/hermes-scripts/gitea-weekly-digest.py";
          "upstream-releases-check.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/upstream-releases-check.py";
          "public-tls-watch.py" = "${pkgs.hermes-automation}/share/hermes-scripts/public-tls-watch.py";
        };
        gardener."wiki-garden-check.py" =
          "${pkgs.hermes-automation}/share/hermes-scripts/wiki-garden-check.py";
        personal."morning-context.py" = "${pkgs.hermes-automation}/share/hermes-scripts/morning-context.py";
        critic."gitea-pr-critic.py" = "${pkgs.hermes-automation}/share/hermes-scripts/gitea-pr-critic.py";
      };
      plugins = {
        # Copy only runtime plugin assets (exclude ui/, tests/, bin/, CI, and dev manifests).
        rex-cockpit = pkgs.runCommand "hermes-plugin-rex-cockpit" { } ''
          mkdir -p "$out"
          for item in plugin.yaml __init__.py LICENSE README.md rex_cockpit dashboard desktop lua skills; do
            cp -r "${inputs.hermes-rex-cockpit}/$item" "$out/$item"
          done
        '';
        fleet-policy = pkgs.hermes-fleet-policy;
        # Preserve managed-env HONCHO_API_KEY on loopback URLs when AUTH_USE_AUTH=true.
        honcho = pkgs.runCommand "hermes-plugin-honcho" { } ''
          cp -r ${inputs.honcho}/hermes-plugin-honcho "$out"
          chmod -R u+w "$out"
          substituteInPlace "$out/client.py" \
            --replace-fail \
              'api_key = "local" if _is_local_base_url(base_url) and not explicit_key else config.api_key' \
              'api_key = config.api_key or ("local" if _is_local_base_url(base_url) else None)'
        '';
      };
      honcho = {
        enable = true;
        jwtSecret = "honcho/hermes-jwt";
      };
      qmd = {
        enable = true;
        port = 8181;
        collections = [
          {
            name = "wiki-overview";
            path = "${config.my.hermesCoordinator.stateDir}/wiki/overview";
            context = "Fleet architecture, host inventory, networking, and system overviews.";
          }
          {
            name = "wiki-projects";
            path = "${config.my.hermesCoordinator.stateDir}/wiki/projects";
            context = "Active project docs (feed-me, brightframe, ferro, passage, dotfiles).";
          }
          {
            name = "wiki-workflows";
            path = "${config.my.hermesCoordinator.stateDir}/wiki/workflows";
            context = "Operational runbooks, release workflows, and debugging playbooks.";
          }
          {
            name = "wiki-learnings";
            path = "${config.my.hermesCoordinator.stateDir}/wiki/learnings";
            context = "Distilled cross-session technical lessons and verified fixes.";
          }
          {
            name = "wiki-preferences";
            path = "${config.my.hermesCoordinator.stateDir}/wiki/preferences";
            context = "Coding style, communication preferences, and tool defaults.";
          }
          {
            name = "wiki-personal";
            path = "${config.my.hermesCoordinator.stateDir}/wiki/personal";
            context = "Personal notes and reference context.";
          }
          {
            name = "wiki-complaints";
            path = "${config.my.hermesCoordinator.stateDir}/wiki/complaints";
            context = "Known pain points, friction logs, and recurring issues to avoid.";
          }
        ];
      };
      extraEnv = config.my.gitBrokerClient.envVars // {
        HERMES_GITEA_WATCH_REPOS = "pperanich/feed-me,pperanich/dotfiles,pperanich/ferro,pperanich/fuji-recipe-lab,pperanich/passage,pperanich/hermes-wiki,pperanich/hermes-rex-cockpit";
        HERMES_WIKI_DIR = "${config.my.hermesCoordinator.stateDir}/wiki";
        REX_COCKPIT_HOSTS = builtins.toJSON [
          {
            id = "pp-ms1";
            label = "Mac Studio (Local)";
            server = null;
            default_cwd = "${config.my.hermesCoordinator.stateDir}/repos";
            worktree_root = "${config.my.hermesCoordinator.stateDir}/repos/.worktrees";
            enabled = true;
          }
          {
            id = "pp-wsl1";
            label = "WSL2 Linux Worker";
            server = config.my.hermesCoordinator.workerEndpoint;
            default_cwd = "/home/hermes/repos";
            worktree_root = "/home/hermes/repos/.worktrees";
            enabled = true;
          }
        ];
      };
      pf = {
        enable = true;
        allowedDnsServers = [
          "10.0.0.1"
          "fd12:3456:789a:bcde::1"
          "100.100.100.100"
        ];
        allowedTcpEndpoints = [
          {
            inherit (rexWorker) address port;
          }
          {
            address = "100.64.0.3";
            port = 9488;
          }
          {
            address = "100.64.0.3";
            port = 9489;
          }
        ];
      };
    };

    # Self-hosted Honcho stack under hermes Colima (spend-capped OpenAI project key).
    honcho = {
      enable = true;
      user = config.my.hermesCoordinator.user;
      group = config.my.hermesCoordinator.group;
      homeDir = config.my.hermesCoordinator.stateDir;
      colimaProfile = config.my.hermesCoordinator.colima.profile;
      port = 8000;
      openaiApiKeySecret = "honcho/openai-api-key";
      postgresPasswordSecret = "honcho/postgres-password";
      jwtSecret = "honcho/jwt-secret";
    };

    # Remote TLS 1.3 mTLS client pointing at the central git-token-broker on pp-nas1.
    gitBrokerClient = {
      enable = true;
      user = config.my.hermesCoordinator.user;
      group = config.my.hermesCoordinator.group;
      requestUrl = "https://100.64.0.3:9488";
      caCertSecret = "git-broker/ca-cert";
      clientCertSecret = "git-broker/client-cert";
      clientKeySecret = "git-broker/client-key";
    };

    giteaRunner = {
      enable = true;
      url = "https://${mkSub "gitea"}";
      tokenSecret = "gitea-runner-token";
      # Keep capacity at 1 because Xcode/Simulator workflows share DerivedData and named simulators.
      capacity = 1;
      androidSdkDir = "/Library/Android/sdk";
      extraPathDirs = [
        "/opt/homebrew/bin"
        "/opt/homebrew/sbin"
      ];
      extraPackages = with pkgs; [
        bun
        jq
        mise
        ripgrep
        rustup
      ];
      envs = {
        CARGO_BUILD_JOBS = "6";
        RUST_MIN_STACK = "16777216";
      };
      sccacheWebdav.enable = true;
    };

    backup.googleDrive = {
      enable = true;
      passwordSecret = "restic-gdrive-password";
      rcloneConfigSecret = "rclone-gdrive-conf";
      healthchecksPingUrlSecret = "healthchecks-gdrive-ping-url";
      paths = [
        "/var/backups/sqlite"
        "/Users/hermes/.hermes"
      ];
      exclude = [
        "state.db"
        "state.db-wal"
        "state.db-shm"
        "logs"
        ".cache"
        "Library/Caches"
        "node_modules"
        "target"
        ".colima"
        ".android/avd"
        "*.xcarchive"
        ".Trash"
      ];
    };

    caddyDns01 = {
      enable = true;
      globalConfig = ''
        auto_https disable_redirects
        servers {
          trusted_proxies static 10.0.0.1/32
          trusted_proxies_strict
        }
      '';
      virtualHosts = {
        "${mkSub "hermes"}" = {
          # Bind strictly to LAN IP so isolated hermes UID cannot reach Caddy over 127.0.0.1:443.
          listenAddresses = [ "10.0.0.50" ];
          extraConfig = ''
            header Strict-Transport-Security "max-age=31536000"
            request_header -X-Forwarded-Prefix
            @webhook_paths path /webhooks/* /p/*/webhooks/*
            @webhook_allowed {
              path /webhooks/* /p/*/webhooks/*
              remote_ip 10.0.0.1 10.0.0.105
            }
            handle @webhook_allowed {
              reverse_proxy 127.0.0.1:${toString config.my.hermesCoordinator.webhook.port} {
                header_up X-Forwarded-For {client_ip}
              }
            }
            handle @webhook_paths {
              respond "Forbidden" 403
            }
            handle {
              reverse_proxy 127.0.0.1:${toString config.my.hermesCoordinator.port} {
                header_up X-Forwarded-For {client_ip}
              }
            }
          '';
        };
      };
    };
  };

  services.feedme.proxy = {
    enable = true;
    argocd = {
      domain = "argocd.feedme.kitchen";
      listenAddresses = [ "10.0.0.50" ];
      webhookAllowedIps = [ "10.0.0.1" ];
    };
  };

  networking.hostName = "pp-ms1";
  nixpkgs.hostPlatform = "aarch64-darwin";
}
