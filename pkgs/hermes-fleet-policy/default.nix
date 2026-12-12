# Declarative Hermes v1.0 plugin for shared wiki policy sections and critic-scoped Gitea dev merge.
{
  lib,
  runCommand,
}:
let
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.intersection (lib.fileset.unions [
      ./plugin.yaml
      ./__init__.py
      ./fleet_policy
    ]) (lib.fileset.fileFilter (file: file.hasExt "py" || file.hasExt "yaml") ./.);
  };
in
runCommand "hermes-fleet-policy-0.1.0"
  {
    meta = {
      description = "Hermes v1.0 plugin for inherited wiki policies and critic-gated Gitea dev auto-merge";
      license = lib.licenses.mit;
      platforms = lib.platforms.unix;
    };
  }
  ''
    mkdir -p "$out"
    cp -r "${src}"/* "$out/"
  ''
