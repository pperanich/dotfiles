# Sandboxed test check for the installer (Python CLI package + Bash 3.2 shim).
_: {
  perSystem =
    { pkgs, ... }:
    let
      testPython = pkgs.python3.withPackages (ps: [
        ps.ruamel-yaml
        ps.questionary
        ps.rich
      ]);
      testSrc = pkgs.lib.fileset.toSource {
        root = ../..;
        fileset = pkgs.lib.fileset.unions [
          ../../flake.nix
          ../../bin/install.sh
          ../../bin/tests/install-test.sh
          ../../pkgs/dotfiles-installer
          ../../templates
          ../../sops/.sops.yaml
          ../../sops/machines/pp-ms1.yaml
          ../../sops/users/pperanich-desktop.yaml
          ../../lib/default.nix
          ../../lib/ssh-host-keys.nix
          ../../machines/pp-router1/configuration.nix
          ../../home-profiles/pperanich/rex-hosts.lua
        ];
      };
    in
    {
      checks.install-script-test =
        pkgs.runCommand "install-script-test"
          {
            nativeBuildInputs = [
              testPython
              pkgs.age
              pkgs.age-plugin-yubikey
              pkgs.bash
              pkgs.coreutils
              pkgs.curl
              pkgs.gawk
              pkgs.git
              pkgs.mkpasswd
              pkgs.openssh
              pkgs.sops
              pkgs.ssh-to-age
            ];
          }
          ''
            export REPO_ROOT="${testSrc}"
            export PYTHONPATH="${testSrc}/pkgs/dotfiles-installer"
            python3 -m unittest discover -s "${testSrc}/pkgs/dotfiles-installer/tests" -t "${testSrc}/pkgs/dotfiles-installer" -v
            bash "${testSrc}/bin/tests/install-test.sh"
            touch "$out"
          '';
    };
}
