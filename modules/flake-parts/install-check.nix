# Sandboxed test check for bin/install.sh (helpers, templates, Darwin bootstrap, CLI).
_: {
  perSystem =
    { pkgs, ... }:
    let
      testSrc = pkgs.lib.fileset.toSource {
        root = ../..;
        fileset = pkgs.lib.fileset.unions [
          ../../bin/install.sh
          ../../bin/tests/install-test.sh
          ../../templates
        ];
      };
    in
    {
      checks.install-script-test =
        pkgs.runCommand "install-script-test"
          {
            nativeBuildInputs = [
              pkgs.bash
              pkgs.coreutils
              pkgs.gnugrep
              pkgs.gnused
              pkgs.gawk
              pkgs.openssh
              pkgs.ssh-to-age
            ];
          }
          ''
            REPO_ROOT="${testSrc}" bash "${testSrc}/bin/tests/install-test.sh"
            touch "$out"
          '';
    };
}
