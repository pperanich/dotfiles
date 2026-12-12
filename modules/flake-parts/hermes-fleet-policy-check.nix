# Hermetic pytest check for pkgs/hermes-fleet-policy.
_: {
  perSystem =
    { lib, pkgs, ... }:
    let
      pyEnv = pkgs.python3.withPackages (ps: [
        ps.pytest
        ps.pyyaml
      ]);
      testSrc = lib.fileset.toSource {
        root = ../../pkgs/hermes-fleet-policy;
        fileset = lib.fileset.unions [
          ../../pkgs/hermes-fleet-policy/plugin.yaml
          ../../pkgs/hermes-fleet-policy/__init__.py
          ../../pkgs/hermes-fleet-policy/fleet_policy
          ../../pkgs/hermes-fleet-policy/tests
        ];
      };
    in
    {
      checks.hermes-fleet-policy-test = pkgs.runCommand "hermes-fleet-policy-test" { } ''
        set -euo pipefail
        export HOME="$TMPDIR/home"
        export PYTHONDONTWRITEBYTECODE=1
        mkdir -p "$HOME"
        "${pyEnv}/bin/pytest" --import-mode=importlib -o "cache_dir=$TMPDIR/pytest-cache" "${testSrc}/tests" -v
        touch "$out"
      '';
    };
}
