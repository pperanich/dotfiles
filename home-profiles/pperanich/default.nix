# Home configuration for pperanich
{
  homeManager,
  config,
  lib,
  desktop ? true,
  ...
}:
{
  imports =
    with homeManager;
    [
      # Core
      base
      sops

      # Editors
      nvim

      # Languages
      # rust

      tools

      # Rex CLI on every host, so remote panes can use it; no server is started
      rex
    ]
    ++ lib.optionals desktop [
      # AI CLI agents & provider tokens (workstations only, never servers)
      apiKeys
      aiTools

      # Desktop
      fonts
      applications

      # Zero-port interactive stdio MCP setup (local qmd wiki + SSH read-only Kanban)
      (
        { lib, pkgs, ... }:
        let
          qmdBin = "${config.home.profileDirectory}/bin/qmd";
          sshBin = if pkgs.stdenv.hostPlatform.isDarwin then "/usr/bin/ssh" else "${pkgs.openssh}/bin/ssh";
          wikiDir = "${config.home.homeDirectory}/Documents/repos/personal/hermes-wiki";
          hermesMcpConfig = pkgs.writeText "hermes-mcp-config.json" (
            builtins.toJSON {
              targets = [
                "agy"
                "claude"
                "codex"
                "pi"
              ];
              servers = {
                hermes-wiki = {
                  command = qmdBin;
                  args = [
                    "--index"
                    "hermes-wiki"
                    "mcp"
                  ];
                  pi_exposure = "deferred";
                  description = "Local read-only QMD search over hermes-wiki collections.";
                };
                hermes-kanban = {
                  command = sshBin;
                  args = [
                    "-o"
                    "BatchMode=yes"
                    "-o"
                    "ConnectTimeout=5"
                    "pp-ms1.pp-ts"
                    "hermes-ctl"
                    "hermes-kanban-mcp"
                  ];
                  pi_exposure = "deferred";
                  description = "Read-only Hermes Kanban boards and cards over SSH.";
                };
              };
              qmd = {
                qmd_bin = qmdBin;
                index = "hermes-wiki";
                wiki_dir = wikiDir;
                collections = [
                  {
                    name = "wiki-overview";
                    subdir = "overview";
                    context = "Fleet architecture, host inventory, networking, and system overviews.";
                  }
                  {
                    name = "wiki-projects";
                    subdir = "projects";
                    context = "Active project docs (feed-me, brightframe, ferro, passage, dotfiles).";
                  }
                  {
                    name = "wiki-workflows";
                    subdir = "workflows";
                    context = "Operational runbooks, release workflows, and debugging playbooks.";
                  }
                  {
                    name = "wiki-learnings";
                    subdir = "learnings";
                    context = "Distilled cross-session technical lessons and verified fixes.";
                  }
                  {
                    name = "wiki-preferences";
                    subdir = "preferences";
                    context = "Coding style, communication preferences, and tool defaults.";
                  }
                  {
                    name = "wiki-personal";
                    subdir = "personal";
                    context = "Personal notes and reference context.";
                  }
                  {
                    name = "wiki-complaints";
                    subdir = "complaints";
                    context = "Known pain points, friction logs, and recurring issues to avoid.";
                  }
                  {
                    name = "wiki-market";
                    subdir = "market";
                    context = "Per-project competitive landscape, competitor profiles, UX patterns, and product opportunities.";
                  }
                ];
              };
            }
          );
        in
        {
          home.packages = [ pkgs.hermes-mcp-sync ];
          xdg.configFile."hermes-mcp/config.json".source = hermesMcpConfig;

          # Merge only hermes-wiki and hermes-kanban into mutable harness MCP configs;
          # never clobbers unrelated servers or stow-managed paths.
          home.activation.hermesMcpSync =
            lib.hm.dag.entryAfter
              [
                "writeBoundary"
                "stowHome"
                "stowPrivateHome"
              ]
              ''
                if [[ -v DRY_RUN ]]; then
                  ${lib.getExe pkgs.hermes-mcp-sync} --config ${hermesMcpConfig} --dry-run
                elif ! mcp_out=$(${lib.getExe pkgs.hermes-mcp-sync} --config ${hermesMcpConfig} 2>&1); then
                  warnEcho "hermes-mcp-sync: failed to update one or more harness configs"
                  echo "$mcp_out"
                elif [ -n "$mcp_out" ]; then
                  noteEcho "hermes-mcp-sync: updated interactive MCP configs"
                  echo "$mcp_out"
                fi
              '';
        }
      )
    ];

  # User identity
  home.username = "pperanich";

  # The personal fleet's Rex hosts; home/.config/rex/init.lua loads them.
  xdg.configFile."rex/hosts.lua".source = ./rex-hosts.lua;
  home.sessionVariables = lib.mkIf desktop {
    OPENCODE_CONFIG_DIR = "${config.home.homeDirectory}/.config/opencode/profiles/default/";
  };
}
