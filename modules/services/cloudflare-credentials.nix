# Single owner of the Cloudflare API credentials shared by cf-dns, cf-tunnel,
# cf-access and Caddy's DNS-01 solver.
#
# The env var names live here and nowhere else: machines name the sops keys,
# consumers read my.cloudflare.envFile. Nothing outside this file spells
# CLOUDFLARE_API_TOKEN.
#
# Usage in machine config:
#   my.cloudflare = {
#     enable = true;
#     accountIdSecret = "cloudflare-account-id";  # cf tunnel sync-dns needs it
#   };
_:
let
  mkCloudflareOptions =
    {
      config,
      lib,
      isLinux,
    }:
    let
      cfg = config.my.cloudflare;
    in
    {
      enable = lib.mkEnableOption "shared Cloudflare API credentials";

      apiTokenSecret = lib.mkOption {
        type = lib.types.str;
        default = "cloudflare-api-token";
        description = "sops key holding the Zone:DNS:Edit + Zone:Zone:Read API token.";
      };

      accountIdSecret = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = ''
          sops key holding the account ID. Required by cf-tunnel-dns-sync and
          cf-access-sync; leave null when only DNS or Caddy consume these
          credentials.
        '';
      };

      envFile = lib.mkOption {
        type = lib.types.nullOr lib.types.path;
        readOnly = true;
        default = if cfg.enable then config.sops.templates."cloudflare.env".path else null;
        defaultText = lib.literalMD "the generated env file, or `null` when disabled";
        description = "Read-only. Env file defining CLOUDFLARE_API_TOKEN (and CLOUDFLARE_ACCOUNT_ID when accountIdSecret is set).";
      };
    }
    // lib.optionalAttrs isLinux {
      restartUnits = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        description = ''
          Units restarted when the credentials change. Consumers append
          themselves, so a rotated token takes effect on the next activation
          instead of at the next reboot.
        '';
      };
    };

  mkCloudflareConfig =
    {
      config,
      lib,
      isLinux,
    }:
    let
      cfg = config.my.cloudflare;
    in
    lib.mkIf cfg.enable {
      sops.secrets = {
        ${cfg.apiTokenSecret} = { };
      }
      // lib.optionalAttrs (cfg.accountIdSecret != null) {
        ${cfg.accountIdSecret} = { };
      };

      # Root-owned 0400: read before privilege drop or by root-run daemons.
      sops.templates."cloudflare.env" = {
        owner = "root";
        group = if isLinux then "root" else "wheel";
        mode = "0400";
        content = ''
          CLOUDFLARE_API_TOKEN=${config.sops.placeholder.${cfg.apiTokenSecret}}
        ''
        + lib.optionalString (cfg.accountIdSecret != null) ''
          CLOUDFLARE_ACCOUNT_ID=${config.sops.placeholder.${cfg.accountIdSecret}}
        '';
      }
      // lib.optionalAttrs isLinux {
        inherit (cfg) restartUnits;
      };
    };
in
{
  flake.modules = {
    nixos.cloudflareCredentials =
      {
        config,
        lib,
        ...
      }:
      {
        options.my.cloudflare = mkCloudflareOptions {
          inherit config lib;
          isLinux = true;
        };
        config = mkCloudflareConfig {
          inherit config lib;
          isLinux = true;
        };
      };

    darwin.cloudflareCredentials =
      {
        config,
        lib,
        ...
      }:
      {
        options.my.cloudflare = mkCloudflareOptions {
          inherit config lib;
          isLinux = false;
        };
        config = mkCloudflareConfig {
          inherit config lib;
          isLinux = false;
        };
      };
  };
}
