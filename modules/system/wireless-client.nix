# Joins one WPA network with wpa_supplicant, using a passphrase held in sops.
_: {
  flake.modules.nixos.wirelessClient =
    {
      config,
      lib,
      ...
    }:
    let
      cfg = config.my.wirelessClient;
    in
    {
      options.my.wirelessClient = {
        ssid = lib.mkOption {
          type = lib.types.str;
          example = "HomeNet";
          description = "SSID of the WPA network to join.";
        };

        passphraseSecret = lib.mkOption {
          type = lib.types.str;
          example = "wifi_passphrase";
          description = "sops key holding the network's WPA passphrase.";
        };
      };

      config = {
        sops = {
          secrets.${cfg.passphraseSecret} = { };

          # wpa_supplicant reads this file as its own user, not as root.
          templates."wireless.conf" = {
            content = "psk_passphrase=${config.sops.placeholder.${cfg.passphraseSecret}}";
            owner = "wpa_supplicant";
            group = "wpa_supplicant";
            restartUnits = [ "wpa_supplicant.service" ];
          };
        };

        networking.wireless = {
          enable = true;
          secretsFile = config.sops.templates."wireless.conf".path;
          networks.${cfg.ssid}.pskRaw = "ext:psk_passphrase";
        };
      };
    };
}
