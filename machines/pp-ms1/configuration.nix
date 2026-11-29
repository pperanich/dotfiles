# Host configuration for pp-ms1 (macOS desktop - Apple Studio M5 Max)
{
  modules,
  ...
}:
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
  ];

  # Stationary desktop: accept hardened key-only SSH (and Rex over SSH).
  services.openssh.enable = true;

  # M5 Max (36 GB RAM, 1 TB SSD): size Colima above the shared laptop defaults.
  my.colima = {
    cpus = 6;
    memory = 16;
    disk = 150;
  };

  networking.hostName = "pp-ms1";
  nixpkgs.hostPlatform = "aarch64-darwin";
}
