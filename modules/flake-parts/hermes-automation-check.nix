# Hermetic ruff, pytest, catalog validation, and Hermes-launcher check for pkgs/hermes-automation.
_: {
  perSystem =
    { lib, pkgs, ... }:
    let
      pkg = pkgs.hermes-automation;
      testSrc = lib.fileset.toSource {
        root = ../../pkgs/hermes-automation;
        fileset = lib.fileset.unions [
          ../../pkgs/hermes-automation/pyproject.toml
          ../../pkgs/hermes-automation/src
          ../../pkgs/hermes-automation/tests
        ];
      };
    in
    {
      checks.hermes-automation-test =
        pkgs.runCommand "hermes-automation-test"
          {
            nativeBuildInputs = [ pkgs.git ];
          }
          ''
            set -euo pipefail
            export HOME="$TMPDIR/home"
            export RUFF_CACHE_DIR="$TMPDIR/ruff-cache"
            export PYTHONDONTWRITEBYTECODE=1
            mkdir -p "$HOME" "$RUFF_CACHE_DIR"

            "${pkg.devVenv}/bin/ruff" check --config "${testSrc}/pyproject.toml" "${testSrc}/src" "${testSrc}/tests"
            "${pkg.devVenv}/bin/ruff" format --check --config "${testSrc}/pyproject.toml" "${testSrc}/src" "${testSrc}/tests"
            "${pkg.devVenv}/bin/pytest" -c "${testSrc}/pyproject.toml" -o "cache_dir=$TMPDIR/pytest-cache" "${testSrc}/tests" -v

            # Verify declarative catalog validity, all bin CLIs, and all Hermes .py launchers under foreign Python.
            "${pkg}/bin/hermes-automation" validate
            "${pkg}/bin/hermes-automation" list >/dev/null
            for name in ${lib.concatMapStringsSep " " lib.escapeShellArg pkg.binNames}; do
              "${pkg}/bin/$name" --help >/dev/null
            done
            for name in ${lib.concatMapStringsSep " " lib.escapeShellArg pkg.cronScriptNames}; do
              "${pkgs.python3}/bin/python3" "${pkg}/share/hermes-scripts/$name.py" --help >/dev/null
            done

            touch "$out"
          '';
    };
}
