{
  perSystem =
    { pkgs, lib, ... }:
    {
      # Custom packages are added to pkgs via the additions overlay (overlays/default.nix).
      # We re-export them here as flake outputs (nix build .#<name>).
      packages = {
        inherit (pkgs)
          agent-kit
          runmat
          update-display
          cf
          dotfiles-installer
          personal-site
          sqlite-snapshot
          webos-devmode-renew
          webos-tv
          hermes-automation
          hermes-fleet-policy
          hermes-kanban-mcp
          hermes-mcp-sync
          hermes-wiki-sync
          vaultwarden-recover
          ;
      }
      // lib.optionalAttrs pkgs.stdenv.hostPlatform.isLinux {
        inherit (pkgs) udp-broadcast-relay-redux;
      }
      // lib.optionalAttrs pkgs.stdenv.hostPlatform.isDarwin {
        inherit (pkgs) sketchybar-helpers macos-lock-screen restic-gdrive-darwin;
      };

      apps = {
        install = {
          type = "app";
          program = lib.getExe pkgs.dotfiles-installer;
          meta.description = "Bootstrap and onboard a NixOS, Darwin, or Home Manager host";
        };
        vaultwarden-recover = {
          type = "app";
          program = lib.getExe pkgs.vaultwarden-recover;
          meta.description = "Restore a Vaultwarden Restic backup into a local ephemeral instance and export the vault";
        };
      };
    };
}
