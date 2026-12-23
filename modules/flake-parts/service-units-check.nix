# A synthetic host: command-line quoting, restarts on a changed secret, and alerting by webhook only.
{
  inputs,
  config,
  lib,
  ...
}:
let
  # Everything systemd rewrites in a command line: a specifier, a variable, a backslash and quotes.
  awkward = "x%20y$HOME\\z'\"";
  # The same value escaped as systemd.service(5) asks, without the closing quote.
  escaped = "\"x%%20y$$HOME\\\\z'\\\"";

  webhook = {
    enable = true;
    targetUrl = awkward;
    secretSecret = "webhook-secret";
  };

  host =
    (inputs.nixpkgs.lib.nixosSystem {
      specialArgs = {
        inherit inputs;
        inherit (config.flake) lib modules;
        outputs = config.flake;
      };
      modules =
        (with config.flake.modules.nixos; [
          sops
          cloudflareCredentials
          cloudflareTunnel
          gitea
          giteaRunner
          hermesHostProbes
          observability
          paperless
          stalwart
        ])
        ++ [
          {
            # The dash is escaped in the runner's unit name.
            networking.hostName = "units-check";
            nixpkgs = {
              hostPlatform = "x86_64-linux";
              overlays = builtins.attrValues (import ../../overlays { inherit inputs; });
            };
            my = {
              cloudflareTunnel = {
                enable = true;
                tunnelId = "11111111-2222-3333-4444-555555555555";
                zone = awkward;
                credentialsSecret = "tunnel-credentials";
                ingress.${awkward} = "http://localhost";
              };
              gitea = {
                enable = true;
                webhookBridge = webhook;
              };
              giteaRunner = {
                enable = true;
                url = "https://gitea.example.test";
                tokenSecret = "runner-token";
              };
              hermesHostProbes = {
                glitchtipWatch = webhook // {
                  glitchtipUrl = awkward;
                  hostHeader = awkward;
                  orgSlug = awkward;
                  apiTokenSecret = "api-token";
                };
                backupAudit = webhook // {
                  hostLabel = awkward;
                  units = [ awkward ];
                  freshGlobs = [ awkward ];
                  diskPaths = [ awkward ];
                };
              };
              observability = {
                enable = true;
                alerts.webhook = webhook;
              };
              paperless = {
                domain = awkward;
                webhookDigest = webhook // {
                  apiTokenSecret = "api-token";
                };
              };
              stalwart = {
                enable = true;
                webhookIngress = webhook // {
                  listenAddresses = [ awkward ];
                };
              };
            };
          }
        ];
    }).config;

  relayUnits = [
    "hermes-alertmanager-bridge"
    "hermes-backup-audit"
    "hermes-gitea-bridge"
    "hermes-glitchtip-watch"
    "hermes-mail-bridge"
    "paperless-hermes-digest"
  ];

  commandLine = unit: host.systemd.services.${unit}.serviceConfig.ExecStart;
  isEscaped =
    unit:
    lib.hasInfix escaped (commandLine unit)
    && !lib.hasInfix "20y" (lib.replaceStrings [ escaped ] [ "" ] (commandLine unit));
  readsCredential =
    unit:
    lib.hasInfix " --secret-file %d/webhook-secret" (commandLine unit)
    && !lib.hasInfix "%%d/" (commandLine unit);

  restartsOnNewSecret =
    unit:
    let
      loaded = host.systemd.services.${unit}.serviceConfig.LoadCredential;
      secrets = lib.filter (s: lib.any (lib.hasSuffix ":${s.path}") loaded) (
        lib.attrValues host.sops.secrets
      );
    in
    secrets != [ ] && lib.all (s: lib.elem "${unit}.service" s.restartUnits) secrets;

  allPass =
    what: test: units:
    let
      failed = lib.filter (unit: !test unit) units;
    in
    lib.assertMsg (failed == [ ]) "${what}: ${toString failed}";
in
{
  perSystem =
    { pkgs, ... }:
    {
      checks.service-units-eval =
        assert allPass "an option value reaches systemd unescaped" isEscaped (
          relayUnits ++ [ "cf-tunnel-dns-sync" ]
        );
        assert allPass "the %d credential path is missing or escaped" readsCredential relayUnits;
        assert lib.assertMsg host.services.prometheus.alertmanager.enable
          "Alertmanager is off when only the webhook is set";
        assert lib.assertMsg (
          host.services.loki.configuration ? ruler
        ) "Loki evaluates no alert rules when only the webhook is set";
        assert allPass "does not load a sops secret, or keeps running with the old one" restartsOnNewSecret
          [
            "cloudflared-tunnel-11111111-2222-3333-4444-555555555555"
            "gitea-runner-units\\x2dcheck"
          ];
        pkgs.runCommand "service-units-eval" { } ''touch "$out"'';
    };
}
