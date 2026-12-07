{
  inputs,
  ...
}:
{
  imports = [
    inputs.treefmt-nix.flakeModule
  ];

  perSystem = _: {
    treefmt = {
      projectRootFile = "flake.nix";
      programs = {
        deadnix.enable = true;
        jsonfmt.enable = true;
        nixfmt.enable = true;
        prettier.enable = true;
        stylua.enable = true;
        shellcheck.enable = true;
        shfmt.enable = true;
        statix.enable = true;
        yamlfmt.enable = true;
      };
      settings = {
        global.excludes = [
          "*.envrc"
          ".editorconfig"
          "*.directory"
          "*.face"
          "*.fish"
          "*.png"
          "*.toml"
          "*.svg"
          "*.xml"
          "*/.gitignore"
          "LICENSE"
          # sops rewrites these on every edit; reformatting them gains nothing.
          "sops/cloudflared-tunnel.json"
          "sops/git-broker-ca.yaml"
          "sops/machines/*.yaml"
          "sops/users/*.yaml"
          # Starlight / Bun artifacts and Nix-generated reference docs
          "docs/bun.lock"
          "docs/dist/**"
          "docs/.astro/**"
          "docs/node_modules/**"
          "docs/src/content/docs/reference/generated/*.md"
        ];
      };
    };
  };
}
