# uv2nix packaging for Hermes cron jobs, NixOS webhook relays, and declarative automation sync.
{
  lib,
  callPackage,
  runCommand,
  writeText,
  python3,
  uv2nix,
  pyproject-nix,
  pyproject-build-systems,
}:
let
  pyproject = lib.importTOML ./pyproject.toml;
  inherit (pyproject.project) version;
  binNames = builtins.attrNames pyproject.project.scripts;
  cronScriptNames = pyproject.tool.hermes-automation.cron-scripts;

  workspaceSrc = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./uv.lock
      ./src
    ];
  };

  workspace = uv2nix.lib.workspace.loadWorkspace {
    workspaceRoot = workspaceSrc;
    uvLock = lib.importTOML ./uv.lock;
    inherit pyproject;
  };

  overlay = workspace.mkPyprojectOverlay {
    sourcePreference = "wheel";
  };

  pythonSet =
    (callPackage pyproject-nix.build.packages {
      python = python3;
    }).overrideScope
      (
        lib.composeManyExtensions [
          pyproject-build-systems.overlays.wheel
          overlay
        ]
      );

  venv = pythonSet.mkVirtualEnv "hermes-automation-env" workspace.deps.default;
  devVenv = pythonSet.mkVirtualEnv "hermes-automation-dev-env" workspace.deps.all;

  mkBinLink = name: ''
    ln -s ${lib.escapeShellArg "${venv}/bin/${name}"} "$out/bin/${name}"
  '';

  mkCronLauncher =
    name:
    let
      launcher = writeText "${name}.py" ''
        #!${venv}/bin/python3
        """Hermes cron launcher for ${name} (packaged via uv2nix)."""

        import os
        import sys

        ENTRYPOINT = "${venv}/bin/${name}"
        os.execv(ENTRYPOINT, [ENTRYPOINT, *sys.argv[1:]])
      '';
    in
    ''
      install -Dm755 ${launcher} "$out/share/hermes-scripts/${name}.py"
    '';
in
runCommand "hermes-automation-${version}"
  {
    passthru = {
      inherit
        venv
        devVenv
        binNames
        cronScriptNames
        ;
    };
    meta = {
      description = "Unified uv2nix-packaged Hermes cron CLIs, webhook relays, and catalog sync";
      license = lib.licenses.mit;
      platforms = lib.platforms.unix;
      mainProgram = "hermes-automation";
    };
  }
  ''
    mkdir -p "$out/bin" "$out/share/hermes-scripts"
    ${lib.concatMapStringsSep "\n" mkBinLink binNames}
    ${lib.concatMapStringsSep "\n" mkCronLauncher cronScriptNames}
  ''
