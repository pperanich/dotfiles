# Homepage dashboard — landing page for all internal services.
# External modules (for example inputs.feed-me.nixosModules.router) add
# their own groups or entries via my.homepage.groups.
{ lib, ... }:
let
  inherit (lib.my.homelab) mkSub;
in
{
  my.homepage = {
    enable = true;
    # Internal-only — not exposed to WAN, Caddy handles access control
    allowedHosts = mkSub "home";
    groups = {
      Network = {
        order = 10;
        style = "row";
        columns = 4;
        services = [
          {
            name = "Unifi";
            icon = "unifi";
            sub = "unifi";
            description = "Network controller";
          }
          {
            name = "ntopng";
            icon = "ntopng";
            sub = "ntopng";
            description = "Network monitoring";
          }
          {
            name = "Grafana";
            icon = "grafana";
            sub = "grafana";
            description = "Metrics, logs & alerts";
          }
          {
            name = "Alertmanager";
            icon = "alertmanager";
            sub = "grafana";
            path = "/alerting/list";
            description = "Alert routing & silences";
          }
        ];
      };

      Media = {
        order = 20;
        style = "row";
        columns = 4;
        services = [
          {
            name = "Jellyfin";
            icon = "jellyfin";
            sub = "jellyfin";
            description = "Movies, TV & music streaming";
          }
          {
            name = "Navidrome";
            icon = "navidrome";
            sub = "navidrome";
            description = "Music server";
          }
          {
            name = "Audiobookshelf";
            icon = "audiobookshelf";
            sub = "audiobookshelf";
            description = "Audiobooks & podcasts";
          }
          {
            name = "Sunshine";
            icon = "sunshine";
            sub = "sunshine";
            description = "Game streaming host (pp-wd1)";
          }
        ];
      };

      Services = {
        order = 30;
        style = "row";
        columns = 3;
        services = [
          {
            name = "Immich";
            icon = "immich";
            sub = "immich";
            description = "Photo & video backup";
          }
          {
            name = "Nextcloud";
            icon = "nextcloud";
            sub = "nextcloud";
            description = "File sync & collaboration";
          }
          {
            name = "OpenCloud";
            icon = "open-cloud";
            sub = "opencloud";
            description = "File sync";
          }
          {
            name = "Vaultwarden";
            icon = "vaultwarden";
            sub = "vault";
            description = "Password manager";
          }
          {
            name = "Scan";
            icon = "scrutiny"; # placeholder icon; swap later
            sub = "scan";
            description = "Network scanner (Canon TR4500)";
          }
          {
            name = "Paperless";
            icon = "paperless-ngx";
            sub = "paperless";
            description = "Document archive & OCR";
          }
          {
            name = "DocuSeal";
            icon = "docuseal";
            sub = "docuseal";
            description = "Document signing";
          }
          {
            name = "Radicale";
            icon = "radicale";
            sub = "dav";
            description = "Calendar & contacts sync";
          }
          {
            name = "Home Assistant";
            icon = "home-assistant";
            sub = "hass";
            description = "Home automation";
          }
          {
            name = "Gitea";
            icon = "gitea";
            sub = "gitea";
            description = "Self-hosted git";
          }
          {
            name = "Pages";
            icon = "https://${mkSub "pages"}/favicon.svg";
            sub = "pages";
            description = "Published docs & project sites";
          }
          {
            name = "Hermes";
            icon = "sh-hermes-agent";
            sub = "hermes";
            description = "Coding coordinator";
          }
          {
            name = "Headplane";
            icon = "headscale";
            sub = "headplane";
            path = "/admin";
            description = "Tailnet admin (Headscale)";
          }
          {
            name = "Vaultwarden Admin";
            icon = "vaultwarden";
            sub = "vault-admin";
            path = "/admin";
            description = "Admin panel (internal only)";
          }
        ];
      };
    };

    widgets = [
      {
        resources = {
          cpu = true;
          memory = true;
          disk = "/";
        };
      }
      {
        search = {
          provider = "duckduckgo";
          target = "_blank";
        };
      }
    ];
  };
}
