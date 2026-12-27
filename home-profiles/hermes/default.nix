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
            packages = [
              pkgs.agent-kit
              pkgs.sccache
            ];
            sessionVariables.AGENT_GUARD = "${pkgs.agent-kit}/bin/agent-guard";
            # Merge agent-kit PreToolUse hooks after Rex without touching Rex or user settings.
            activation.agentKitHooks =
              lib.hm.dag.entryAfter
                [
                  "writeBoundary"
                  "stowHome"
                  "stowPrivateHome"
                  "rexAgentSkill"
                ]
                ''
                  agent_kit_args=(
                    install
                    --only agy,codex,claude-settings
                    --agy-dir "${config.home.homeDirectory}/.gemini/antigravity-cli"
                    --claude-dir "${config.home.homeDirectory}/.claude"
                  )
                  if [ -d "${config.home.homeDirectory}/.gemini/config" ]; then
                    agent_kit_args+=(--agy-dir "${config.home.homeDirectory}/.gemini/config")
                  fi
                  if [[ -v DRY_RUN ]]; then
                    AGENT_GUARD="${pkgs.agent-kit}/bin/agent-guard" \
                      "${pkgs.agent-kit}/bin/agent-kit" "''${agent_kit_args[@]}" --dry-run
                  elif ! AGENT_GUARD="${pkgs.agent-kit}/bin/agent-guard" \
                      "${pkgs.agent-kit}/bin/agent-kit" "''${agent_kit_args[@]}"; then
                    warnEcho "agent-kit: hook wiring failed; existing harness hooks left as they were"
                  fi
                '';
            # Share compiled Rust dependency artifacts across concurrent Kanban/Rex worktrees.
            file.".cargo/config.toml".text = ''
              [build]
              incremental = false
              rustc-wrapper = "${pkgs.sccache}/bin/sccache"
              rustflags = ["--remap-path-prefix=${config.home.homeDirectory}/.cargo/registry/src=/cargo-registry"]

              [env]
              CARGO_INCREMENTAL = { value = "0", force = false }
              SCCACHE_DIR = { value = "${sccacheDir}", force = false }
              SCCACHE_CACHE_SIZE = { value = "15G", force = false }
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
      SCCACHE_CACHE_SIZE = "15G";
    };
  };

  # Local SQLite Atuin history works without a daemon; disabling it prevents gui/<uid>
  # LaunchAgent bootstrap failures on Darwin when switching before Aqua login.
  programs.atuin.daemon.enable = lib.mkForce false;
}
