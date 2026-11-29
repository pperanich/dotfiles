# Host configuration for pp-ms1 (macOS desktop - Apple Studio M5 Max)
{
  config,
  lib,
  modules,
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

    # Local split-horizon TLS + isolated Hermes coordinator
    cloudflareCredentials
    caddyDns01
    hermesCoordinator
  ];

  # Stationary desktop: accept hardened key-only SSH (and Rex over SSH).
  services.openssh.enable = true;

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
      model = "gpt-6-sol";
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

    caddyDns01 = {
      enable = true;
      globalConfig = ''
        auto_https disable_redirects
        servers {
          trusted_proxies static 127.0.0.1/32 ::1/128 10.0.0.1/32
          trusted_proxies_strict
        }
      '';
      virtualHosts."${mkSub "hermes"}" = {
        extraConfig = ''
          request_header -X-Forwarded-Prefix
          reverse_proxy 127.0.0.1:${toString config.my.hermesCoordinator.port} {
            header_up X-Forwarded-For {client_ip}
          }
        '';
      };
    };
  };

  networking.hostName = "pp-ms1";
  nixpkgs.hostPlatform = "aarch64-darwin";
}
