{
  inputs,
  lib,
  modules,
  pkgs,
  ...
}:
let
  inherit (lib.my.homelab) giteaDev rexWorker;
  workers = lib.attrValues rexWorker.users;
in
{
  imports = [
    ./hardware-configuration.nix
    inputs.nixos-wsl.nixosModules.default
    inputs.feed-me.nixosModules.runner
  ]
  ++ (with modules.nixos; [
    # Core system configuration
    base
    sops
    tailscale

    # User setup (headless — no desktop apps/fonts)
    pperanich

    # Development environment (minimal for WSL)
    rust

    # Isolated Linux coding worker for the Hermes coordinator
    hermesWorker

    # Offsite Google Drive Restic backup (docs/src/content/docs/guides/backups-and-recovery.md)
    backup

    # Gitea Actions runner (native dockerd inside WSL)
    giteaRunner
  ]);

  # WSL manages its own network; overrides the networkd defaults in modules/flake-parts/hosts.nix.
  networking.useNetworkd = false;
  systemd.network.wait-online.enable = true;

  my.pperanich = {
    desktop = false;
    passwordHashSecret = "passwords/pperanich";
  };
  users.mutableUsers = false;
  # NixOS-WSL turns the sudo password off by default; pperanich has one here.
  security.sudo.wheelNeedsPassword = true;

  # Rex sessions over the tailnet, for admin workstations and the phone
  my.rex.loginServer = {
    enable = true;
    inherit (rexWorker) port;
    principals = [
      "tailscale:tag:admin"
      "tailscale:tag:mobile"
    ];
  };

  my.hermesWorker = {
    enable = true;
    users = workers;
    wslConfinement = true;
    gitUserName = "Preston Peranich";
    gitUserEmail = "pperanich@gmail.com";
    extraPackages = with pkgs; [
      rustup
      mise
      uv
      pnpm_10
      pkg-config
      gcc
    ];
    extraEnv = {
      CARGO_BUILD_JOBS = "3";
    };
    gitea = {
      enable = true;
      tokenSecret = "hermes/gitea-token";
    };
    wikiSync = {
      enable = true;
      repoUrl = "https://${giteaDev.domain}:${toString giteaDev.port}/pperanich/hermes-wiki.git";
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
    egressFirewall = {
      enable = true;
      allowedDnsServers = [
        "10.255.255.254"
        "10.0.0.1"
        "fd12:3456:789a:bcde::1"
        "100.100.100.100"
      ];
      allowedTcpEndpoints = [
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
      blockedLoopbackPorts = [ 47990 ];
    };
  };

  # No node exporter here, so Healthchecks.io is what notices a failed or missing run.
  my.backup.googleDrive = {
    enable = true;
    passwordSecret = "restic-gdrive-password";
    rcloneConfigSecret = "rclone-gdrive-conf";
    healthchecksPingUrlSecret = "healthchecks-gdrive-ping-url";
    metricsDir = null;
    paths = [ "/home/pperanich" ];
    # Caches, toolchains and build output: about 60 of the home's 90 GB, all rebuildable.
    exclude =
      map (dir: "/home/pperanich/${dir}") [
        ".cache"
        "micromamba"
        ".npm"
        ".npm-global"
        ".rustup"
        ".cargo"
        "go"
        ".vscode-server"
        ".windsurf-server"
      ]
      # Most Rust target/ dirs carry CACHEDIR.TAG (skipped by --exclude-caches); cargo-leptos
      # builds do not, and a bare "target" would hit kernel and Zephyr source folders.
      ++ [
        "target/debug"
        "target/release"
        "target/front"
        "node_modules"
        ".venv"
        ".direnv"
      ];
  };

  my.giteaRunner = {
    enable = true;
    url = "https://gitea.prestonperanich.com";
    tokenSecret = "gitea-runner-token";
    # 12C/24T with 31 GiB RAM: allow 8 concurrent jobs (3 Cargo jobs each) to drain stacked CI queues fast.
    capacity = 8;
    envs = {
      CARGO_BUILD_JOBS = "3";
      CARGO_INCREMENTAL = "0";
      RUST_MIN_STACK = "16777216";
    };
    # Expose host /dev/kvm (AMD-V via WSL2) and 2 GiB /dev/shm for Playwright/Chromium CI jobs.
    containerPrivileged = true;
    containerOptions = "--device /dev/kvm --shm-size=2g";
    sccacheWebdav.enable = true;
  };

  services.feedme.runner.enable = true;

  nixpkgs.hostPlatform = "x86_64-linux";

  hardware.graphics = {
    enable = true;
    enable32Bit = true;

    extraPackages = with pkgs; [
      libva-vdpau-driver
      libvdpau-va-gl
    ];
  };

  environment.systemPackages = with pkgs; [
    stdenv
    f2fs-tools
  ];

  wsl = {
    enable = true;
    defaultUser = "pperanich";
    # Native dockerd (enabled by giteaRunner) replaces the Docker Desktop integration.
    docker-desktop.enable = false;
    interop.register = true;
    startMenuLaunchers = true;
    usbip.enable = true;
    wslConf.network.generateHosts = false;
    wslConf.network.generateResolvConf = true;
    # Without a umask, drvfs shows every Windows file to every Linux user.
    wslConf.automount.options = "metadata,uid=1000,gid=100,umask=077";
  };

  networking = {
    hostName = "pp-wsl1";
    # WSL generates /etc/resolv.conf (wslConf.network.generateResolvConf);
    # 26.05 asserts resolvconf must be off when something else owns the file.
    resolvconf.enable = false;
    interfaces = {
      # eth0 = {
      #   useDHCP = true;
      #   wakeOnLan.enable = true;
      # };
      # eth1 = {
      #   useDHCP = true;
      #   wakeOnLan.enable = true;
      # };
      # eth2 = {
      #   useDHCP = true;
      #   wakeOnLan.enable = true;
      # };
      # eth3 = {
      #   useDHCP = true;
      #   wakeOnLan.enable = true;
      # };
    };
  };

  programs = {
    dconf.enable = true;
  };

  xdg.portal = {
    enable = true;
    wlr.enable = true;
    config.shared.default = "*";
  };

  # services.resolved.enable = false;
}
