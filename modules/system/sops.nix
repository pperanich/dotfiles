# SOPS secrets management configuration
{ inputs, ... }:
let
  sopsFolder = ../../sops;
  # Base sops config shared between NixOS and Darwin
  # Note: age.plugins is added per-platform below since it needs pkgs
  #
  # Priority 900: a machine defined in another flake repoints these with a
  # plain assignment. See docs/src/content/docs/guides/private-machines.md.
  sopsCommon =
    lib: hostName:
    let
      overridable = lib.mkOverride 900;
    in
    {
      defaultSopsFile = overridable (sopsFolder + "/machines/${hostName}.yaml");
      # Runs sops-install-secrets -check-mode=sopsfile in the manifest's build
      # phase: every declared secret must name a key that exists in the file.
      # Key names are plaintext in a sops file, so nothing is decrypted. Missing
      # keys fail the build instead of failing partway through activation.
      validateSopsFiles = overridable true;
      age = {
        keyFile = overridable null;
        sshKeyPaths = [ "/etc/ssh/ssh_host_ed25519_key" ];
      };
      # secrets will be output to /run/secrets
      # e.g. /run/secrets/msmtp-password
      # secrets required for user creation are handled in respective ./users/<username>.nix files
      # because they will be output to /run/secrets-for-users and only when the user is assigned to a host.
    };
in
{
  flake.modules = {
    nixos.sops =
      {
        pkgs,
        config,
        lib,
        ...
      }:
      {
        # Imported here so the module works from any flake that uses it.
        imports = [ inputs.sops-nix.nixosModules.sops ];
        sops = lib.mkMerge [
          (sopsCommon lib config.networking.hostName)
          {
            package = pkgs.sops-install-secrets;
            # YubiKey support for system-level secrets
            age.plugins = [ pkgs.age-plugin-yubikey ];
          }
          # WiFi passphrase secret for hostapd AP mode or wpa_supplicant client mode
          (lib.mkIf
            ((config.my.router.hostapd.enable or false) || (config.networking.wireless.enable or false))
            {
              secrets.wifi_passphrase = {
                mode = "0400";
              };
            }
          )
          # Additional WiFi passphrases for network segmentation (IoT, Guest SSIDs)
          (lib.mkIf (config.my.router.networks.enable or false) {
            secrets.wifi_passphrase_iot = {
              mode = "0400";
            };
            secrets.wifi_passphrase_guest = {
              mode = "0400";
            };
          })
        ];
        environment.systemPackages = [ pkgs.sops ];
      };
    darwin.sops =
      {
        pkgs,
        config,
        lib,
        ...
      }:
      {
        imports = [ inputs.sops-nix.darwinModules.sops ];
        sops = lib.mkMerge [
          (sopsCommon lib config.networking.hostName)
          {
            package = pkgs.sops-install-secrets;
            # YubiKey support for system-level secrets
            age.plugins = [ pkgs.age-plugin-yubikey ];

            # Fix PATH for sops-install-secrets on Darwin
            # hdiutil is needed to create RAM disk for secrets but isn't in default PATH
            environment.PATH = lib.mkForce "/usr/bin:/bin:/usr/sbin:/sbin";
          }
        ];
        environment.systemPackages = [ pkgs.sops ];
      };
    homeManager.sops =
      {
        pkgs,
        config,
        lib,
        ...
      }:
      {
        imports = [ inputs.sops-nix.homeManagerModules.sops ];
        home.packages = [ pkgs.sops ];

        # Keep age-plugin-yubikey on PATH (sops-nix#899) and run in user/$uid so
        # secrets decrypt at boot and on headless switches when gui/$uid is inactive.
        launchd.agents.sops-nix = pkgs.lib.mkIf pkgs.stdenv.hostPlatform.isDarwin {
          enable = true;
          domain = "user";
          config = {
            EnvironmentVariables = {
              PATH = pkgs.lib.mkForce "${
                pkgs.lib.makeBinPath [ pkgs.age-plugin-yubikey ]
              }:/usr/bin:/bin:/usr/sbin:/sbin";
            };
          };
        };

        home.activation.sops-nix = pkgs.lib.mkIf pkgs.stdenv.hostPlatform.isDarwin (
          pkgs.lib.mkForce (
            lib.hm.dag.entryAfter [ "setupLaunchAgents" ] ''
              if [[ ! -v DRY_RUN ]]; then
                uid="$(/usr/bin/id -u ${pkgs.lib.escapeShellArg config.home.username})"
                /bin/launchctl bootout "gui/$uid/org.nix-community.home.sops-nix" >/dev/null 2>&1 || true
                if /bin/launchctl print "user/$uid/org.nix-community.home.sops-nix" >/dev/null 2>&1; then
                  /bin/launchctl kickstart -k "user/$uid/org.nix-community.home.sops-nix"
                else
                  /bin/launchctl bootstrap "user/$uid" ${pkgs.lib.escapeShellArg "${config.home.homeDirectory}/Library/LaunchAgents/org.nix-community.home.sops-nix.plist"}
                fi
              fi
            ''
          )
        );

        sops = {
          package = pkgs.sops-install-secrets;
          age = {
            # The workstation's admin (or per-workstation) age key; a missing file fails the install.
            keyFile = "${config.home.homeDirectory}/.config/sops/age/keys.txt";
            sshKeyPaths = [
              "${config.home.homeDirectory}/.ssh/id_ed25519"
            ];
            # YubiKey support - if plugged in, can be used for decryption
            # Secrets have both YubiKey AND machine/SSH keys as recipients,
            # so system boots fine without YubiKey (SSH key decrypts)
            plugins = [ pkgs.age-plugin-yubikey ];
          };
          # mkDefault so a profile in another flake can point these at its own
          # secrets file with a plain assignment. Nothing else defines them, so
          # unlike the system side this needs no priority juggling.
          defaultSopsFile = lib.mkDefault (sopsFolder + "/users/pperanich-desktop.yaml");
          validateSopsFiles = lib.mkDefault true;
          # SSH private key is deployed via system-level sops in user modules
          # (modules/users/*.nix) BEFORE home-manager runs, breaking the
          # chicken-and-egg problem where home-manager sops needs the SSH key
          # to decrypt, but the SSH key is itself a secret.
          #
          # No secrets are declared here on purpose: every declared key must
          # exist in the sops file, so this module stays importable by a
          # profile that keeps a different set. The provider tokens live in
          # modules/shell/api-keys.nix (homeManager.apiKeys).
        };
      };
  };
}
