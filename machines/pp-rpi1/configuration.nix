# Host configuration for pp-rpi1 (Raspberry Pi 3B+ GPIO debugger host)
{
  inputs,
  lib,
  modules,
  pkgs,
  ...
}:
let
  openocdScriptDir = "${pkgs.openocd}/share/openocd/scripts";
  mkOpenOcdService =
    {
      name,
      interfaceConfig,
    }:
    {
      description = "OpenOCD ${name} session for target %I";
      documentation = [ "man:openocd(1)" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      serviceConfig = {
        Type = "simple";
        ExecStart = "${pkgs.openocd}/bin/openocd -f ${interfaceConfig} -f ${openocdScriptDir}/target/%I.cfg";
        Restart = "on-failure";
        RestartSec = "2s";
      };
      unitConfig.ConditionPathExists = "${openocdScriptDir}/target/%I.cfg";
    };
in
{
  imports = [
    ./hardware-configuration.nix
    "${inputs.nixpkgs}/nixos/modules/installer/sd-card/sd-image-aarch64.nix"
    # Raspberry Pi 3 hardware support from nixos-hardware
    inputs.hardware.nixosModules.raspberry-pi-3
  ]
  ++ (with modules.nixos; [
    # Core system configuration
    base
    sops
    tailscale
    wirelessClient

    # User setup (headless — no desktop apps/fonts)
    pperanich

    # Offsite Google Drive Restic backup (docs/src/content/docs/guides/backups-and-recovery.md)
    backup
  ]);

  my.pperanich.desktop = false;

  nixpkgs.hostPlatform = "aarch64-linux";

  hardware = {
    enableRedistributableFirmware = true;
    bluetooth.enable = false;
  };

  users.users.pperanich.extraGroups = lib.mkAfter [
    "gpio"
    "dialout"
  ];

  users.groups.gpio = { };

  environment.systemPackages = with pkgs; [
    libraspberrypi
    gdb
    lldb
    openocd
    probe-rs-tools
    usbutils
  ];

  environment.etc = {
    "openocd/interface/raspberrypi-swd.cfg".source = ./openocd/interface/raspberrypi-swd.cfg;
    "openocd/interface/raspberrypi-jtag.cfg".source = ./openocd/interface/raspberrypi-jtag.cfg;
  };

  systemd.services = {
    "openocd-gpio-swd@" = mkOpenOcdService {
      name = "GPIO SWD";
      interfaceConfig = "/etc/openocd/interface/raspberrypi-swd.cfg";
    };
    "openocd-gpio-jtag@" = mkOpenOcdService {
      name = "GPIO JTAG";
      interfaceConfig = "/etc/openocd/interface/raspberrypi-jtag.cfg";
    };
  };

  # Networking configuration
  networking.hostName = "pp-rpi1";
  my.wirelessClient = {
    ssid = "PS-Net";
    passphraseSecret = "wifi_passphrase";
  };
}
