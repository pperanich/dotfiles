# Pluggable Homepage dashboard with merged, ordered service groups.
_: {
  flake.modules.nixos.homepage =
    {
      config,
      lib,
      ...
    }:
    let
      cfg = config.my.homepage;

      serviceSubmodule = lib.types.submodule {
        options = {
          name = lib.mkOption {
            type = lib.types.str;
            example = "Grafana";
            description = "Display name of the service tile.";
          };

          icon = lib.mkOption {
            type = lib.types.str;
            example = "grafana";
            description = "Homepage icon identifier (dashboard-icons name, mdi-* icon, or HTTPS URL).";
          };

          href = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            example = "https://app.example.com";
            description = "Full destination URL (mutually exclusive with sub).";
          };

          sub = lib.mkOption {
            type = lib.types.nullOr lib.types.str;
            default = null;
            example = "grafana";
            description = "Subdomain under lib.my.homelab.publicDomain (mutually exclusive with href).";
          };

          path = lib.mkOption {
            type = lib.types.str;
            default = "";
            example = "/admin";
            description = "Optional URL path appended when sub is used.";
          };

          description = lib.mkOption {
            type = lib.types.str;
            default = "";
            example = "Metrics, logs & alerts";
            description = "Short subtitle displayed beneath the service name.";
          };
        };
      };

      groupSubmodule = lib.types.submodule {
        options = {
          order = lib.mkOption {
            type = lib.types.int;
            default = 100;
            description = "Sort order of this group relative to other groups (lower appears first).";
          };

          style = lib.mkOption {
            type = lib.types.enum [
              "row"
              "column"
            ];
            default = "row";
            description = "Homepage layout style for this group.";
          };

          columns = lib.mkOption {
            type = lib.types.ints.positive;
            default = 4;
            description = "Number of columns for row layout.";
          };

          services = lib.mkOption {
            type = lib.types.listOf serviceSubmodule;
            default = [ ];
            description = "Service entries rendered inside this group.";
          };
        };
      };

      nonEmptyGroups = lib.filterAttrs (_: g: g.services != [ ]) cfg.groups;

      sortedGroupNames = lib.sort (
        a: b:
        let
          ga = nonEmptyGroups.${a};
          gb = nonEmptyGroups.${b};
        in
        if ga.order != gb.order then ga.order < gb.order else a < b
      ) (builtins.attrNames nonEmptyGroups);

      mkServiceEntry = svc: {
        ${svc.name} = {
          inherit (svc) icon description;
          href = if svc.href != null then svc.href else "https://${lib.my.homelab.mkSub svc.sub}${svc.path}";
        };
      };

      allServices = lib.concatMap (g: g.services) (builtins.attrValues cfg.groups);
    in
    {
      options.my.homepage = {
        enable = lib.mkEnableOption "Homepage dashboard with pluggable service groups";

        allowedHosts = lib.mkOption {
          type = lib.types.str;
          default = "";
          example = "home.example.com";
          description = "Hostname(s) passed to services.homepage-dashboard.allowedHosts.";
        };

        title = lib.mkOption {
          type = lib.types.str;
          default = "Homelab";
          description = "Browser page title for the Homepage dashboard.";
        };

        favicon = lib.mkOption {
          type = lib.types.str;
          default = "https://cdn.jsdelivr.net/gh/walkxcode/dashboard-icons/png/homepage.png";
          description = "Favicon URL for the Homepage dashboard.";
        };

        headerStyle = lib.mkOption {
          type = lib.types.str;
          default = "clean";
          description = "Homepage headerStyle setting.";
        };

        widgets = lib.mkOption {
          type = lib.types.listOf (lib.types.attrsOf lib.types.anything);
          default = [ ];
          description = "Top-level Homepage widgets list.";
        };

        groups = lib.mkOption {
          type = lib.types.attrsOf groupSubmodule;
          default = { };
          description = "Pluggable service groups merged across modules and ordered by group.order.";
        };
      };

      config = lib.mkIf cfg.enable {
        assertions = [
          {
            assertion = cfg.allowedHosts != "";
            message = "my.homepage.allowedHosts must be set when my.homepage.enable is true.";
          }
          {
            assertion = lib.all (svc: (svc.href != null) != (svc.sub != null)) allServices;
            message = "Each my.homepage.groups.<group>.services entry must set exactly one of href or sub.";
          }
          {
            assertion = lib.all (svc: svc.href == null || svc.path == "") allServices;
            message = "my.homepage.groups.<group>.services entries using href must not also set path.";
          }
        ];

        services.homepage-dashboard = {
          enable = true;
          inherit (cfg) allowedHosts widgets;
          settings = {
            inherit (cfg) title favicon headerStyle;
            # List form preserves group.order in Homepage instead of Nix's alphabetical attrset order.
            layout = map (groupName: {
              ${groupName} = {
                inherit (nonEmptyGroups.${groupName}) style columns;
              };
            }) sortedGroupNames;
          };
          services = map (groupName: {
            ${groupName} = map mkServiceEntry nonEmptyGroups.${groupName}.services;
          }) sortedGroupNames;
        };
      };
    };
}
