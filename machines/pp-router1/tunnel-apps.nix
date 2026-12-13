# Externally-gated tunnel services: each entry wires Caddy, tunnel ingress, and
# Cloudflare Access together so a service is never exposed without its gate.
{
  config,
  lib,
  ...
}:
let
  inherit (lib.my.homelab) mkSub;
  caddyCrowdsecEnabled = config.my.router.ids.enable && config.my.router.ids.caddyBouncer.enable;
  mkLogFile = filename: ''
    output file /var/log/caddy/${filename}.log {
      mode 0640
    }
  '';

  gitPagesDomain = config.my.gitPages.domain;
  gitPagesDomainRegex = lib.replaceStrings [ "." ] [ "\\." ] gitPagesDomain;

  tunnelApps = [
    {
      sub = "share";
      backend = "http://${config.my.gitPages.address}:${toString config.my.gitPages.port}";
      port = 8225;
      emailsSecret = "pages-share-allowlist";
      sessionDuration = "720h";
      preProxyConfig = ''
        @write not method GET HEAD
        handle @write {
          respond "Method Not Allowed" 405
        }
        @internal path_regexp (^|/)\.git-pages(/|$)
        handle @internal {
          respond "Not Found" 404
        }
      '';
      extraConfig = ''
        header_up Host ${gitPagesDomain}
        header_up -Forge-Authorization
        header_down Location ^https://${gitPagesDomainRegex}/ https://${mkSub "share"}/
      '';
    }
  ];

  managed = builtins.filter (a: a ? emailsSecret) tunnelApps;

  mkListener =
    app:
    lib.nameValuePair "http://:${toString app.port}" {
      listenAddresses = [ "127.0.0.1" ];
      logFormat = mkLogFile "public-${app.sub}";
      extraConfig = ''
        ${lib.optionalString caddyCrowdsecEnabled "crowdsec"}
        header Strict-Transport-Security "max-age=31536000"
        ${app.preProxyConfig or ""}
        handle {
          reverse_proxy ${app.backend} {
            header_up X-Forwarded-For {client_ip}
            ${app.extraConfig or ""}
          }
        }
      '';
    };

  mkIngress = app: lib.nameValuePair (mkSub app.sub) "http://localhost:${toString app.port}";

  mkAppJson =
    app:
    ''{"domain":"${mkSub app.sub}","name":"cf-access: ${app.sub}",''
    + ''"sessionDuration":"${app.sessionDuration or "24h"}",''
    + ''"emails":${config.sops.placeholder.${app.emailsSecret}}}'';

  accessConfig = ''{"apps":[${lib.concatMapStringsSep "," mkAppJson managed}]}'';
in
{
  services.caddy.virtualHosts = lib.listToAttrs (map mkListener tunnelApps);

  my.cloudflareTunnel.ingress = lib.listToAttrs (map mkIngress tunnelApps);

  sops.secrets = lib.genAttrs (map (a: a.emailsSecret) managed) (_: { });

  sops.templates."cf-access-apps.json" = lib.mkIf (managed != [ ]) {
    content = accessConfig;
    restartUnits = [ "cf-access-sync.service" ];
  };

  my.cloudflareAccess = lib.mkIf (managed != [ ]) {
    enable = true;
    configFile = config.sops.templates."cf-access-apps.json".path;
  };

  # Reconcile Access gates before publishing tunnel CNAMEs; best-effort so ungated apps still sync.
  systemd.services.cf-tunnel-dns-sync = lib.mkIf (managed != [ ]) {
    after = [ "cf-access-sync.service" ];
    wants = [ "cf-access-sync.service" ];
  };
}
