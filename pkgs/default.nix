# Custom packages, that can be defined similarly to ones from nixpkgs
# You can build them using 'nix build .#example'
{
  pkgs,
  inputs ? { },
}:
{
  # example = pkgs.callPackage ./example { };
  agent-kit = pkgs.callPackage ./agent-kit { };
  runmat = pkgs.callPackage ./runmat { };
  update-display = pkgs.callPackage ./update-display { };
  udp-broadcast-relay-redux = pkgs.callPackage ./udp-broadcast-relay-redux { };
  cf = pkgs.callPackage ./cf { };
  sketchybar-helpers = pkgs.callPackage ./sketchybar-helpers { };
  sqlite-snapshot = pkgs.callPackage ./sqlite-snapshot { };
  dotfiles-installer = pkgs.callPackage ./dotfiles-installer { };
  dotfiles-sync = pkgs.callPackage ./dotfiles-sync { };
  gitea-runner-cache-prune = pkgs.callPackage ./gitea-runner-cache-prune { };
  webos-devmode-renew = pkgs.callPackage ./webos-devmode-renew { };
  webos-tv = pkgs.callPackage ./webos-tv { };
  macos-lock-screen = pkgs.callPackage ./macos-lock-screen { };
  restic-gdrive-darwin = pkgs.callPackage ./restic-gdrive-darwin { };
  honcho-ai = pkgs.callPackage ./honcho-ai { };
  hermes-automation = pkgs.callPackage ./hermes-automation {
    inherit (inputs) uv2nix pyproject-nix pyproject-build-systems;
  };
  hermes-drain-reload = pkgs.callPackage ./hermes-drain-reload { };
  hermes-fleet-policy = pkgs.callPackage ./hermes-fleet-policy { };
  hermes-kanban-mcp = pkgs.callPackage ./hermes-kanban-mcp { };
  hermes-mcp-sync = pkgs.callPackage ./hermes-mcp-sync { };
  hermes-repo-sync = pkgs.callPackage ./hermes-repo-sync { };
  hermes-wiki-sync = pkgs.callPackage ./hermes-wiki-sync { };
  kea-unbound-sync = pkgs.callPackage ./kea-unbound-sync { };
  vaultwarden-recover = pkgs.callPackage ./vaultwarden-recover { };
}
