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
  inherit (lib.my.homelab) giteaDev mkSub rexWorker;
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

    # Local split-horizon TLS + isolated Hermes coordinator + Honcho + CI runner + backups
    cloudflareCredentials
    caddyDns01
    hermesCoordinator
    honcho
    giteaRunner
    backup
    hermesHostProbes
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
    taps = [
      {
        name = "openai/tools";
        trusted = true;
      }
    ];
    brews = [
      "mise"
      "xcodegen"
      "openjdk@17"
      "binaryen"
      "wabt"
      "swiftformat"
      "swiftlint"
      "openai/tools/tart"
    ];
    casks = [
      "android-commandlinetools"
      "android-ndk"
    ];
  };

  # Unlocks login.keychain-db via Security.framework ctypes so headless Tart macOS VMs can mint HostKey.
  sops.secrets."pperanich-keychain-password" = {
    owner = "pperanich";
    group = "staff";
    mode = "0400";
  };

  my = {
    remoteDeploy.enable = true;

    # Stationary LAN host: resolve *.pp-ts and split-horizon A records via router Unbound.
    tailscale.acceptDns = false;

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
        # zsh resets PATH and drops extraPathDirs, so agents cannot see Homebrew's pnpm.
        pnpm_10
        hermes-automation
        hermes-kanban-mcp
      ];
      extraPythonPackages = pyPkgs: [
        (pkgs.honcho-ai.override { targetPythonPackages = pyPkgs; })
      ];
      gitea = {
        enable = true;
        tokenSecret = "hermes/gitea-token";
      };
      github = {
        enable = true;
        username = "pperanich";
        defaultOwner = "pperanich";
        owners = {
          pperanich.tokenSecret = "hermes/github-token-pperanich";
          zerovdd.tokenSecret = "hermes/github-token-zerovdd";
        };
      };
      extraAgentsMd = lib.optionalString config.my.hermesCoordinator.gitea.enable ''
        You hold a scoped `hermes-bot` Gitea token (`$HERMES_GITEA_URL`, `$HERMES_GITEA_TOKEN_FILE`)
        wired into `git` and `tea` over the dedicated Gitea HTTPS listener (`:8444`), plus repo-scoped
        fine-grained GitHub PATs wired into `git` and `gh` for `pperanich/dotfiles`, `pperanich/tmux-agents`,
        `zerovdd/zerovdd`, and `zerovdd/scoop-bucket`. Always fetch latest `origin/main` before branching.
        Push feature branches and open/update/review PRs directly with `git`, `tea`, and `gh`. Both Gitea
        and GitHub enforce strict `main` branch protection and `*` tag protection server-side; never merge
        `main` PRs without explicit human approval.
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
        logLevel = "error";
      };
      webhook.enable = true;
      profileScripts = {
        ops = {
          "fleet-recovery-watch.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/fleet-recovery-watch.py";
          "fleet-throughput-digest.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/fleet-throughput-digest.py";
          "gitea-ci-watch.py" = "${pkgs.hermes-automation}/share/hermes-scripts/gitea-ci-watch.py";
          "worker-disk-watch.py" = "${pkgs.hermes-automation}/share/hermes-scripts/worker-disk-watch.py";
          "hermes-hygiene-watch.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/hermes-hygiene-watch.py";
          "gitea-weekly-digest.py" = "${pkgs.hermes-automation}/share/hermes-scripts/gitea-weekly-digest.py";
          "upstream-releases-check.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/upstream-releases-check.py";
          "public-tls-watch.py" = "${pkgs.hermes-automation}/share/hermes-scripts/public-tls-watch.py";
          "approvals-digest.py" = "${pkgs.hermes-automation}/share/hermes-scripts/approvals-digest.py";
          "redteam-audit-watch.py" = "${pkgs.hermes-automation}/share/hermes-scripts/redteam-audit-watch.py";
        };
        gardener."wiki-garden-check.py" =
          "${pkgs.hermes-automation}/share/hermes-scripts/wiki-garden-check.py";
        personal = {
          "dot-context.py" = "${pkgs.hermes-automation}/share/hermes-scripts/dot-context.py";
          "morning-context.py" = "${pkgs.hermes-automation}/share/hermes-scripts/morning-context.py";
        };
        critic."gitea-pr-critic.py" = "${pkgs.hermes-automation}/share/hermes-scripts/gitea-pr-critic.py";
        ferro = {
          "market-research-context.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/market-research-context.py";
          "triage-promote-context.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/triage-promote-context.py";
        };
        feedme = {
          "market-research-context.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/market-research-context.py";
          "triage-promote-context.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/triage-promote-context.py";
        };
        brightframe."market-research-context.py" =
          "${pkgs.hermes-automation}/share/hermes-scripts/market-research-context.py";
        passage."market-research-context.py" =
          "${pkgs.hermes-automation}/share/hermes-scripts/market-research-context.py";
        golfcoach = {
          "market-research-context.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/market-research-context.py";
          "triage-promote-context.py" =
            "${pkgs.hermes-automation}/share/hermes-scripts/triage-promote-context.py";
        };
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
            context = "Active project docs (feed-me, brightframe, ferro, passage, golf-swing-coach, dotfiles).";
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
          {
            name = "wiki-market";
            path = "${config.my.hermesCoordinator.stateDir}/wiki/market";
            context = "Per-project competitive landscape, competitor profiles, UX patterns, and product opportunities for ferro, feedme, brightframe, passage, and golfcoach.";
          }
        ];
      };
      repoSync.checkouts = map (repo: "${config.my.hermesCoordinator.stateDir}/repos/${repo}") [
        "feed-me"
        "ferro"
        "fuji-recipe-lab"
        "passage"
        "golf-swing-coach"
      ];
      extraEnv = {
        HERMES_GITEA_WATCH_REPOS = "pperanich/feed-me,pperanich/dotfiles,pperanich/ferro,pperanich/fuji-recipe-lab,pperanich/pages,pperanich/passage,pperanich/golf-swing-coach,pperanich/hermes-wiki,pperanich/hermes-rex-cockpit";
        HERMES_WIKI_DIR = "${config.my.hermesCoordinator.stateDir}/wiki";
        REX_COCKPIT_HOSTS = builtins.toJSON [
          {
            id = "pp-ms1";
            label = "Mac Studio (Local)";
            server = null;
            default_cwd = "${config.my.hermesCoordinator.stateDir}/repos";
            worktree_root = "${config.my.hermesCoordinator.stateDir}/repos/.worktrees";
            enabled = true;
            # Share 36 GB RAM with Colima VMs, Gitea runner, and Xcode/iOS Simulators.
            max_workers = 3;
            cargo_build_jobs = 2;
            cargo_target_root = "${config.my.hermesCoordinator.stateDir}/.cache/cargo-targets";
          }
          {
            id = "pp-wsl1";
            label = "WSL2 Linux Worker";
            server = config.my.hermesCoordinator.workerEndpoint;
            default_cwd = "/home/hermes/repos";
            worktree_root = "/home/hermes/repos/.worktrees";
            enabled = true;
            max_workers = 6;
            cargo_build_jobs = 3;
            cargo_target_root = "/home/hermes/.cache/cargo-targets";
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
            address = giteaDev.lanAddress;
            inherit (giteaDev) port;
          }
          {
            address = giteaDev.tailscaleIpv4;
            inherit (giteaDev) port;
          }
          {
            address = giteaDev.tailscaleIpv6;
            inherit (giteaDev) port;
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

    giteaRunner = {
      enable = true;
      url = "https://${mkSub "gitea"}";
      tokenSecret = "gitea-runner-token";
      # Workflows isolate DerivedData and ephemeral simulators per job; cap cargo jobs for 36 GB RAM.
      capacity = 2;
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
        CARGO_BUILD_JOBS = "2";
        CARGO_INCREMENTAL = "0";
        CI_MACOS_SESSION_TYPE = "Background";
        RUST_MIN_STACK = "16777216";
      };
      sccacheWebdav.enable = true;
    };

    hermesHostProbes = {
      backupAudit = {
        enable = true;
        units = [
          "system/org.nixos.restic-gdrive"
          "system/org.nixos.honcho-backup"
        ];
        statusFiles = [ "/var/log/restic-gdrive.status:30" ];
        freshGlobs = [
          "/var/backups/honcho:honcho.sql.zst:26"
          "/var/backups/sqlite:hermes.sqlite3:30"
        ];
        diskPaths = [ "/" ];
        targetUrl = "http://127.0.0.1:${toString config.my.hermesCoordinator.webhook.port}/p/ops/webhooks/backup-audit";
        secretSecret = "hermes/webhook-backup-audit-secret";
      };
      bootVerify = {
        enable = true;
        launchdDomains = [ "gui/502" ];
        launchdServices = [
          "gui/502/org.nixos.hermes-colima"
          "system/ai.hermes.gateway"
          "gui/502/org.nixos.hermes-rex"
          "system/org.nixos.hermes-qmd"
          "system/org.nixos.honcho"
          "user/501/com.feedme.colima"
          "user/501/com.feedme.gitea-runner"
          "user/501/com.feedme.tart-ios-gui"
        ];
        httpUrls = [
          "http://127.0.0.1:${toString config.my.honcho.port}/health"
          "http://127.0.0.1:${toString config.my.hermesCoordinator.qmd.port}/health"
          "https://argocd.feedme.kitchen"
        ];
        targetUrl = "http://127.0.0.1:${toString config.my.hermesCoordinator.webhook.port}/p/ops/webhooks/backup-audit";
        secretSecret = "hermes/webhook-backup-audit-secret";
      };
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
        "cargo-target"
        "*-target"
        "apple/generated"
        "DerivedData"
        ".build"
        "*.xcframework"
        "/Users/hermes/.hermes/kanban/boards/*/workspaces"
        "/Users/hermes/.hermes/kanban/workspaces"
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
    nonprodPrimer = {
      enable = true;
      agents = [
        "com.feedme.colima"
        "com.feedme.gitea-runner"
        "com.feedme.tart-ios-gui"
      ];
    };
    argocd = {
      domain = "argocd.feedme.kitchen";
      listenAddresses = [ "10.0.0.50" ];
      webhookAllowedIps = [ "10.0.0.1" ];
    };
  };

  networking.hostName = "pp-ms1";
  nixpkgs.hostPlatform = "aarch64-darwin";
}
