# Custom packages, that can be defined similarly to ones from nixpkgs
# You can build them using 'nix build .#example' or (legacy) 'nix-build -A example'
{
  pkgs ? (import ../nixpkgs.nix) { },
}:
{
  # example = pkgs.callPackage ./example { };
  runmat = pkgs.callPackage ./runmat { };
  update-display = pkgs.callPackage ./update-display { };
  udp-broadcast-relay-redux = pkgs.callPackage ./udp-broadcast-relay-redux { };
  cf = pkgs.callPackage ./cf { };
  sketchybar-helpers = pkgs.callPackage ./sketchybar-helpers { };
  sqlite-snapshot = pkgs.callPackage ./sqlite-snapshot { };
  dotfiles-installer = pkgs.callPackage ./dotfiles-installer { };
  dotfiles-sync = pkgs.callPackage ./dotfiles-sync { };
  webos-devmode-renew = pkgs.callPackage ./webos-devmode-renew { };
  webos-tv = pkgs.callPackage ./webos-tv { };
  macos-lock-screen = pkgs.callPackage ./macos-lock-screen { };
  git-token-broker = pkgs.callPackage ./git-token-broker { };
  restic-gdrive-darwin = pkgs.callPackage ./restic-gdrive-darwin { };
  honcho-ai = pkgs.callPackage ./honcho-ai { };
  hermes-webhook-relay = pkgs.callPackage ./hermes-webhook-relay { };
  hermes-automation-scripts = pkgs.callPackage ./hermes-automation-scripts { };
  vaultwarden-recover = pkgs.callPackage ./vaultwarden-recover { };
}
