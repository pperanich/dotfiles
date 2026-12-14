# Shared Home Manager profile for Hermes agent accounts (Darwin coordinator and Linux worker).
{
  homeManager,
  config,
  lib,
  ...
}:
let
  sccacheDir = "${config.home.homeDirectory}/.cache/sccache";
in
{
  imports =
    (with homeManager; [
      base
      nvim
      tools
      rex
      aiCliTools
    ])
    ++ [
      (
        { pkgs, ... }:
        {
          home = {
            packages = [ pkgs.sccache ];
            # Share compiled Rust dependency artifacts across concurrent Kanban/Rex worktrees.
            file.".cargo/config.toml".text = ''
              [build]
              rustc-wrapper = "${pkgs.sccache}/bin/sccache"
              rustflags = ["--remap-path-prefix=${config.home.homeDirectory}/.cargo/registry/src=/cargo-registry"]

              [env]
              CARGO_INCREMENTAL = { value = "0", force = false }
              SCCACHE_DIR = { value = "${sccacheDir}", force = false }
              SCCACHE_CACHE_SIZE = { value = "25G", force = false }
            '';
          };
        }
      )
    ];

  home = {
    username = lib.mkDefault "hermes";
    sessionVariables = {
      CARGO_INCREMENTAL = "0";
      OPENCODE_CONFIG_DIR = "${config.home.homeDirectory}/.config/opencode/profiles/default/";
      SCCACHE_DIR = sccacheDir;
      SCCACHE_CACHE_SIZE = "25G";
    };
  };

  # Local SQLite Atuin history works without a daemon; disabling it prevents gui/<uid>
  # LaunchAgent bootstrap failures on Darwin when switching before Aqua login.
  programs.atuin.daemon.enable = lib.mkForce false;
}
