# The real router, NAS, and Darwin configs, checked for backup and Hermes structure.
{
  inputs,
  config,
  lib,
  ...
}:
let
  routerBackupEval = config.flake.nixosConfigurations.pp-router1;
  nasBackupEval = config.flake.nixosConfigurations.pp-nas1;
  wslEval = config.flake.nixosConfigurations.pp-wsl1;
  ms1Eval = config.flake.darwinConfigurations.pp-ms1;

  # Synthetic Darwin eval exercising backup, hermesCoordinator, and caddyDns01 with enable = true.
  darwinEnabledEval = inputs.darwin.lib.darwinSystem {
    specialArgs = {
      inherit inputs;
      inherit (config.flake) lib modules;
      outputs = config.flake;
    };
    modules = [
      config.flake.modules.darwin.sops
      config.flake.modules.darwin.cloudflareCredentials
      config.flake.modules.darwin.caddyDns01
      config.flake.modules.darwin.hermesCoordinator
      config.flake.modules.darwin.giteaRunner
      config.flake.modules.darwin.backup
      {
        networking.hostName = "darwin-check";
        nixpkgs = {
          hostPlatform = "aarch64-darwin";
          overlays = builtins.attrValues (import ../../overlays { inherit inputs; });
        };
        system.stateVersion = 6;
        sops = {
          defaultSopsFile = lib.mkForce ../../sops/machines/pp-ms1.yaml;
          validateSopsFiles = lib.mkForce false;
        };
        my = {
          cloudflare.enable = true;
          caddyDns01 = {
            enable = true;
            secrets = [ "example/basic-auth" ];
          };
          hermesCoordinator = {
            enable = true;
            guiUser = true;
            autoLockConsole = true;
            uid = 502;
            gid = 502;
            stateDir = "/Users/hermes";
            model = "gpt-6-sol";
            publicUrl = "https://hermes.example.test";
            username = "operator";
            passwordHashSecret = "hermes/web-password-hash";
            signingKeySecret = "hermes/web-signing-key";
            gitUserName = "Test";
            gitUserEmail = "test@example.test";
          };
          giteaRunner = {
            enable = true;
            url = "https://gitea.example.test";
            tokenSecret = "gitea-runner-token";
            sccacheWebdav.enable = true;
          };
          backup.googleDrive = {
            enable = true;
            passwordSecret = "restic-gdrive-password";
            rcloneConfigSecret = "rclone-gdrive-conf";
            paths = [
              "/var/backups/sqlite"
              "/Users/hermes/.hermes"
            ];
          };
        };
      }
    ];
  };

  nasRepo = nasBackupEval.config.services.borgbackup.repos.pp-router1;

  usesWait4Path =
    job:
    let
      args = job.serviceConfig.ProgramArguments or [ ];
    in
    builtins.length args >= 3
    && builtins.elemAt args 0 == "/bin/sh"
    && lib.hasInfix "/bin/wait4path /nix/store" (builtins.elemAt args 2);

  assertionsPassed =
    lib.assertMsg (
      routerBackupEval.config.services.borgbackup.jobs ? remote
    ) "router Borg job 'remote' is missing"
    # Written out, not read from my.backup.sqliteDatabases, so a missing registration fails.
    &&
      lib.all
        (
          database:
          lib.assertMsg (lib.hasInfix (lib.escapeShellArg database) routerBackupEval.config.services.borgbackup.jobs.remote.preHook) "router Borg job does not snapshot ${database}"
        )
        [
          "gitea=/var/lib/gitea/data/gitea.db"
          "grafana=/var/lib/grafana/data/grafana.db"
          "headscale=/var/lib/headscale/db.sqlite"
          "vaultwarden=/var/lib/vaultwarden/db.sqlite3"
        ]
    && lib.assertMsg (nasRepo.authorizedKeysAppendOnly != [ ]) "NAS Borg repo has no append-only keys"
    && lib.assertMsg (nasRepo.authorizedKeys == [ ]) "NAS Borg repo grants full-access keys"
    && lib.assertMsg (
      nasBackupEval.config.systemd.services.borgbackup-repo-pp-router1.unitConfig.RequiresMountsFor == [
        "/tank/backups/borg/pp-router1"
      ]
    ) "NAS Borg repo unit does not require the repository mount"
    && lib.assertMsg (
      !ms1Eval.config.my.backup.googleDrive.initialize
    ) "pp-ms1 backup must keep initialize = false"
    && lib.assertMsg (
      ms1Eval.config.my.backup.sqliteDatabases ? hermes
    ) "pp-ms1 hermesCoordinator did not register its SQLite DB with my.backup.sqliteDatabases"
    && lib.assertMsg (
      darwinEnabledEval.config.my.backup.sqliteDatabases.hermes == "/Users/hermes/.hermes/state.db"
    ) "darwin synthetic eval did not register /Users/hermes/.hermes/state.db"
    && lib.assertMsg (
      darwinEnabledEval.config.my.caddyDns01.placeholders."example/basic-auth"
      == "{$CADDY_SECRET_EXAMPLE_BASIC_AUTH}"
    ) "darwin caddyDns01 placeholder mismatch"
    &&
      lib.assertMsg
        (
          ms1Eval.config.my.hermesCoordinator.gitea.enable
          && ms1Eval.config.my.hermesCoordinator.github.enable
          && (ms1Eval.config.my.hermesCoordinator.github.owners ? pperanich)
          && (ms1Eval.config.my.hermesCoordinator.github.owners ? zerovdd)
          &&
            ms1Eval.config.launchd.daemons.hermes-agent.serviceConfig.EnvironmentVariables.HERMES_GITEA_URL
            == "https://gitea.prestonperanich.com:8444"
          && builtins.elem {
            address = "10.0.0.1";
            port = 8444;
          } ms1Eval.config.my.hermesCoordinator.pf.allowedTcpEndpoints
          && builtins.elem {
            address = "100.64.0.1";
            port = 8444;
          } ms1Eval.config.my.hermesCoordinator.pf.allowedTcpEndpoints
          && builtins.elem {
            address = "fd7a:115c:a1e0::1";
            port = 8444;
          } ms1Eval.config.my.hermesCoordinator.pf.allowedTcpEndpoints
        )
        "pp-ms1 hermesCoordinator must wire direct Gitea :8444 + GitHub owner auth and pf egress endpoints"
    &&
      lib.assertMsg
        (
          wslEval.config.my.hermesWorker.gitea.enable
          && wslEval.config.my.hermesWorker.github.enable
          && (wslEval.config.my.hermesWorker.github.owners ? pperanich)
          && (wslEval.config.my.hermesWorker.github.owners ? zerovdd)
          && builtins.elem {
            address = "10.0.0.1";
            port = 8444;
          } wslEval.config.my.hermesWorker.egressFirewall.allowedTcpEndpoints
          && builtins.elem {
            address = "100.64.0.1";
            port = 8444;
          } wslEval.config.my.hermesWorker.egressFirewall.allowedTcpEndpoints
          && builtins.elem {
            address = "fd7a:115c:a1e0::1";
            port = 8444;
          } wslEval.config.my.hermesWorker.egressFirewall.allowedTcpEndpoints
        )
        "pp-wsl1 hermesWorker must wire direct Gitea :8444 + GitHub owner auth and nftables egress endpoints"
    && lib.assertMsg (
      routerBackupEval.config.services.caddy.virtualHosts."https://gitea.prestonperanich.com:8444".listenAddresses
      == [
        "10.0.0.1"
        "100.64.0.1"
        "fd7a:115c:a1e0::1"
      ]
    ) "pp-router1 dedicated Gitea :8444 vhost must listen on LAN and tailnet addresses"
    && lib.assertMsg (
      routerBackupEval.config.my.cloudflareAccess.enable
      &&
        routerBackupEval.config.my.cloudflareTunnel.ingress."share.prestonperanich.com"
        == "http://localhost:8225"
      && builtins.elem "cf-access-sync.service" routerBackupEval.config.systemd.services.cf-tunnel-dns-sync.after
      && builtins.elem "cf-access-sync.service" routerBackupEval.config.systemd.services.cf-tunnel-dns-sync.wants
    ) "pp-router1 must gate share.prestonperanich.com via Cloudflare Access before tunnel DNS sync"
    && lib.assertMsg (
      darwinEnabledEval.config.launchd.daemons ? restic-gdrive
    ) "darwin synthetic eval missing restic-gdrive daemon"
    && lib.assertMsg (
      ms1Eval.config.home-manager.users ? hermes
    ) "pp-ms1 missing Home Manager configuration for hermes"
    && lib.assertMsg (
      ms1Eval.config.home-manager.users.hermes.launchd.agents == { }
    ) "pp-ms1 hermes Home Manager must define no LaunchAgents (gui/502 may be inactive during switch)"
    && lib.assertMsg (
      ms1Eval.config.my.hermesCoordinator.colima.profile == "hermes"
    ) "pp-ms1 hermes Colima must use a non-default profile to avoid colliding with stowed colima.yaml"
    && lib.assertMsg (
      wslEval.config.home-manager.users ? hermes
    ) "pp-wsl1 missing Home Manager configuration for hermes"
    && lib.assertMsg (
      wslEval.config.users.users.hermes.homeMode == "0700"
    ) "pp-wsl1 hermes homeMode must remain 0700"
    && lib.assertMsg (
      !wslEval.config.home-manager.users.hermes.programs.atuin.daemon.enable
    ) "pp-wsl1 hermes must keep atuin daemon disabled"
    && lib.assertMsg (
      builtins.elem "a+ /run/WSL - - - - u:hermes:---" wslEval.config.systemd.tmpfiles.rules
      && builtins.elem "a+ /mnt - - - - u:hermes:---" wslEval.config.systemd.tmpfiles.rules
    ) "pp-wsl1 hermes missing WSL /run/WSL or /mnt ACL confinement"
    && lib.assertMsg (
      wslEval.config.my.hermesWorker.wikiSync.enable
      && (wslEval.config.systemd.services ? "hermes-wiki-sync-hermes")
      && (wslEval.config.systemd.timers ? "hermes-wiki-sync-hermes")
      && lib.hasInfix "HERMES_WIKI_DIR=" wslEval.config.home-manager.users.hermes.home.sessionVariablesExtra
    ) "pp-wsl1 hermesWorker must enable filtered wikiSync service/timer and export HERMES_WIKI_DIR"
    && lib.assertMsg (builtins.any (p: (p.pname or p.name or "") == "hermes-kanban-mcp")
      ms1Eval.config.my.hermesCoordinator.extraPackages
    ) "pp-ms1 hermesCoordinator extraPackages must include hermes-kanban-mcp"
    && lib.assertMsg (
      wslEval.config.services.rex.loginServer.defaults."tailscale:tag:admin" == "pperanich"
      && wslEval.config.services.rex.loginServer.defaults."tailscale:tag:mobile" == "pperanich"
    ) "pp-wsl1 rex loginServer must default admin and mobile principals to pperanich"
    && lib.assertMsg (lib.all usesWait4Path [
      ms1Eval.config.launchd.daemons.caddy
      ms1Eval.config.launchd.daemons.hermes-agent
      ms1Eval.config.launchd.daemons.hermes-drain-reload
      ms1Eval.config.launchd.daemons.hermes-pf
      ms1Eval.config.launchd.daemons.gitea-runner-primer
      ms1Eval.config.launchd.daemons.gitea-runner-sccache-webdav
      ms1Eval.config.launchd.daemons."org.nix-community.home.launchd-primer.pperanich"
      ms1Eval.config.launchd.user.agents.colima
      darwinEnabledEval.config.launchd.daemons.caddy
      darwinEnabledEval.config.launchd.daemons.hermes-agent
      darwinEnabledEval.config.launchd.daemons.hermes-drain-reload
      darwinEnabledEval.config.launchd.daemons.hermes-pf
      darwinEnabledEval.config.launchd.daemons.gitea-runner-primer
      darwinEnabledEval.config.launchd.daemons.gitea-runner-sccache-webdav
    ]) "RunAtLoad Darwin launchd jobs must wrap /nix/store binaries with /bin/wait4path /nix/store"
    &&
      lib.assertMsg
        (
          darwinEnabledEval.config.users.users._gitea-runner.uid == 503
          && darwinEnabledEval.config.users.users._gitea-runner.isHidden == true
          && ms1Eval.config.my.giteaRunner.capacity == 2
          && ms1Eval.config.my.giteaRunner.sccacheWebdav.enable == true
          &&
            ms1Eval.config.my.giteaRunner.labels == [
              "macos-arm64:host"
              "macos-latest:host"
              "darwin:host"
            ]
        )
        "Darwin giteaRunner must isolate hidden UID 503 and pp-ms1 must keep capacity=2, macOS host labels, and sccacheWebdav"
    &&
      lib.assertMsg
        (
          ms1Eval.config.home-manager.users.pperanich.launchd.agents.atuin-daemon.domain == "user"
          && ms1Eval.config.home-manager.users.pperanich.launchd.agents.sops-nix.domain == "user"
          && lib.hasInfix ''launchctl print "gui/$primary_uid"'' ms1Eval.config.system.activationScripts.userLaunchd.text
          && lib.hasInfix ''launchctl asuser "$primary_uid" sudo --user=pperanich -- launchctl setenv'' ms1Eval.config.system.activationScripts.userLaunchd.text
        )
        "Darwin background agents must use user/$uid domain and userLaunchd must scope setenv and Aqua loads to primary_uid"
    && lib.assertMsg (
      ms1Eval.config.system.defaults.CustomSystemPreferences."/Library/Preferences/.GlobalPreferences".MultipleSessionEnabled
      == true
    ) "pp-ms1 hermesCoordinator guiUser must enable Fast User Switching (MultipleSessionEnabled)"
    && lib.assertMsg (
      ms1Eval.config.environment.etc ? "hermes/config.yaml"
      && !(
        ms1Eval.config.launchd.daemons.hermes-agent.serviceConfig.EnvironmentVariables ? HERMES_MANAGED
      )
    ) "pp-ms1 writableConfig must lock policy in /etc/hermes/config.yaml without HERMES_MANAGED"
    &&
      lib.assertMsg
        (
          lib.hasInfix "deferred reload while" ms1Eval.config.system.activationScripts.postActivation.text
          && lib.hasInfix ".reload-pending" ms1Eval.config.system.activationScripts.postActivation.text
          && lib.hasInfix ".gateway-reload-pending" ms1Eval.config.system.activationScripts.postActivation.text
          && lib.hasInfix "org.nixos.hermes-drain-reload" ms1Eval.config.system.activationScripts.postActivation.text
          && lib.hasInfix ".desired-rex-bin" ms1Eval.config.system.activationScripts.postActivation.text
          && !(lib.hasInfix "/nix/store/" (
            builtins.toJSON ms1Eval.config.launchd.daemons.hermes-agent.serviceConfig.EnvironmentVariables
          ))
          && !(lib.hasInfix "/nix/store/" (
            builtins.toJSON ms1Eval.config.launchd.daemons.hermes-agent.serviceConfig.ProgramArguments
          ))
          && !(lib.hasInfix "/nix/store/" (
            builtins.toJSON ms1Eval.config.launchd.daemons.hermes-drain-reload.serviceConfig.ProgramArguments
          ))
          && ms1Eval.config.launchd.daemons.hermes-drain-reload.serviceConfig.StartInterval == 300
          && ms1Eval.config.launchd.daemons.hermes-disk-sweep.serviceConfig.StartInterval == 1800
          && ms1Eval.config.launchd.daemons ? hermes-colima-prune
          &&
            builtins.length ms1Eval.config.launchd.daemons.gitea-runner-cache-prune.serviceConfig.StartCalendarInterval
            == 6
          && builtins.any (
            p: (p.pname or p.name or "") == "rustup"
          ) wslEval.config.my.hermesWorker.extraPackages
          && builtins.any (
            p: (p.pname or p.name or "") == "mise"
          ) wslEval.config.my.hermesWorker.extraPackages
        )
        "pp-ms1 hermes gateway/rex plists must stay hash-free with deferred background drain-and-reload and pp-wsl1 hermesWorker must include rustup and mise"
    &&
      lib.assertMsg
        (
          !(darwinEnabledEval.config.environment.etc ? "hermes/config.yaml")
          &&
            darwinEnabledEval.config.launchd.daemons.hermes-agent.serviceConfig.EnvironmentVariables.HERMES_MANAGED
            == "nix-darwin"
        )
        "darwin synthetic eval with writableConfig = false must keep HERMES_MANAGED and omit /etc/hermes/config.yaml";

  evalSummary = builtins.unsafeDiscardStringContext (
    builtins.toJSON {
      inherit assertionsPassed;
      routerToplevel = routerBackupEval.config.system.build.toplevel.drvPath;
      nasToplevel = nasBackupEval.config.system.build.toplevel.drvPath;
      wslToplevel = wslEval.config.system.build.toplevel.drvPath;
      ms1Toplevel = ms1Eval.config.system.build.toplevel.drvPath;
      darwinSyntheticToplevel = darwinEnabledEval.config.system.build.toplevel.drvPath;
    }
  );
