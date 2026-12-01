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
  imports = with modules.darwin; [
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

    # Local split-horizon TLS + isolated Hermes coordinator + token broker + CI runner + backups
    cloudflareCredentials
    caddyDns01
    hermesCoordinator
    gitTokenBroker
    giteaRunner
    backup
  ];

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
      ];
      extraAgentsMd = lib.optionalString config.my.gitTokenBroker.enable ''
        You hold no ambient push credentials. When asked to push a branch or open a PR, request a
        human-approved scoped lease via `git-broker exec --forge <github|gitea> --repo <owner/repo>
        --perm contents:write,pull_requests:write --ttl 15m --reason "<why>" -- <git/gh command>`.
        If a request is rejected, read the feedback and adjust before requesting again.
      '';
      colima = {
        enable = true;
        cpus = 4;
        memory = 4;
        disk = 40;
      };
      model = "gpt-6.2-sol";
      publicUrl = "https://${mkSub "hermes"}";
      username = "operator";
      passwordHashSecret = "hermes/web-password-hash";
      signingKeySecret = "hermes/web-signing-key";
      workerEndpoint = "http://${rexWorker.users.hermes}@${rexWorker.address}:${toString rexWorker.port}";
      gitUserName = "Preston Peranich";
      gitUserEmail = "pperanich@gmail.com";
      rex = {
        enable = true;
        tailnetPort = 7298;
      };
      plugins.rex-cockpit = inputs.hermes-rex-cockpit;
      extraEnv.REX_COCKPIT_HOSTS = builtins.toJSON [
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
        ];
      };
    };

    # Flip enable = true after enrolling git-broker/* keys in sops/machines/pp-ms1.yaml.
    gitTokenBroker = {
      enable = false;
      requesterUid = config.my.hermesCoordinator.uid;
      requesterGroup = config.my.hermesCoordinator.group;
      adminUids = [ 501 ];
      web = {
        publicUrl = "https://${mkSub "git-broker"}";
        csrfSecret = "git-broker/csrf-secret";
      };
      github = {
        enable = true;
        appId = "";
        installationId = 0;
        privateKeySecret = "git-broker/github-private-key";
        allowedRepos = [
          "pperanich/feed-me"
          "pperanich/dotfiles"
        ];
      };
      gitea = {
        enable = true;
        baseUrl = "https://${mkSub "gitea"}";
        proxyListen = "127.0.0.1:9486";
        botUsername = "hermes-bot";
        botPasswordSecret = "git-broker/gitea-bot-password";
        allowedRepos = [
          "pperanich/feed-me"
          "pperanich/dotfiles"
        ];
      };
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

    # Flip enable = true after enrolling restic-gdrive-password and rclone-gdrive-conf
    # in sops/machines/pp-ms1.yaml and running manual `restic init` once.
    backup.googleDrive = {
      enable = false;
      passwordSecret = "restic-gdrive-password";
      rcloneConfigSecret = "rclone-gdrive-conf";
      paths = [
        "/var/backups/sqlite"
        "/Users/hermes/.hermes"
        "/var/lib/git-token-broker/state"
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
      secrets = lib.optionals config.my.gitTokenBroker.enable [ "git-broker/basic-auth" ];
      globalConfig = ''
        auto_https disable_redirects
        servers {
          trusted_proxies static 10.0.0.1/32
          trusted_proxies_strict
        }
      '';
      virtualHosts = {
        "${mkSub "hermes"}" = {
          extraConfig = ''
            request_header -X-Forwarded-Prefix
            reverse_proxy 127.0.0.1:${toString config.my.hermesCoordinator.port} {
              header_up X-Forwarded-For {client_ip}
            }
          '';
        };
      }
      // lib.optionalAttrs config.my.gitTokenBroker.enable {
        "${mkSub "git-broker"}" = {
          extraConfig = ''
            basic_auth {
              operator ${config.my.caddyDns01.placeholders."git-broker/basic-auth"}
            }
            reverse_proxy unix/${config.my.gitTokenBroker.web.socketPath} {
              header_up X-Forwarded-For {client_ip}
            }
          '';
        };
      };
    };
  };

  networking.hostName = "pp-ms1";
  nixpkgs.hostPlatform = "aarch64-darwin";
}
