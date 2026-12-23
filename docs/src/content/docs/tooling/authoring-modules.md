---
title: Authoring Modules
description: Dendritic module export conventions, the eight design rules, secrets-in-modules patterns, and avoiding evalModules infinite recursion.
---

Every `.nix` file under `modules/` is auto-imported by `import-tree` in `flake.nix` (`modules/flake-parts/` and platform modules alike). See [Flake and Module Architecture](/architecture/flake-and-modules/) for the overall wiring and [Service and System Options](/reference/generated/options-services/) for existing option namespaces.

## Dendritic Module Pattern

Platform modules export under `flake.modules.<platform>.<name>`, where `<platform>` is `nixos`, `darwin`, or `homeManager`:

```nix
# modules/services/example.nix
_: {
  flake.modules.nixos.example =
    { config, lib, pkgs, ... }:
    let
      cfg = config.my.example;
    in
    {
      options.my.example = {
        enable = lib.mkEnableOption "example service";
      };

      config = lib.mkIf cfg.enable {
        # service wiring
      };
    };
}
```

- **Naming**: Lowercase kebab-case filenames (`cloudflare-dns.nix`), camelCase export names (`cloudflareDns`), and `my.*` custom option namespaces (`my.cloudflareDns.*`, `my.router.*`).
- **Aggregators vs leaf modules**: Most modules are independent leaves. Exceptions are `modules/router/default.nix` (aggregates all 15 `router*` modules into `flake.modules.nixos.router`) and `modules/users/pperanich.nix` (imports `modules.<class>.rex`).
- **Library helpers (`lib/default.nix`)**: Available as `lib.my.*`: `relativeToRoot`, `sshKeys`, `deploySshKeys`, `sshHostKeys`, `mkKnownHosts`, `forgeLogin`, `homelab`, `getHomeDirs`, and `mkHomeConfigurations`.

## The Eight Design Rules

New and rewritten modules must follow these rules:

1. **The owning module registers itself**: A service declares its own SQLite backup path (`my.backup.sqliteDatabases`), alert rule (`extraAlertRules`), scrape target (`extraLocalTargets`), journal unit (`extraJournalUnits`), insecure-package permit, and mount dependency. See `modules/services/git-pages.nix` and `modules/services/cloudflare-credentials.nix`.
2. **No host names under `modules/`**: Name options by role (`owner`, `domain`, `port`, `address`), never `pp-router1` or `pp-nas1`. Machine-specific values belong in `machines/<host>/`.
3. **No `config.x or false` across modules**: If two modules share a fact, one declares an explicit option for it. For optional cross-module registration (like observability), gate on option existence via `lib.optionalAttrs (options.my ? observability) { ... }` (as in `modules/router/ids.nix` and `modules/services/git-pages.nix`).
4. **Programs over ~30 lines live in `pkgs/` or `bin/`**: Do not embed large Python/Bash/Lua scripts inside Nix string literals (`bin/render-docs-reference.py`, `pkgs/sqlite-snapshot/`, `pkgs/webos-devmode-renew/`).
5. **Comments**: Two lines at most; no finding codes, decision codes, or change history.
6. **Transition flags name their removal step**: Any temporary compatibility option documents when and how it will be deleted.
7. **Data moves and repartitioning**: Rehearse on a throwaway target before review.
8. **Plan departures**: Record any deviation from an agreed design in a short ADR under `docs/src/content/docs/decisions/` in the same change.

## Secrets-in-Modules Pattern

The module that knows an environment variable name owns the `sops.templates` rendering; machines only pass sops key names (`my.<svc>.<secret>Secret`), never raw `VAR=...` templates:

```nix
options.my.svc.adminPasswordSecret = lib.mkOption {
  type = with lib.types; nullOr str;
  default = null;
};

config = lib.mkIf cfg.enable {
  assertions = [
    {
      assertion = cfg.adminPasswordSecret != null;
      message = "my.svc.adminPasswordSecret is unset; the service would start without a password.";
    }
  ];

  sops.secrets.${cfg.adminPasswordSecret} = { };
  sops.templates."svc.env" = {
    content = "IDM_ADMIN_PASSWORD=${config.sops.placeholder.${cfg.adminPasswordSecret}}";
    owner = "svc";
    restartUnits = [ "svc.service" ];
  };
};
```

Key requirements enforced across `modules/`:

- **Fail loudly on missing secrets**: Gate `lib.mkIf` on `cfg.enable`, never on `cfg.adminPasswordSecret != null`, so an unset secret triggers the assertion instead of silently starting unauthenticated.
- **Always set `restartUnits`**: Without `restartUnits`, rotated secrets sit on disk unused until reboot.
- **`sops.validateSopsFiles = lib.mkOverride 900 true`** (`modules/system/sops.nix`): Missing keys in `sops/machines/<host>.yaml` fail at evaluation/build time rather than activation. Downstream private flakes can override this with standard priority if needed; see [Private Machines and Templates](/guides/private-machines/).
- **`EnvironmentFile` vs `LoadCredential`**: `EnvironmentFile` is read by PID 1 before dropping privileges, so it needs no service `owner`. Prefer `LoadCredential` for `DynamicUser = true` units (`docuseal.nix`, `webos-devmode-renew.nix`, `stalwart.nix`).
- **Caddy placeholder escaping**: Inside indented Nix strings (`'' ... ''`), `{$''${var}}` yields a literal `$`. Build Caddy secret placeholders by string concatenation instead (`radicale.nix`, `scanservjs.nix`, `caddy-dns01.nix`):

```nix
"Authorization: Basic {$" + envVarName + "}"
```

## Avoiding `evalModules` Infinite Recursion

Never place a `config`-dependent `lib.mapAttrsToList` directly inside a module-level `lib.mkMerge`:

```nix
# BAD: forcing the mkMerge list spine forces `config` while discovering option keys
config = lib.mkIf (cfg.mode == "namespace") (
  lib.mkMerge (
    [ { systemd.services.base = { ... }; } ]
    ++ lib.mapAttrsToList mkConfinedService cfg.namespace.confinedServices
  )
);
```

When `pkgs.nixosOptionsDoc` or `lib.evalModules` collects top-level keys (`systemd`, `environment`, `options`), evaluating that `mkMerge` spine triggers `infinite recursion encountered` on `_module.freeformType` / `config`.

Keep top-level attribute keys static and push `lib.mkMerge` _inside_ the option attribute (`modules/services/protonvpn.nix`):

```nix
# GOOD: static top-level keys let evalModules inspect option definitions safely
namespaceModeConfig = lib.mkIf (cfg.mode == "namespace") {
  systemd.services = lib.mkMerge (
    [
      {
        protonvpn-netns = { ... };
        protonvpn-tunnel = { ... };
      }
    ]
    ++ lib.mapAttrsToList mkConfinedService cfg.namespace.confinedServices
  );

  environment.etc."netns/${nsName}/resolv.conf" = lib.mkIf cfg.dns.enable { ... };
};
```

## Updating Generated Reference Docs

Whenever you add, rename, or remove `options.my.*` in a NixOS or Darwin module, regenerate the reference pages and verify before committing:

```bash
bin/gen-docs-reference.sh
nix fmt
nix build --no-link .#checks.aarch64-darwin.docs-reference-fresh
```
