{
  perSystem =
    {
      config,
      inputs',
      pkgs,
      ...
    }:
    {
      devShells.default = pkgs.mkShellNoCC {
        name = "dotfiles-shell";

        packages = [
          # Secret management
          pkgs.sops
          pkgs.ssh-to-age
          pkgs.gnupg
          pkgs.age
          pkgs.age-plugin-yubikey
          pkgs.bun
          pkgs.uv

          # Deployment & activation ergonomics
          pkgs.deploy-rs
          pkgs.nh
          inputs'.home-manager.packages.home-manager

          # treefmt with config defined in fmt.nix
          config.treefmt.build.wrapper

          # Cloudflare CLI (DNS sync + tunnel provisioning)
          # pkgs.cf
          # ]
          # ++ lib.optionals pkgs.stdenv.hostPlatform.isDarwin [
          #   pkgs.age-plugin-se # Secure Enclave plugin - only works on macOS, requires Swift to build
        ];

        shellHook = ''
          # Default to local sops key without clobbering explicit YubiKey overrides.
          export SOPS_AGE_KEY_FILE="''${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}"

          export PATH=$PWD/bin/:$PATH
        '';
      };
    };
}
