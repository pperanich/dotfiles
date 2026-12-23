# Pluggable router split-horizon TLS re-proxy registration (Unbound A, Cloudflare AAAA,
# Caddy TLS re-proxy, optional Blackbox probe, and optional Gitea webhook allowlist).
_: {
  flake.modules.nixos.splitHorizonProxy =
    {
      config,
      lib,
      options,
      ...
    }:
    let
      cfg = config.my.splitHorizonProxy;

      hasRouter = options.my ? router;
      hasHeadscale = options.my ? headscale;
      hasCloudflareDns = options.my ? cloudflareDns;
      hasObservability = options.my ? observability;
      hasGitea = options.my ? gitea;

      serviceSubmodule = lib.types.submodule (
        { name, ... }:
        {
          options = {
            domain = lib.mkOption {
              type = lib.types.str;
              default = name;
              defaultText = lib.literalExpression "<name>";
              example = "argocd.example.com";
              description = "Public FQDN proxied to the upstream LAN host.";
            };

            upstreamHost = lib.mkOption {
              type = lib.types.str;
              example = "host.home.arpa";
              description = "LAN hostname dialed over HTTPS with tls_server_name set to domain.";
            };

            upstreamIp = lib.mkOption {
              type = lib.types.str;
              example = "10.0.0.50";
              description = "LAN IPv4 address returned by split-horizon Unbound DNS.";
            };

            extraConfig = lib.mkOption {
              type = lib.types.lines;
              default = "";
              description = "Additional Caddyfile directives appended inside the re-proxy virtual host.";
            };

            blackboxPath = lib.mkOption {
              type = lib.types.nullOr lib.types.str;
              default = "";
              example = "/healthz";
              description = "HTTP path probed by Blackbox (empty string probes root; null disables probing).";
            };

            blackboxAuth = lib.mkOption {
              type = lib.types.bool;
              default = false;
              description = "The service answers 401 without a login, so its Blackbox probe expects a 401.";
            };

            giteaWebhook = lib.mkOption {
              type = lib.types.bool;
              default = false;
              description = "Add domain and upstreamIp to my.gitea.webhook.allowedHostList.";
            };
          };
        }
      );

      serviceList = builtins.attrValues cfg.services;

      managedZone =
        if hasCloudflareDns && config.my.cloudflareDns.enable then
          lib.toLower (lib.removeSuffix "." config.my.cloudflareDns.zone)
        else
          "";

      inManagedZone =
        domain:
        let
          d = lib.toLower (lib.removeSuffix "." domain);
        in
        managedZone != "" && (d == managedZone || lib.hasSuffix ".${managedZone}" d);

      inZoneServices = lib.filter (svc: inManagedZone svc.domain) serviceList;
      externalZoneServices = lib.filter (svc: !(inManagedZone svc.domain)) serviceList;
    in
    {
      options.my.splitHorizonProxy = {
        enable = lib.mkEnableOption "pluggable split-horizon upstream TLS proxy registration";

        services = lib.mkOption {
          type = lib.types.attrsOf serviceSubmodule;
          default = { };
          description = "Split-horizon services hosted on LAN peers and re-proxied over TLS for tailnet clients.";
        };
      };

      config = lib.mkIf cfg.enable (
        lib.mkMerge [
          {
            assertions = [
              {
                assertion = hasRouter && config.my.router.enable;
                message = "my.splitHorizonProxy requires my.router.enable = true.";
              }
              {
                assertion = hasHeadscale && config.my.headscale.enable;
                message = "my.splitHorizonProxy requires my.headscale.enable = true.";
              }
              {
                assertion = hasCloudflareDns && config.my.cloudflareDns.enable;
                message = "my.splitHorizonProxy requires my.cloudflareDns.enable = true.";
              }
              {
                assertion = config.services.caddy.enable;
                message = "my.splitHorizonProxy requires services.caddy.enable = true.";
              }
              {
                assertion = lib.all (s: s.domain != "" && s.upstreamHost != "" && s.upstreamIp != "") serviceList;
                message = "Every my.splitHorizonProxy.services entry must set non-empty domain, upstreamHost, and upstreamIp.";
              }
            ];

            services.caddy.virtualHosts = lib.mapAttrs' (
              _: svc:
              lib.nameValuePair svc.domain {
                listenAddresses = [
                  config.my.router.lan.address
                  config.my.headscale.routerTailscaleIpv4
                  config.my.headscale.routerTailscaleIpv6
                ];
                logFormat = ''
                  output file /var/log/caddy/reproxy-${svc.domain}.log {
                    mode 0640
                  }
                '';
                # Without header_up, Caddy sends the dialed address as Host and the upstream answers an empty 200.
                extraConfig = ''
                  header Strict-Transport-Security "max-age=31536000"
                  reverse_proxy https://${svc.upstreamHost} {
                    header_up Host {host}
                    transport http {
                      tls_server_name ${svc.domain}
                    }
                  }
                  ${svc.extraConfig}
                '';
              }
            ) cfg.services;
          }

          # Only sync records under my.cloudflareDns.zone; external zones manage their own AAAA records.
          (lib.optionalAttrs hasCloudflareDns {
            my.cloudflareDns.records = map (svc: {
              type = "AAAA";
              name = svc.domain;
              content = config.my.headscale.routerTailscaleIpv6;
            }) inZoneServices;
          })

          (lib.optionalAttrs hasHeadscale {
            my.headscale.extraRecords = lib.concatMap (svc: [
              {
                name = svc.domain;
                type = "A";
                value = config.my.headscale.routerTailscaleIpv4;
              }
              {
                name = svc.domain;
                type = "AAAA";
                value = config.my.headscale.routerTailscaleIpv6;
              }
            ]) serviceList;
          })

          # Exempt out-of-zone FQDNs from rebind stripping so Blocky/Unbound serve local split-horizon A records.
          (lib.optionalAttrs hasRouter {
            my.router.dns.extraLocalData = map (svc: "${svc.domain}. A ${svc.upstreamIp}") serviceList;
            my.router.dns.privateDomains = lib.unique (map (svc: svc.domain) externalZoneServices);
          })

          (lib.optionalAttrs hasObservability {
            my.observability.blackbox =
              let
                probed = lib.partition (svc: svc.blackboxAuth) (
                  lib.filter (svc: svc.blackboxPath != null) serviceList
                );
                mkUrl = svc: "https://${svc.domain}${svc.blackboxPath}";
              in
              {
                httpTargets = map mkUrl probed.wrong;
                authHttpTargets = map mkUrl probed.right;
              };
          })

          (lib.optionalAttrs hasGitea {
            my.gitea.webhook.allowedHostList = lib.concatMap (
              svc:
              lib.optionals svc.giteaWebhook [
                svc.domain
                svc.upstreamIp
              ]
            ) serviceList;
          })
        ]
      );
    };
}
