{
  lib,
  python3Packages,
  sops,
  age,
  ssh-to-age,
  age-plugin-yubikey,
  mkpasswd,
  openssh,
}:
python3Packages.buildPythonApplication {
  pname = "dotfiles-installer";
  version = "0.1.0";
  pyproject = true;

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./dotfiles_installer
    ];
  };

  build-system = [ python3Packages.setuptools ];

  dependencies = [
    python3Packages.ruamel-yaml
    python3Packages.questionary
    python3Packages.rich
  ];

  # Suffix locked CLI tools so system/test PATH stubs take precedence while
  # fresh machines get cached sops/age/yubikey/mkpasswd with zero extra builds.
  makeWrapperArgs = [
    "--suffix"
    "PATH"
    ":"
    (lib.makeBinPath [
      sops
      age
      ssh-to-age
      age-plugin-yubikey
      mkpasswd
      openssh
    ])
  ];

  # Full integration + template tests run in checks.<system>.install-script-test.
  doCheck = false;

  meta = {
    description = "Modular bootstrap and onboarding CLI for the dotfiles flake";
    mainProgram = "dotfiles-installer";
  };
}
