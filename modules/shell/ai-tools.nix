# CLI and desktop coding agents from numtide's llm-agents.nix.
# Their binary cache is configured for every host in modules/system/base.nix.
{ inputs, ... }:
let
  aiCliTools =
    { pkgs, ... }:
    let
      agents = inputs.llm-agents.packages.${pkgs.stdenv.hostPlatform.system};
    in
    {
      home.sessionVariables.PI_PROGRAM_STATUS = "1";

      home.packages = [
        agents.claude-code
        agents.opencode2
        agents.codex
        agents.herdr
        agents.pi
        agents.antigravity-cli
        agents.qmd
      ];
    };
in
{
  flake.modules.homeManager = {
    inherit aiCliTools;

    aiTools =
      { pkgs, lib, ... }:
      let
        agents = inputs.llm-agents.packages.${pkgs.stdenv.hostPlatform.system};
      in
      {
        imports = [ aiCliTools ];

        home.packages = [
          agents.claude-desktop
          agents.antigravity-hub
        ]
        ++ lib.optional (agents ? handy) agents.handy;
      };
  };
}
