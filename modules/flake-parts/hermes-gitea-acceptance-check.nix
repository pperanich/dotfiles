# Offline fake-forge pytest check for patches/hermes-gitea-pr-acceptance.patch.
# The patch stays unactivated on live hosts until an operator decision promotes it.
{ inputs, ... }:
{
  perSystem =
    { lib, pkgs, ... }:
    let
      pyEnv = pkgs.python3.withPackages (ps: [
        ps.pytest
        ps.pyyaml
        ps.ruamel-yaml
        ps.python-dotenv
      ]);
      testSrc = lib.fileset.toSource {
        root = ../../pkgs/hermes-gitea-acceptance-tests;
        fileset = ../../pkgs/hermes-gitea-acceptance-tests/test_gitea_pr_acceptance_offline.py;
      };
      patchFile = ../../patches/hermes-gitea-pr-acceptance.patch;
    in
    {
      checks.hermes-gitea-acceptance-test = pkgs.runCommand "hermes-gitea-acceptance-test" { } ''
        set -euo pipefail
        export HOME="$TMPDIR/home"
        export HERMES_HOME="$TMPDIR/hermes"
        export PYTHONDONTWRITEBYTECODE=1
        mkdir -p "$HOME" "$HERMES_HOME" "$TMPDIR/src"

        for entry in "${inputs.hermes-agent}"/*; do
          base="$(basename "$entry")"
          case "$base" in
            apps|assets|docs|evals|nix|optional-skills|plugin-catalog|tests|tests-js|ui-tui|web|website|node_modules)
              continue
              ;;
          esac
          cp -r --no-preserve=mode "$entry" "$TMPDIR/src/$base"
        done

        cd "$TMPDIR/src"
        "${pkgs.patch}/bin/patch" -p1 --fuzz=0 -i "${patchFile}"

        export PYTHONPATH="$TMPDIR/src"
        "${pyEnv}/bin/pytest" -o "cache_dir=$TMPDIR/pytest-cache" "${testSrc}/test_gitea_pr_acceptance_offline.py" -v
        touch "$out"
      '';
    };
}
