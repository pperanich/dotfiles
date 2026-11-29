# Nix-driven documentation generation and sandboxed validation gates.
{
  inputs,
  config,
  ...
}:
let
  inherit (config.flake) lib modules;
  machinesDir = ../../machines;
  rootPrefix = "${toString ../..}/";

  specialArgs = {
    inherit inputs lib modules;
    outputs = config.flake;
  };

  # Evaluate NixOS and Darwin modules without router aggregator or duplicate rex.
  nixosEval = inputs.nixpkgs.lib.nixosSystem {
    inherit specialArgs;
    modules = [
      {
        networking.hostName = "docs-eval";
        nixpkgs.hostPlatform = "x86_64-linux";
        system.stateVersion = "25.05";
      }
    ]
    ++ builtins.attrValues (
      lib.removeAttrs modules.nixos [
        "router"
        "rex"
      ]
    );
  };

  darwinEval = inputs.darwin.lib.darwinSystem {
    inherit specialArgs;
    modules = [
      {
        networking.hostName = "docs-eval";
        nixpkgs.hostPlatform = "aarch64-darwin";
      }
    ]
    ++ builtins.attrValues (lib.removeAttrs modules.darwin [ "rex" ]);
  };

  cleanDecl = d: if builtins.isAttrs d then d else lib.removePrefix rootPrefix (toString d);
  transformOptions = opt: opt // { declarations = map cleanDecl opt.declarations; };

  # Read host platform/class from configuration.nix without evaluating imports (avoids pp-nas1/feed-me).
  platformOf =
    host:
    let
      f = import (machinesDir + "/${host}/configuration.nix");
      args = lib.mapAttrs (
        name: _:
        specialArgs.${name}
          or (throw "docs.nix: ${host}'s nixpkgs.hostPlatform must not depend on `${name}`")
      ) (builtins.functionArgs f);
      attrs = if builtins.isFunction f then f args else f;
      raw =
        attrs.nixpkgs.hostPlatform
          or (throw "docs.nix: machines/${host}/configuration.nix must set nixpkgs.hostPlatform directly");
      unwrap = v: if v ? _type && v._type == "override" then unwrap v.content else v;
      platform = unwrap raw;
    in
    if lib.isString platform then
      platform
    else
      platform.system or (throw "docs.nix: ${host}'s nixpkgs.hostPlatform must be a string or attrset");

  classOf =
    host:
    let
      platform = lib.systems.elaborate (platformOf host);
    in
    if platform.isDarwin then
      "darwin"
    else if platform.isLinux then
      "nixos"
    else
      throw "docs.nix: ${host}'s platform ${platform.system} is neither Linux nor Darwin";

  hostDirs = lib.filterAttrs (
    host: type: type == "directory" && builtins.pathExists (machinesDir + "/${host}/configuration.nix")
  ) (if builtins.pathExists machinesDir then builtins.readDir machinesDir else { });

  routerCfg = config.flake.nixosConfigurations.pp-router1.config;

  fleetData = {
    domainName = routerCfg.my.router.dhcp.domainName;
    tailnetDomain = routerCfg.my.headscale.baseDomain;
    publicDomain = lib.my.homelab.publicDomain;
    hosts = lib.mapAttrs (host: _: {
      platform = platformOf host;
      class = classOf host;
      deploy =
        if config.flake.deploy.nodes ? ${host} then
          {
            inherit (config.flake.deploy.nodes.${host}) hostname;
            remoteBuild = config.flake.deploy.nodes.${host}.remoteBuild or false;
          }
        else
          null;
      sshHostKey = lib.my.sshHostKeys.${host} or null;
    }) hostDirs;
    # Strip extraConfig to avoid forcing pkgs.personal-site during doc eval.
    caddyVhosts = lib.mapAttrs (_: v: {
      listenAddresses = v.listenAddresses or [ ];
    }) routerCfg.services.caddy.virtualHosts;
    homepageServices = routerCfg.services.homepage-dashboard.services;
    cloudflareDnsRecords = routerCfg.my.cloudflareDns.records;
    cloudflareTunnelIngress = routerCfg.my.cloudflareTunnel.ingress;
    extraLocalData = routerCfg.my.router.dns.extraLocalData;
    blackbox = {
      inherit (routerCfg.my.observability.blackbox)
        httpTargets
        authHttpTargets
        proxyCanary
        ;
    };
    headscalePolicy = {
      inherit (routerCfg.my.headscale.policy)
        groups
        tagOwners
        acls
        ;
    };
    networkSegments = routerCfg.my.router.networks.segments;
  };
in
{
  perSystem =
    { pkgs, ... }:
    let
      nixosDoc = pkgs.nixosOptionsDoc {
        options = {
          inherit (nixosEval.options) my;
        };
        documentType = "none";
        warningsAreErrors = false;
        inherit transformOptions;
      };

      darwinDoc = pkgs.nixosOptionsDoc {
        options = {
          inherit (darwinEval.options) my;
        };
        documentType = "none";
        warningsAreErrors = false;
        inherit transformOptions;
      };

      fleetJson = pkgs.writeText "fleet-inventory.json" (builtins.toJSON fleetData);

      docsReference =
        pkgs.runCommand "docs-reference"
          {
            nativeBuildInputs = [ pkgs.python3 ];
          }
          ''
            mkdir -p "$out"
            python3 ${../../bin/render-docs-reference.py} \
              --nixos-options "${nixosDoc.optionsJSON}/share/doc/nixos/options.json" \
              --darwin-options "${darwinDoc.optionsJSON}/share/doc/nixos/options.json" \
              --fleet-json "${fleetJson}" \
              --out-dir "$out"
          '';

      generatedDocsSrc = pkgs.lib.fileset.toSource {
        root = ../..;
        fileset = ../../docs/src/content/docs/reference/generated;
      };

      docsHygieneSrc = pkgs.lib.fileset.toSource {
        root = ../..;
        fileset = pkgs.lib.fileset.unions [
          ../../docs/src/content/docs
          ../../docs/astro.config.mjs
          ../../docs/public/_redirects
          ../../docs/scripts/check-docs.mjs
        ];
      };
    in
    {
      packages.docs-reference = docsReference;

      checks = {
        docs-reference-fresh =
          pkgs.runCommand "docs-reference-fresh"
            {
              nativeBuildInputs = [ pkgs.diffutils ];
            }
            ''
              if ! diff -ru "${docsReference}" "${generatedDocsSrc}/docs/src/content/docs/reference/generated"; then
                echo "Generated reference docs are out of date; run: bin/gen-docs-reference.sh" >&2
                exit 1
              fi
              touch "$out"
            '';

        docs-hygiene =
          pkgs.runCommand "docs-hygiene"
            {
              nativeBuildInputs = [ pkgs.bun ];
            }
            ''
              bun "${docsHygieneSrc}/docs/scripts/check-docs.mjs"
              touch "$out"
            '';
      };
    };
}
