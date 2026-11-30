# Shared Home Manager profile for Hermes agent accounts (Darwin coordinator and Linux worker).
{
  homeManager,
  config,
  lib,
  ...
}:
{
  imports = with homeManager; [
    base
    nvim
    tools
    rex
    aiCliTools
  ];

  home = {
    username = lib.mkDefault "hermes";
    sessionVariables = {
      OPENCODE_CONFIG_DIR = "${config.home.homeDirectory}/.config/opencode/profiles/default/";
    };
  };

  # Local SQLite Atuin history works without a daemon; disabling it prevents gui/<uid>
  # LaunchAgent bootstrap failures on Darwin when switching before Aqua login.
  programs.atuin.daemon.enable = lib.mkForce false;
}