in
{
  perSystem =
    { pkgs, ... }:
    {
      checks = {
        backup-module-eval =
          assert assertionsPassed;
          pkgs.runCommand "backup-module-eval"
            {
              passAsFile = [ "summary" ];
              summary = evalSummary;
            }
            ''
              cp "$summaryPath" "$out"
            '';

        hermes-drain-reload-test =
          pkgs.runCommand "hermes-drain-reload-test"
            {
              nativeBuildInputs = [ pkgs.python3 ];
            }
            ''
              PYTHONPATH=${../../pkgs/hermes-drain-reload} python3 -m unittest discover -s ${../../pkgs/hermes-drain-reload} -p 'test_*.py' -v
              touch "$out"
            '';

        gitea-runner-cache-prune-test =
          pkgs.runCommand "gitea-runner-cache-prune-test"
            {
              nativeBuildInputs = [ pkgs.python3 ];
            }
            ''
              PYTHONPATH=${../../pkgs/gitea-runner-cache-prune} python3 -m unittest discover -s ${../../pkgs/gitea-runner-cache-prune} -p 'test_*.py' -v
              touch "$out"
            '';

        git-pages-config-check =
          let
            toml =
              (pkgs.formats.toml { }).generate "git-pages.toml"
                routerBackupEval.config.system.services.git-pages.git-pages.settings;
          in
          pkgs.runCommand "git-pages-config-check" { } ''
            ${lib.getExe pkgs.git-pages} -print-config -config ${toml} >/dev/null
            touch "$out"
          '';

        sqlite-snapshot-test =
          pkgs.runCommand "sqlite-snapshot-test"
            {
              nativeBuildInputs = [
                (pkgs.callPackage ../../pkgs/sqlite-snapshot { })
                pkgs.sqlite
              ];
            }
            ''
              set -euo pipefail
              fail() { echo "FAIL: $*" >&2; exit 1; }
              cd "$(mktemp -d)"

              # The quote in the directory name exercises quoting of the VACUUM INTO target.
              snap="out'dir"
              src="$PWD/src.db"
              sqlite3 "$src" "CREATE TABLE t(v TEXT); INSERT INTO t VALUES('hello');"

              sqlite-snapshot --out-dir "$snap" app="$src"
              [ "$(sqlite3 "$snap/app.sqlite3" 'PRAGMA integrity_check')" = ok ] || fail "integrity_check after first run"
              [ "$(sqlite3 "$snap/app.sqlite3" 'SELECT v FROM t')" = hello ] || fail "row missing from snapshot"

              if sqlite-snapshot --out-dir missing-out missing="$PWD/nope.db" 2>err; then
                fail "missing source exited 0"
              fi
              grep -qF "expected SQLite database for 'missing' not found at $PWD/nope.db" err || fail "missing-source message: $(cat err)"
              [ ! -e missing-out/missing.sqlite3 ] || fail "output created for missing source"

              sqlite-snapshot --out-dir "$snap" app="$src" &
              bg=$!
              sqlite-snapshot --out-dir "$snap" app="$src" || fail "foreground concurrent run"
              wait "$bg" || fail "background concurrent run"
              [ "$(sqlite3 "$snap/app.sqlite3" 'PRAGMA integrity_check')" = ok ] || fail "integrity_check after concurrent runs"

              leftovers=$(find "$snap" missing-out -name '*.tmp')
              [ -z "$leftovers" ] || fail "temporary files left: $leftovers"

              touch "$out"
            '';
      }
      // lib.optionalAttrs pkgs.stdenv.hostPlatform.isDarwin {
        restic-gdrive-darwin-test =
          pkgs.runCommand "restic-gdrive-darwin-test"
            {
              nativeBuildInputs = [
                pkgs.restic-gdrive-darwin
                pkgs.sqlite
              ];
            }
            ''
              set -euo pipefail
              fail() { echo "FAIL: $*" >&2; exit 1; }
              work="$(mktemp -d)"
              cd "$work"

              printf 'secret-pass\n' > pass
              printf '[gdrive]\ntype = drive\n' > rclone.conf
              mkdir -p data
              sqlite3 data/state.db "CREATE TABLE k(v TEXT); INSERT INTO k VALUES('ok');"

              cat > mock-restic <<'EOF'
              #!/usr/bin/env bash
              printf '%s\n' "$*" >> "$MOCK_LOG"
              if [[ "$*" == *" cat config"* && "''${MOCK_FAIL_PROBE:-0}" == "1" ]]; then
                exit 10
              fi
              exit 0
              EOF
              chmod +x mock-restic

              export RESTIC_BIN="$work/mock-restic"
              export RESTIC_REPOSITORY="rclone:gdrive:restic-backups/test"
              export RESTIC_PASSWORD_FILE="$work/pass"
              export RCLONE_CONFIG="$work/rclone.conf"
              export RCLONE_SERVE_ARGS="serve restic --stdio"
              export RESTIC_CACHE_DIR="$work/cache"
              export STATUS_FILE="$work/status"
              export SQLITE_BACKUP_DIR="$work/sqlite-out"
              export SQLITE_SNAPSHOT_SPECS="hermes=$work/data/state.db"
              export BACKUP_PATHS="$work/sqlite-out"
              export BACKUP_EXCLUDES=".cache"
              export PRUNE_OPTS="--keep-daily 7"
              export CHECK_READ_DATA_SUBSET="2%"
              export NOTIFY_CONSOLE="0"

              # Case 1: failed probe with INITIALIZE=0 must never call restic init.
              export MOCK_LOG="$work/log1"
              export INITIALIZE="0"
              export MOCK_FAIL_PROBE="1"
              if restic-gdrive-backup 2>err1; then
                fail "expected non-zero exit on failed probe with INITIALIZE=0"
              fi
              if grep -q ' init' "$MOCK_LOG"; then
                fail "restic init was called despite INITIALIZE=0: $(cat "$MOCK_LOG")"
              fi
              grep -q 'exit_code=10' "$STATUS_FILE" || fail "expected exit_code=10 in status: $(cat "$STATUS_FILE")"

              # Case 2: healthy probe runs sqlite-snapshot -> backup -> unlock -> forget --prune -> check.
              export MOCK_LOG="$work/log2"
              export MOCK_FAIL_PROBE="0"
              restic-gdrive-backup
              [ "$(sqlite3 "$work/sqlite-out/hermes.sqlite3" 'PRAGMA integrity_check')" = ok ] || fail "sqlite snapshot invalid"
              grep -q ' cat config' "$MOCK_LOG" || fail "missing cat config probe"
              grep -q ' backup ' "$MOCK_LOG" || fail "missing backup command"
              grep -q ' unlock' "$MOCK_LOG" || fail "missing unlock command"
              grep -q ' forget --prune --keep-daily 7' "$MOCK_LOG" || fail "missing forget --prune command"
              grep -q ' check --read-data-subset=2%' "$MOCK_LOG" || fail "missing post-backup check"
              grep -q 'exit_code=0' "$STATUS_FILE" || fail "expected exit_code=0 in status"

              touch "$out"
            '';
      };
    };
}
