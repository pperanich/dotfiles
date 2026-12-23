# Dynamic DNS: sync Kea DHCP leases → Unbound local-data
#
# When a DHCP client gets a lease with a hostname, that hostname becomes
# resolvable as <hostname>.home.arpa via Unbound. Records are kept in sync via
# a systemd path unit (inotify on the lease file) and a periodic timer fallback.
# The timer also re-syncs after Unbound restarts (partOf binding).
_: {
  flake.modules.nixos.routerDdns =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.router;
      dnsCfg = cfg.dns;
      enabled = cfg.enable && dnsCfg.enable && cfg.dhcp.enable && dnsCfg.ddns.enable;
      domain = cfg.dhcp.domainName; # "home.arpa"
      domainLower = lib.toLower domain;
      leaseFile = "/var/lib/kea/dhcp4-leases.csv";
      trackingFile = "/run/kea-unbound-sync/records";

      allStaticReservations = cfg._internal.staticHostReservations or [ ];

      extraLocalHostnames =
        let
          extractHost =
            raw:
            let
              tok = lib.removeSuffix "." (lib.toLower (builtins.head (lib.splitString " " (lib.trim raw))));
            in
            if lib.hasSuffix ".${domainLower}" tok then
              builtins.head (lib.splitString "." (lib.removeSuffix ".${domainLower}" tok))
            else if !(lib.hasInfix "." tok) then
              tok
            else
              null;
        in
        lib.filter (h: h != null && h != "") (
          map extractHost dnsCfg.extraLocalData ++ map (s: extractHost s.name) cfg.services
        );

      protectedHostnames = lib.unique (
        [
          "router"
          "gateway"
          "unifi"
          "wpad"
          "isatap"
          "localhost"
          (lib.toLower cfg.hostname)
          (lib.toLower config.networking.hostName)
        ]
        ++ map (r: r.hostname) allStaticReservations
        ++ extraLocalHostnames
        ++ lib.optionals cfg.networks.enable (map lib.toLower (lib.attrNames cfg.networks.segments))
        ++ map lib.toLower dnsCfg.ddns.extraBlockedHostnames
      );

      publishedSegments = lib.filterAttrs (
        _: seg: seg.isolation == "none" || dnsCfg.ddns.isolatedSegmentMode == "subdomain"
      ) cfg.networks.segments;

      subnetZones =
        if cfg.networks.enable then
          lib.mapAttrsToList (
            segName: seg:
            "${seg.subnet}=${lib.optionalString (seg.isolation != "none") "${lib.toLower segName}."}${domain}"
          ) publishedSegments
        else
          [ "${cfg.lan.subnet}=${domain}" ];
    in
    {
      options.my.router.dns.ddns = {
        enable = lib.mkEnableOption "dynamic DNS updates from DHCP leases to Unbound";
        isolatedSegmentMode = lib.mkOption {
          type = lib.types.enum [
            "subdomain"
            "exclude"
          ];
          default = "subdomain";
          description = ''
            How DHCP leases from isolated VLAN segments (`isolation != "none"`) are registered in DNS:
            - `subdomain`: register only under `<hostname>.<segment>.<domain>` (e.g. `device.iot.home.arpa`)
            - `exclude`: do not register dynamic DNS records for isolated VLAN clients
          '';
        };
        extraBlockedHostnames = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [ ];
          description = "Additional hostnames blocked from dynamic DHCP DNS registration.";
        };
      };

      config = lib.mkMerge [
        # Warning fires even when prerequisites are missing (outside mkIf enabled)
        {
          warnings = lib.optional (
            dnsCfg.ddns.enable && !(cfg.enable && dnsCfg.enable && cfg.dhcp.enable)
          ) "router: dns.ddns.enable has no effect without router, DNS, and DHCP all enabled";
        }

        (lib.mkIf enabled {
          # Domain consistency: DHCP domain must match DNS local zone
          assertions = [
            {
              assertion = "${cfg.dhcp.domainName}." == dnsCfg.localZone;
              message = "router: dns.ddns requires dhcp.domainName ('${cfg.dhcp.domainName}') to match dns.localZone ('${dnsCfg.localZone}')";
            }
          ];

          systemd = {
            # Sync service — runs the script once per invocation
            services = {
              kea-unbound-sync = {
                description = "Sync Kea DHCP leases to Unbound DNS";
                after = [
                  "unbound.service"
                  "kea-dhcp4-server.service"
                ];
                wants = [ "unbound.service" ];
                path = [ config.services.unbound.package ];
                environment = {
                  LEASE_FILE = leaseFile;
                  TRACKING_FILE = trackingFile;
                  DOMAIN = domain;
                  PROTECTED_HOSTS = toString protectedHostnames;
                  STATIC_HOSTS = toString (map (r: "${r.hostname}=${r.ip}") allStaticReservations);
                  SUBNET_ZONES = toString subnetZones;
                };
                serviceConfig = {
                  Type = "oneshot";
                  ExecStart = lib.getExe pkgs.kea-unbound-sync;
                  RuntimeDirectory = "kea-unbound-sync";
                  RuntimeDirectoryPreserve = true;

                  # Sandboxing: script parses attacker-influenced DHCP hostnames.
                  # Runs as unbound (owns unbound_control.key) with read-only DAC
                  # bypass so it can read Kea's DynamicUser /var/lib/private/kea CSV.
                  User = config.services.unbound.user;
                  Group = config.services.unbound.group;
                  AmbientCapabilities = [ "CAP_DAC_READ_SEARCH" ];
                  CapabilityBoundingSet = [ "CAP_DAC_READ_SEARCH" ];
                  ProtectSystem = "strict";
                  ProtectHome = true;
                  PrivateTmp = true;
                  PrivateDevices = true;
                  ProtectHostname = true;
                  ProtectClock = true;
                  ProtectKernelTunables = true;
                  ProtectKernelModules = true;
                  ProtectKernelLogs = true;
                  ProtectControlGroups = true;
                  RestrictAddressFamilies = [
                    "AF_UNIX"
                    "AF_INET"
                    "AF_INET6"
                  ];
                  RestrictNamespaces = true;
                  RestrictRealtime = true;
                  RestrictSUIDSGID = true;
                  LockPersonality = true;
                  MemoryDenyWriteExecute = true;
                  SystemCallArchitectures = "native";
                  UMask = "0077";
                  NoNewPrivileges = true;
                };
              };

              # Ensure the safety-net timer starts whenever Unbound does.
              # partOf propagates stop but NOT start — without this, a manual
              # stop→start (or NixOS rebuild) leaves the timer dead.
              unbound = {
                wants = [ "kea-unbound-sync.timer" ];

                serviceConfig = {
                  # Clear tracking file when Unbound stops/restarts — dynamic records are
                  # lost on restart, so the next sync must re-add everything.
                  # '+' runs with full privileges (file is root-owned, Unbound runs as unbound user)
                  ExecStopPost = "+-${pkgs.coreutils}/bin/rm -f ${trackingFile}";

                  # Re-sync immediately after Unbound starts — triggers the sync service
                  # asynchronously (--no-block) so it doesn't block Unbound startup.
                  # '+' runs with root privileges (Unbound service runs as unbound user).
                  ExecStartPost = "+-${pkgs.systemd}/bin/systemctl start --no-block kea-unbound-sync.service";
                };
              };
            };

            # Path unit — triggers sync when Kea writes the lease file
            paths.kea-unbound-sync = {
              description = "Watch Kea lease file for changes";
              wantedBy = [ "multi-user.target" ];
              pathConfig = {
                PathModified = leaseFile;
                Unit = "kea-unbound-sync.service";
              };
            };

            # Timer — periodic fallback (catches missed inotify events)
            # partOf: when Unbound restarts (losing dynamic records), this timer
            # also restarts and fires immediately (OnBootSec triggers from activation)
            timers.kea-unbound-sync = {
              description = "Periodic Kea→Unbound lease sync";
              wantedBy = [ "timers.target" ];
              partOf = [ "unbound.service" ];
              timerConfig = {
                OnBootSec = "30s";
                OnUnitActiveSec = "5min";
              };
            };
          };
        })
      ];
    };
}
