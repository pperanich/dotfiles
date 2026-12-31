{ inputs, ... }:
let
  # Upstream hermes-agent leaves pyproject.toml at 0.0.0 and expects Nix to pass the release tag.
  hermesVersion =
    lib:
    let
      lock = builtins.fromJSON (builtins.readFile (lib.my.relativeToRoot "flake.lock"));
      ref = lock.nodes.${lock.nodes.root.inputs.hermes-agent}.original.ref or "";
      m = builtins.match "v?([0-9]+\\.[0-9]+\\.[0-9]+.*)" ref;
    in
    if m != null then builtins.head m else "0.0.0";

  # Hide [Cronjob "..."] inbound prompts in profile chat UIs while preserving LLM history.
  withHiddenCronPrompts =
    lib: prev:
    let
      patchFile = lib.my.relativeToRoot "patches/hermes-hide-cron-prompts.patch";
    in
    prev.pyproject-nix
    // {
      build = prev.pyproject-nix.build // {
        packages = lib.mirrorFunctionArgs prev.pyproject-nix.build.packages (
          args:
          let
            baseScope = prev.pyproject-nix.build.packages args;
          in
          baseScope
          // {
            overrideScope =
              ext:
              (baseScope.overrideScope ext).overrideScope (
                _final: pyPrev:
                lib.optionalAttrs (pyPrev ? hermes-agent) {
                  hermes-agent = pyPrev.hermes-agent.overrideAttrs (old: {
                    patches = (old.patches or [ ]) ++ [ patchFile ];
                  });
                }
              );
          }
        );
      };
    };
in
{
  flake.modules = {
    nixos.hermesCoordinator =
      {
        config,
        lib,
        options,
        pkgs,
        ...
      }:
      let
        cfg = config.my.hermesCoordinator;
        service = config.services.hermes-agent;
        inherit (lib) mkOption types;
      in
      {
        imports = [ inputs.hermes-agent.nixosModules.default ];

        options.my.hermesCoordinator = {
          enable = lib.mkEnableOption "the Hermes coding coordinator";
          model = mkOption {
            type = types.str;
            description = "Model ID for the ChatGPT subscription.";
          };
          publicUrl = mkOption {
            type = types.strMatching "https://[^/ ]+";
            description = "Private HTTPS origin served by Caddy.";
          };
          username = mkOption {
            type = types.strMatching "[A-Za-z0-9._-]+";
            description = "Webapp login name.";
          };
          passwordHashSecret = mkOption {
            type = types.str;
            description = "SOPS key for the Hermes scrypt password verifier.";
          };
          signingKeySecret = mkOption {
            type = types.str;
            description = "SOPS key for signing Webapp sessions.";
          };
          workerEndpoint = mkOption {
            type = types.str;
            description = "Rex login-server address including the worker account.";
          };
        };

        config = lib.mkIf cfg.enable (
          {
            services.hermes-agent = {
              enable = true;
              package = inputs.hermes-agent.packages.${pkgs.stdenv.hostPlatform.system}.default.override (prev: {
                version = hermesVersion lib;
                pyproject-nix = withHiddenCronPrompts lib prev;
              });
              extraPackages = [ inputs.rex.packages.${pkgs.stdenv.hostPlatform.system}.rex ];
              workingDirectory = "${service.stateDir}/workspace";
              documents."AGENTS.md" = ''
                Use the terminal tool to run `rex --autostart=false -S ${cfg.workerEndpoint}` with a Rex subcommand.
                Run coding tasks in a dedicated worker pane in the requested checkout. Record the checkout,
                Rex session and block IDs with the task so you can reconnect before starting another worker.
                Report the tested revision and result to the originating chat.
                The worker has no push credentials: clone over HTTPS into ~/repos and report diffs instead of pushing.
              '';
              settings = {
                model = {
                  provider = "openai-codex";
                  default = cfg.model;
                };
                auth.adopt_external_logins = false;
                security.allow_lazy_installs = false;
                browser.auto_local_for_private_urls = false;
                webapp = {
                  enabled = true;
                  host = "127.0.0.1";
                  # OpenCloud holds most of 9100-9282 on the NAS, 9120 included.
                  port = 9480;
                  public_url = cfg.publicUrl;
                };
              };
            };
            users.users.${service.user}.packages = [ service.package ];

            sops.secrets.${cfg.passwordHashSecret} = { };
            sops.secrets.${cfg.signingKeySecret} = { };
            sops.templates."hermes-web.env" = {
              owner = "root";
              mode = "0400";
              restartUnits = [ "hermes-agent.service" ];
              content = ''
                HERMES_DASHBOARD_BASIC_AUTH_USERNAME=${cfg.username}
                HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH=${config.sops.placeholder.${cfg.passwordHashSecret}}
                HERMES_DASHBOARD_BASIC_AUTH_SECRET=${config.sops.placeholder.${cfg.signingKeySecret}}
              '';
            };
            systemd.services.hermes-agent = {
              # The upstream environmentFiles option copies its inputs into the backed-up Hermes home.
              serviceConfig.EnvironmentFile = config.sops.templates."hermes-web.env".path;
              restartTriggers = [ (pkgs.writeText "hermes-settings.json" (builtins.toJSON service.settings)) ];
              # The terminal tool runs as this user; hide NAS data (media, phone backups, other services' state).
              serviceConfig = {
                Environment = [ "HERMES_SUPERVISED_CHILD=1" ];
                InaccessiblePaths = [ "-/tank" ];
                TemporaryFileSystem = "/var/lib:ro";
                BindPaths = [ service.stateDir ];
                # Idle is about 300 MiB; a runaway session is killed here rather than by the NAS OOM killer.
                MemoryHigh = "768M";
                MemoryMax = "1G";
              };
            };
          }
          // lib.optionalAttrs (options ? my.backup.sqliteDatabases) {
            my.backup.sqliteDatabases.hermes = "${service.stateDir}/.hermes/state.db";
          }
        );
      };

    darwin.hermesCoordinator =
      {
        config,
        lib,
        modules,
        options,
        pkgs,
        ...
      }:
      let
        cfg = config.my.hermesCoordinator;
        inherit (lib) mkOption types;
        inherit (pkgs.stdenv.hostPlatform) system;

        # Upstream pins a Linux pnpm-deps FOD hash; bump on hermes-agent upgrades.
        baseHermesPkg = inputs.hermes-agent.packages.${system}.default;
        hermesPkg = baseHermesPkg.override (prev: {
          version = hermesVersion lib;
          pyproject-nix = withHiddenCronPrompts lib prev;
          extraPythonPackages = cfg.extraPythonPackages baseHermesPkg.passthru.python.pkgs;
          callPackage =
            fn: args:
            prev.callPackage fn (
              args
              // lib.optionalAttrs (baseNameOf (toString fn) == "lib.nix") {
                fetchPnpmDeps =
                  drvArgs:
                  (prev.callPackage ({ fetchPnpmDeps }: fetchPnpmDeps) { }) (
                    drvArgs
                    // {
                      hash = "sha256-6J+Tag4XzdXUjmBY8ygQQmidTLYntgLZbpq0AwRJzfI=";
                    }
                  );
              }
            );
        });
        codexPkg = inputs.llm-agents.packages.${system}.codex;
        rexPkg = inputs.rex.packages.${system}.rex;

        hermesHome = "${cfg.stateDir}/.hermes";
        workspaceDir = "${cfg.stateDir}/workspace";
        reposDir = "${cfg.stateDir}/repos";
        logDir = "${cfg.stateDir}/logs";
        launchAgentsDir = "${cfg.stateDir}/Library/LaunchAgents";
        colimaSharedDir = "${cfg.stateDir}/colima-shared";
        colimaConfigDir = "${cfg.stateDir}/.config/colima/${cfg.colima.profile}";
        colimaSocket = "${cfg.stateDir}/.colima/${cfg.colima.profile}/docker.sock";

        colimaPackages = lib.optionals cfg.colima.enable [
          pkgs.colima
          pkgs.docker-client
          pkgs.docker-compose
          pkgs.docker-credential-helpers
        ];

        baseBinPkgs = [
          hermesPkg
        ]
        ++ lib.optionals (!cfg.homeManager.enable) [
          codexPkg
          rexPkg
          pkgs.git
          pkgs.ripgrep
          pkgs.bash
          pkgs.coreutils
        ]
        ++ lib.optional cfg.gitea.enable pkgs.tea
        ++ lib.optional cfg.github.enable githubGhWrapper
        ++ lib.optional cfg.qmd.enable cfg.qmd.package
        ++ colimaPackages
        ++ cfg.extraPackages;

        runtimePath =
          lib.makeBinPath baseBinPkgs
          + lib.optionalString cfg.homeManager.enable ":/etc/profiles/per-user/${cfg.user}/bin"
          + lib.optionalString (cfg.extraPathDirs != [ ]) (":" + lib.concatStringsSep ":" cfg.extraPathDirs)
          + ":/run/current-system/sw/bin:/nix/var/nix/profiles/default/bin:/usr/bin:/bin:/usr/sbin:/sbin";

        # Hash-free PATH and env for long-lived Rex/Colima LaunchAgents so routine deploys do not bootout live workers.
        stableRuntimePath =
          lib.optionalString cfg.homeManager.enable "/etc/profiles/per-user/${cfg.user}/bin:"
          + lib.optionalString (cfg.extraPathDirs != [ ]) (lib.concatStringsSep ":" cfg.extraPathDirs + ":")
          + "/run/current-system/sw/bin:/nix/var/nix/profiles/default/bin:/usr/bin:/bin:/usr/sbin:/sbin";

        forge = lib.my.forgeLogin {
          inherit config lib pkgs;
          module = "hermesCoordinator";
          scriptPrefix = "hermes";
        };
        inherit (forge) giteaTokenPath githubEnvVars githubGhWrapper;
        giteaCriticTokenPath =
          if cfg.gitea.enable && cfg.gitea.criticTokenSecret != null then
            config.sops.secrets.${cfg.gitea.criticTokenSecret}.path
          else
            null;
        teaConfigPath = config.sops.templates."hermes-tea-config.yml".path;

        coreStableEnv = {
          HOME = cfg.stateDir;
          USER = cfg.user;
          LOGNAME = cfg.user;
          HERMES_HOME = hermesHome;
          SHELL =
            if cfg.homeManager.enable then "/run/current-system/sw/bin/zsh" else "${pkgs.bash}/bin/bash";
        }
        // lib.optionalAttrs (cfg.androidSdkDir != null) {
          ANDROID_HOME = cfg.androidSdkDir;
          ANDROID_SDK_ROOT = cfg.androidSdkDir;
          ANDROID_USER_HOME = "${cfg.stateDir}/.android";
        }
        // lib.optionalAttrs cfg.colima.enable {
          COLIMA_PROFILE = cfg.colima.profile;
          DOCKER_HOST = "unix://${colimaSocket}";
        }
        // lib.optionalAttrs cfg.gitea.enable {
          HERMES_GITEA_URL = cfg.gitea.baseUrl;
          HERMES_GITEA_TOKEN_FILE = giteaTokenPath;
        }
        // lib.optionalAttrs (giteaCriticTokenPath != null) {
          HERMES_GITEA_CRITIC_TOKEN_FILE = giteaCriticTokenPath;
        }
        // lib.optionalAttrs cfg.github.enable githubEnvVars;

        sharedEnv = cfg.extraEnv // coreStableEnv // { PATH = runtimePath; };
        stableAgentEnv =
          if cfg.homeManager.enable then coreStableEnv // { PATH = stableRuntimePath; } else sharedEnv;

        managedPolicyAttrs = {
          auth.adopt_external_logins = false;
          security.allow_lazy_installs = false;
          browser.auto_local_for_private_urls = false;
          plugins.auto_apply = false;
          webapp = {
            enabled = true;
            host = "127.0.0.1";
            inherit (cfg) port;
            public_url = cfg.publicUrl;
          };
        }
        // lib.optionalAttrs cfg.webhook.enable {
          platforms.webhook = {
            enabled = true;
            extra = {
              inherit (cfg.webhook) host port;
              rate_limit = cfg.webhook.rateLimit;
            };
          };
        };

        hermesSeedAttrs = {
          model = {
            provider = "openai-codex";
            default = cfg.model;
          };
          terminal.cwd = workspaceDir;
        }
        // lib.optionalAttrs (cfg.plugins != { }) {
          plugins.enabled = lib.attrNames cfg.plugins;
        };

        hermesConfig = (pkgs.formats.yaml { }).generate "hermes-config.yaml" (
          lib.recursiveUpdate hermesSeedAttrs managedPolicyAttrs
        );
        managedPolicyConfig =
          (pkgs.formats.yaml { }).generate "hermes-managed-config.yaml"
            managedPolicyAttrs;
        hermesSeedConfig = (pkgs.formats.yaml { }).generate "hermes-seed-config.yaml" hermesSeedAttrs;

        localToolsHint =
          if cfg.homeManager.enable then
            "`codex`, `claude`, `agy`, `opencode`, `pi`, `nvim`, `git`, and `ripgrep` are installed locally"
          else
            "`codex`, `git`, and `ripgrep` are installed locally";

        agentsMd = pkgs.writeText "hermes-AGENTS.md" (
          (
            if cfg.rex.enable then
              ''
                For macOS, Apple Silicon, or general coding tasks, use the terminal tool to run
                `rex --autostart=false` in a dedicated local worker pane in ~/repos (${localToolsHint}).
              ''
            else
              ''
                For macOS, Apple Silicon, or general coding tasks, work locally in ~/repos.
                ${localToolsHint}.
              ''
          )
          + lib.optionalString (cfg.workerEndpoint != null) ''
            For Linux, NixOS, Docker, or KVM tasks, use the terminal tool to run
            `rex --autostart=false -S ${cfg.workerEndpoint}` in a dedicated remote worker pane in ~/repos.
          ''
          + ''
            Record the checkout, Rex session, and block IDs with the task so you can reconnect
            before starting another worker.
            Report the tested revision and result to the originating chat.
            On PATH, `date` is GNU/uutils `date` (`date -d ...`; call `/bin/date -j ...` if BSD flags are needed).
            Unattended cron and `-q` turns block inline `-e`/`-c` scripts (`python3 -c`, `sh -c`); use `jq`, dedicated tools (`fleet_gitea_read`), or file scripts instead.
          ''
          + (
            if cfg.extraAgentsMd != "" then
              cfg.extraAgentsMd
            else
              ''
                Neither this host nor the remote worker has push credentials: clone over HTTPS into
                ~/repos and report diffs instead of pushing.
              ''
          )
        );

        rexServerArgs = [
          "server"
          "run"
          "--state-dir"
          "${cfg.stateDir}/.local/state/rex"
          "--log-level"
          cfg.rex.logLevel
        ]
        ++ lib.optionals (cfg.rex.logMaxSize != null) [
          "--log-max-size"
          cfg.rex.logMaxSize
        ]
        ++ lib.optionals (cfg.rex.tailnetPort != null) [
          "--extra-listen"
          "tailnet://:${toString cfg.rex.tailnetPort}"
          "--tailnet-allow-identified"
          "--tailscaled-socket"
          "/var/run/tailscaled.socket"
        ];

        hermesLogTrim = pkgs.writeShellScript "hermes-log-trim" ''
          set -euo pipefail
          exec ${pkgs.python3}/bin/python3 - ${lib.escapeShellArg logDir} ${toString cfg.logMaxMiB} <<'PYEOF'
          import os, pathlib, sys, tempfile
          log_dir = pathlib.Path(sys.argv[1])
          max_bytes = int(sys.argv[2]) * 1024 * 1024
          tail_bytes = 2 * 1024 * 1024
          for p in sorted(log_dir.glob("*.log")):
              if p.is_symlink() or not p.is_file():
                  continue
              size = p.stat().st_size
              if size <= max_bytes:
                  continue
              with open(p, "rb") as rf:
                  rf.seek(max(0, size - tail_bytes))
                  tail = rf.read()
              fd, tmp = tempfile.mkstemp(dir=log_dir, prefix=f".{p.name}.")
              try:
                  with os.fdopen(fd, "wb") as wf:
                      wf.write(tail)
                  os.chmod(tmp, 0o644)
                  os.replace(tmp, f"{p}.1")
              finally:
                  if os.path.exists(tmp):
                      os.unlink(tmp)
              with open(p, "r+b") as wf:
                  wf.truncate(0)
          PYEOF
        '';

        rexBin =
          if cfg.homeManager.enable then
            "/etc/profiles/per-user/${cfg.user}/bin/rex"
          else
            "${rexPkg}/bin/rex";
        tailscaleBin =
          if cfg.homeManager.enable then
            "/run/current-system/sw/bin/tailscale"
          else
            "${pkgs.tailscale}/bin/tailscale";
        colimaBin =
          if cfg.homeManager.enable then
            "/etc/profiles/per-user/${cfg.user}/bin/colima"
          else
            "${pkgs.colima}/bin/colima";
        rexStateDir = "${cfg.stateDir}/.local/state/rex";
        rexReloadPendingFile = "${rexStateDir}/.reload-pending";
        rexActiveBinFile = "${rexStateDir}/.active-rex-bin";
        rexDesiredBinFile = "${rexStateDir}/.desired-rex-bin";
        gatewayActiveHashFile = "${hermesHome}/.gateway-active-hash";
        gatewayDesiredHashFile = "${hermesHome}/.gateway-desired-hash";
        gatewayReloadPendingFile = "${hermesHome}/.gateway-reload-pending";
        drainReloadBin = lib.getExe pkgs.hermes-drain-reload;

        hermesRexLaunch = pkgs.writeShellScript "hermes-rex-launch" (
          ''
            set -euo pipefail
          ''
          + lib.optionalString (cfg.rex.tailnetPort != null) ''
            [ -S /var/run/tailscaled.socket ] || exit 1
            ${lib.escapeShellArg tailscaleBin} ip -4 >/dev/null 2>&1 || exit 1
          ''
          + ''
            if _rex_real=$(${pkgs.coreutils}/bin/realpath ${lib.escapeShellArg rexBin} 2>/dev/null); then
              printf '%s\n' "$_rex_real" > ${lib.escapeShellArg rexActiveBinFile}.tmp.$$
              /bin/mv -f ${lib.escapeShellArg rexActiveBinFile}.tmp.$$ ${lib.escapeShellArg rexActiveBinFile}
            fi
            exec ${lib.escapeShellArg rexBin} ${lib.escapeShellArgs rexServerArgs}
          ''
        );

        colimaYaml = (pkgs.formats.yaml { }).generate "hermes-colima.yaml" {
          cpu = cfg.colima.cpus;
          memory = cfg.colima.memory;
          disk = cfg.colima.disk;
          arch = "aarch64";
          runtime = "docker";
          autoActivate = true;
          # User-mode gvproxy originates outbound sockets from cfg.uid so pf confines containers too.
          network = {
            address = false;
            hostAddresses = false;
          };
          forwardAgent = false;
          vmType = "vz";
          mountType = "virtiofs";
          sshConfig = false;
          mounts = [
            {
              location = colimaSharedDir;
              writable = true;
            }
            {
              location = reposDir;
              writable = true;
            }
          ];
        };

        hermesColimaLaunch = pkgs.writeShellScript "hermes-colima-launch" ''
          set -euo pipefail
          [ -f ${lib.escapeShellArg "${colimaConfigDir}/colima.yaml"} ] || exit 1
          exec ${lib.escapeShellArg colimaBin} start --profile ${lib.escapeShellArg cfg.colima.profile} --foreground --save-config=false --ssh-config=false
        '';

        hermesColimaPrune = pkgs.writeShellScript "hermes-colima-prune" ''
          set -euo pipefail
          [ -S ${lib.escapeShellArg colimaSocket} ] || exit 0
          export DOCKER_HOST=${lib.escapeShellArg "unix://${colimaSocket}"}
          ${pkgs.docker-client}/bin/docker info >/dev/null 2>&1 || exit 0
          ${pkgs.docker-client}/bin/docker system prune -af --filter "until=${toString cfg.diskSweep.colimaPrune.maxAgeHours}h"
          ${pkgs.docker-client}/bin/docker builder prune -af --filter "until=${toString cfg.diskSweep.colimaPrune.maxAgeHours}h"
        '';

        mkPlist = name: attrs: pkgs.writeText name (lib.generators.toPlist { escape = true; } attrs);

        wait4pathArgs = bin: [
          "/bin/sh"
          "-c"
          "/bin/wait4path /nix/store && exec ${lib.escapeShellArg (toString bin)}"
        ];

        rexAgentPlist = mkPlist "org.nixos.hermes-rex.plist" {
          Label = "org.nixos.hermes-rex";
          LimitLoadToSessionType = "Aqua";
          ProgramArguments = wait4pathArgs "/etc/hermes/launch-rex";
          WorkingDirectory = reposDir;
          RunAtLoad = true;
          KeepAlive = true;
          ThrottleInterval = 5;
          ProcessType = "Standard";
          Nice = 5;
          StandardOutPath = "${logDir}/rex.stdout.log";
          StandardErrorPath = "${logDir}/rex.stderr.log";
          EnvironmentVariables = stableAgentEnv;
        };

        lockAgentPlist = mkPlist "org.nixos.hermes-screen-lock.plist" {
          Label = "org.nixos.hermes-screen-lock";
          LimitLoadToSessionType = "Aqua";
          ProgramArguments = wait4pathArgs (lib.getExe pkgs.macos-lock-screen);
          RunAtLoad = true;
          KeepAlive = false;
          StandardErrorPath = "${logDir}/screen-lock.stderr.log";
        };

        colimaAgentPlist = mkPlist "org.nixos.hermes-colima.plist" {
          Label = "org.nixos.hermes-colima";
          LimitLoadToSessionType = "Aqua";
          ProgramArguments = wait4pathArgs "/etc/hermes/launch-colima";
          WorkingDirectory = cfg.stateDir;
          RunAtLoad = true;
          KeepAlive.SuccessfulExit = false;
          ThrottleInterval = 30;
          StandardOutPath = "${logDir}/colima.stdout.log";
          StandardErrorPath = "${logDir}/colima.stderr.log";
          EnvironmentVariables = stableAgentEnv;
        };

        honchoEnvPath = config.sops.templates."hermes-honcho.env".path;

        qmdCollectionsJson = pkgs.writeText "hermes-qmd-collections.json" (
          builtins.toJSON cfg.qmd.collections
        );

        qmdLaunch = pkgs.writeShellScript "hermes-qmd-launch" ''
          set -euo pipefail
          exec ${cfg.qmd.package}/bin/qmd mcp --http --host 127.0.0.1 --port ${toString cfg.qmd.port}
        '';

        qmdRefresh = pkgs.writeShellScript "hermes-qmd-refresh" ''
          set -euo pipefail
          qmd_bin=${lib.escapeShellArg "${cfg.qmd.package}/bin/qmd"}
          any_dir=0
          while IFS=$'\t' read -r name path ctx; do
            [ -d "$path" ] || continue
            any_dir=1
            "$qmd_bin" collection show "$name" >/dev/null 2>&1 || "$qmd_bin" collection add "$path" --name "$name"
            if [ -n "$ctx" ]; then
              "$qmd_bin" context add "qmd://$name" "$ctx" >/dev/null 2>&1 || true
            fi
          done < <(${pkgs.jq}/bin/jq -r '.[] | [.name, .path, .context] | @tsv' ${qmdCollectionsJson})
          if [ "$any_dir" -eq 1 ]; then
            "$qmd_bin" update
            "$qmd_bin" embed
          fi
        '';

        shellProfile = pkgs.writeText "hermes-profile" (
          ''
            export HOME=${lib.escapeShellArg cfg.stateDir}
            export HERMES_HOME=${lib.escapeShellArg hermesHome}
            export PATH=${lib.escapeShellArg runtimePath}
          ''
          + lib.optionalString (cfg.androidSdkDir != null) ''
            export ANDROID_HOME=${lib.escapeShellArg cfg.androidSdkDir}
            export ANDROID_SDK_ROOT=${lib.escapeShellArg cfg.androidSdkDir}
            export ANDROID_USER_HOME=${lib.escapeShellArg "${cfg.stateDir}/.android"}
          ''
          + lib.optionalString cfg.colima.enable ''
            export COLIMA_PROFILE=${lib.escapeShellArg cfg.colima.profile}
            export DOCKER_HOST=${lib.escapeShellArg "unix://${colimaSocket}"}
          ''
          + lib.optionalString cfg.gitea.enable ''
            export HERMES_GITEA_URL=${lib.escapeShellArg cfg.gitea.baseUrl}
            export HERMES_GITEA_TOKEN_FILE=${lib.escapeShellArg giteaTokenPath}
          ''
          + lib.optionalString (giteaCriticTokenPath != null) ''
            export HERMES_GITEA_CRITIC_TOKEN_FILE=${lib.escapeShellArg giteaCriticTokenPath}
          ''
          + lib.optionalString cfg.github.enable (
            lib.concatStrings (lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}\n") githubEnvVars)
          )
          + lib.optionalString cfg.honcho.enable ''
            if [ -r ${lib.escapeShellArg honchoEnvPath} ]; then
              while IFS='=' read -r _k _v || [ -n "$_k" ]; do
                case "$_k" in "" | \#*) continue ;; esac
                export "$_k=$_v"
              done < ${lib.escapeShellArg honchoEnvPath}
              unset _k _v
            fi
          ''
          + ''
            if command -v mise >/dev/null 2>&1; then
              eval "$(mise activate bash)"
            fi
          ''
          + lib.concatStringsSep "\n" (
            lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}") cfg.extraEnv
          )
        );

        gitConfig = pkgs.writeText "hermes-gitconfig" (
          ''
            [user]
              name = ${cfg.gitUserName}
              email = ${cfg.gitUserEmail}
            [init]
              defaultBranch = main
            [core]
              hooksPath = ${pkgs.emptyDirectory}
          ''
          + forge.gitConfig
        );

        envArgs = lib.concatLists (lib.mapAttrsToList (k: v: [ "${k}=${v}" ]) sharedEnv);

        # Referenced through /etc/hermes/launch-gateway so ai.hermes.gateway.plist stays hash-free.
        hermesLaunch = pkgs.writeShellScript "hermes-coordinator-launch" (
          ''
            set -euo pipefail
            # config=${
              if cfg.writableConfig then managedPolicyConfig else hermesConfig
            } agents=${agentsMd} gitconfig=${gitConfig} plugins=${lib.concatStringsSep "," (map toString (lib.attrValues cfg.plugins))}
            ${lib.concatMapStringsSep "\n" (e: "export ${lib.escapeShellArg e}") envArgs}
            env_file=${lib.escapeShellArg config.sops.templates."hermes-web.env".path}
            [ -r "$env_file" ] || exit 1
            # Read KEY=VALUE literally so `$` in scrypt password hashes is not shell-expanded.
            while IFS='=' read -r k v || [ -n "$k" ]; do
              case "$k" in "" | \#*) continue ;; esac
              export "$k=$v"
            done < "$env_file"
          ''
          + lib.optionalString cfg.honcho.enable ''
            honcho_env=${lib.escapeShellArg honchoEnvPath}
            [ -r "$honcho_env" ] || exit 1
            while IFS='=' read -r k v || [ -n "$k" ]; do
              case "$k" in "" | \#*) continue ;; esac
              export "$k=$v"
            done < "$honcho_env"
          ''
          + ''
            _launch_real=$(${pkgs.coreutils}/bin/realpath "$0")
            _active_hash=$(
              {
                printf 'launch=%s\n' "$_launch_real"
                [ -r "$env_file" ] && /usr/bin/shasum -a 256 "$env_file"
                ${lib.optionalString cfg.honcho.enable ''[ -r "$honcho_env" ] && /usr/bin/shasum -a 256 "$honcho_env"''}
              } | /usr/bin/shasum -a 256 | /usr/bin/awk '{print $1}'
            )
            printf '%s\n' "$_active_hash" > ${lib.escapeShellArg gatewayActiveHashFile}.tmp.$$
            /bin/chmod 0600 ${lib.escapeShellArg gatewayActiveHashFile}.tmp.$$
            /bin/mv -f ${lib.escapeShellArg gatewayActiveHashFile}.tmp.$$ ${lib.escapeShellArg gatewayActiveHashFile}
            exec ${hermesPkg}/bin/hermes gateway run --replace --external-supervisor
          ''
        );

        drainReloadArgs = [
          "drain-and-reload"
          "--hermes-home"
          hermesHome
          "--gateway-label"
          "ai.hermes.gateway"
          "--user"
          cfg.user
          "--uid"
          (toString cfg.uid)
          "--gid"
          (toString cfg.gid)
        ]
        ++ lib.optionals (cfg.rex.enable && cfg.guiUser) [
          "--rex-state-dir"
          rexStateDir
          "--rex-plist"
          "${launchAgentsDir}/org.nixos.hermes-rex.plist"
          "--rex-bin"
          rexBin
          "--rex-label"
          "org.nixos.hermes-rex"
        ];

        hermesDrainReloadLaunch = pkgs.writeShellScript "hermes-drain-reload-launch" ''
          set -euo pipefail
          exec ${lib.escapeShellArg drainReloadBin} ${lib.escapeShellArgs drainReloadArgs}
        '';

        upgradeStatusArgs = [
          "status"
          "--hermes-home"
          hermesHome
        ]
        ++ lib.optionals cfg.rex.enable [
          "--rex-state-dir"
          rexStateDir
          "--rex-bin"
          rexBin
        ];

        hermesCtlExec = pkgs.writeShellScript "hermes-ctl-exec" ''
          set -euo pipefail
          if [ "$#" -eq 0 ]; then
            echo "usage: hermes-ctl <gui-status | upgrade-status | drain-kanban | resume-kanban | gateway-reload [--force] | rex-reload [--force] | command [args...]>" >&2
            exit 2
          fi
          if [ "$1" = "gui-status" ]; then
            echo "UID ${toString cfg.uid} Aqua session:"
            /bin/launchctl print gui/${toString cfg.uid} >/dev/null 2>&1 && echo "  gui/${toString cfg.uid}: active" || echo "  gui/${toString cfg.uid}: INACTIVE"
            /bin/launchctl print gui/${toString cfg.uid}/org.nixos.hermes-rex >/dev/null 2>&1 && echo "  org.nixos.hermes-rex: loaded" || echo "  org.nixos.hermes-rex: NOT loaded"
            [ -f ${lib.escapeShellArg gatewayReloadPendingFile} ] && echo "  ai.hermes.gateway: RELOAD PENDING (draining in background; force with 'sudo hermes-ctl gateway-reload --force')" || true
            [ -f ${lib.escapeShellArg rexReloadPendingFile} ] && echo "  org.nixos.hermes-rex: RELOAD PENDING (draining in background; force with 'sudo hermes-ctl rex-reload --force')" || true
            /usr/bin/xcode-select -p 2>/dev/null | sed 's/^/  xcode-select: /' || echo "  xcode-select: unset"
            ${lib.optionalString (cfg.androidSdkDir != null) ''
              [ -d ${lib.escapeShellArg cfg.androidSdkDir} ] && echo "  ANDROID_HOME: ${cfg.androidSdkDir} (present)" || echo "  ANDROID_HOME: ${cfg.androidSdkDir} (missing)"
            ''}
            ${lib.optionalString cfg.colima.enable ''
              /bin/launchctl print gui/${toString cfg.uid}/org.nixos.hermes-colima >/dev/null 2>&1 && echo "  org.nixos.hermes-colima: loaded" || echo "  org.nixos.hermes-colima: NOT loaded"
              [ -S ${lib.escapeShellArg colimaSocket} ] && echo "  colima socket: ready" || echo "  colima socket: not listening"
            ''}
            ${lib.optionalString cfg.qmd.enable ''
              /bin/launchctl print system/org.nixos.hermes-qmd >/dev/null 2>&1 && echo "  org.nixos.hermes-qmd: loaded" || echo "  org.nixos.hermes-qmd: NOT loaded"
            ''}
            exit 0
          fi
          if [ "$1" = "upgrade-status" ]; then
            exec ${lib.escapeShellArg drainReloadBin} ${lib.escapeShellArgs upgradeStatusArgs}
          fi
          if [ "$1" = "drain-kanban" ] || [ "$1" = "resume-kanban" ]; then
            exec ${lib.escapeShellArg drainReloadBin} "$1" --hermes-home ${lib.escapeShellArg hermesHome}
          fi
          ${lib.concatMapStringsSep "\n" (e: "export ${lib.escapeShellArg e}") envArgs}
          ${lib.optionalString cfg.honcho.enable ''
            if [ -r ${lib.escapeShellArg honchoEnvPath} ]; then
              while IFS='=' read -r _k _v || [ -n "$_k" ]; do
                case "$_k" in "" | \#*) continue ;; esac
                export "$_k=$_v"
              done < ${lib.escapeShellArg honchoEnvPath}
              unset _k _v
            fi
          ''}
          cd ${lib.escapeShellArg workspaceDir}
          exec "$@"
        '';

        hermesCtl = pkgs.writeShellScriptBin "hermes-ctl" ''
          set -euo pipefail
          if [ "''${1:-}" = "gateway-reload" ]; then
            force=0
            [ "''${2:-}" = "--force" ] && force=1
            if [ "$(/usr/bin/id -u)" -ne 0 ]; then
              echo "hermes-ctl gateway-reload requires root to reload system/ai.hermes.gateway; run: sudo hermes-ctl gateway-reload" >&2
              exit 1
            fi
            if [ "$force" -ne 1 ]; then
              running=$(${lib.escapeShellArg drainReloadBin} running-kanban-count --hermes-home ${lib.escapeShellArg hermesHome} 2>/dev/null || echo "-1")
              if [ "$running" != "0" ]; then
                echo "hermes-gateway: refusing reload while $running Kanban task(s) are running (pass --force to override)." >&2
                exit 1
              fi
            fi
            /bin/launchctl kickstart -k system/ai.hermes.gateway
            if [ -f ${lib.escapeShellArg gatewayDesiredHashFile} ]; then
              /bin/cp ${lib.escapeShellArg gatewayDesiredHashFile} ${lib.escapeShellArg gatewayActiveHashFile}
              /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg gatewayActiveHashFile}
              /bin/chmod 0600 ${lib.escapeShellArg gatewayActiveHashFile}
            fi
            /bin/rm -f ${lib.escapeShellArg gatewayReloadPendingFile}
            echo "hermes-gateway: reloaded system/ai.hermes.gateway"
            exit 0
          fi
          if [ "''${1:-}" = "rex-reload" ]; then
            force=0
            [ "''${2:-}" = "--force" ] && force=1
            if [ "$(/usr/bin/id -u)" -ne 0 ]; then
              echo "hermes-ctl rex-reload requires root to reload gui/${toString cfg.uid}/org.nixos.hermes-rex; run: sudo hermes-ctl rex-reload" >&2
              exit 1
            fi
            if [ "$force" -ne 1 ]; then
              active=$(/usr/bin/sudo -Hu ${lib.escapeShellArg cfg.user} ${lib.escapeShellArg rexBin} --autostart=false ls --json 2>/dev/null \
                | ${pkgs.jq}/bin/jq '[.sessions[]? | select((.label // "") != "hermes-cli")] | length' 2>/dev/null || echo "-1")
              if [ "$active" != "0" ]; then
                echo "hermes-rex: refusing reload while $active active Rex worker session(s) exist (pass --force to override)." >&2
                exit 1
              fi
            fi
            dst=${lib.escapeShellArg "${launchAgentsDir}/org.nixos.hermes-rex.plist"}
            if /bin/launchctl print gui/${toString cfg.uid}/org.nixos.hermes-rex >/dev/null 2>&1; then
              /bin/launchctl bootout gui/${toString cfg.uid}/org.nixos.hermes-rex >/dev/null 2>&1 || true
              for _ in $(/usr/bin/seq 1 40); do
                /bin/launchctl print gui/${toString cfg.uid}/org.nixos.hermes-rex >/dev/null 2>&1 || break
                /bin/sleep 0.5
              done
            fi
            /bin/launchctl bootstrap gui/${toString cfg.uid} "$dst"
            if [ -f ${lib.escapeShellArg rexDesiredBinFile} ]; then
              /bin/cp ${lib.escapeShellArg rexDesiredBinFile} ${lib.escapeShellArg rexActiveBinFile}
              /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg rexActiveBinFile}
            fi
            /bin/rm -f ${lib.escapeShellArg rexReloadPendingFile}
            echo "hermes-rex: reloaded gui/${toString cfg.uid}/org.nixos.hermes-rex"
            exit 0
          fi
          if [ "$(/usr/bin/id -u)" -eq ${toString cfg.uid} ]; then
            exec ${hermesCtlExec} "$@"
          fi
          cd /
          exec /usr/bin/sudo -Hu ${lib.escapeShellArg cfg.user} ${hermesCtlExec} "$@"
        '';

        pfAnchorName = "org.homelab.hermes-egress";
        pfAnchorPath = "/etc/pf.anchors/${pfAnchorName}";
        pfFamily = addr: if lib.hasInfix ":" addr then "inet6" else "inet";

        pfRules = ''
          # Outbound confinement for the isolated Hermes coordinator user.
          table <hermes_private4> const { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10 }
          table <hermes_private6> const { fc00::/7, fe80::/10, fd7a:115c:a1e0::/48 }

          ${lib.optionalString (cfg.rex.enable && cfg.rex.tailnetPort != null) ''
            pass in quick inet proto tcp from 100.64.0.0/10 to 100.64.0.0/10 port ${toString cfg.rex.tailnetPort} keep state
            pass in quick inet6 proto tcp from fd7a:115c:a1e0::/48 to fd7a:115c:a1e0::/48 port ${toString cfg.rex.tailnetPort} keep state
          ''}
          ${lib.concatMapStringsSep "\n" (
            addr:
            "pass out quick ${pfFamily addr} proto { udp, tcp } to ${addr} port 53 user ${toString cfg.uid}"
          ) cfg.pf.allowedDnsServers}
          ${lib.concatMapStringsSep "\n" (
            ep:
            "pass out quick ${pfFamily ep.address} proto tcp to ${ep.address} port ${toString ep.port} user ${toString cfg.uid}"
          ) cfg.pf.allowedTcpEndpoints}

          block return out quick inet to <hermes_private4> user ${toString cfg.uid}
          block return out quick inet6 to <hermes_private6> user ${toString cfg.uid}
        '';

        pfLoadScript = pkgs.writeShellScript "hermes-pf-load" ''
          set -euo pipefail
          # rules=${pkgs.writeText "hermes-pf-rules" pfRules}
          anchor=${lib.escapeShellArg pfAnchorName}
          anchor_file=${lib.escapeShellArg pfAnchorPath}
          if ! /usr/bin/grep -Fq "anchor \"$anchor\"" /etc/pf.conf; then
            printf '\nanchor "%s"\nload anchor "%s" from "%s"\n' "$anchor" "$anchor" "$anchor_file" >> /etc/pf.conf
            /sbin/pfctl -f /etc/pf.conf
          else
            /sbin/pfctl -a "$anchor" -f "$anchor_file"
          fi
          if [ ! -f /var/run/hermes-pf.enabled ] && /sbin/pfctl -E >/dev/null 2>&1; then
            : > /var/run/hermes-pf.enabled
          fi
        '';

        installAndReloadAgent = label: srcPlist: reload: deferWhenRexBusy: ''
          dst=${lib.escapeShellArg "${launchAgentsDir}/${label}.plist"}
          changed=0
          if [ ! -f "$dst" ] || ! /usr/bin/cmp -s ${srcPlist} "$dst"; then
            /usr/bin/install -m 0644 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
              ${srcPlist} "$dst"
            changed=1
          fi
          ${lib.optionalString deferWhenRexBusy ''
            desired_rex=${lib.escapeShellArg "${rexPkg}/bin/rex"}
            printf '%s\n' "$desired_rex" > ${lib.escapeShellArg rexDesiredBinFile}
            /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg rexDesiredBinFile}
            active_rex=$(/bin/cat ${lib.escapeShellArg rexActiveBinFile} 2>/dev/null || true)
            if [ -n "$active_rex" ] && [ "$active_rex" != "$desired_rex" ]; then
              changed=1
            fi
          ''}
          ${lib.optionalString reload ''
            if /bin/launchctl print gui/${toString cfg.uid} >/dev/null 2>&1; then
              loaded=0
              /bin/launchctl print gui/${toString cfg.uid}/${label} >/dev/null 2>&1 && loaded=1 || true
              if [ "$changed" -eq 1 ] || [ "$loaded" -eq 0 ]; then
                defer_reload=0
                ${lib.optionalString deferWhenRexBusy ''
                  if [ "$loaded" -eq 1 ]; then
                    active_sessions=$(/usr/bin/sudo -Hu ${lib.escapeShellArg cfg.user} ${lib.escapeShellArg rexBin} --autostart=false ls --json 2>/dev/null \
                      | ${pkgs.jq}/bin/jq '[.sessions[]? | select((.label // "") != "hermes-cli")] | length' 2>/dev/null || echo "-1")
                    if [ "$active_sessions" != "0" ]; then
                      defer_reload=1
                      /usr/bin/touch ${lib.escapeShellArg rexReloadPendingFile}
                      /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg rexReloadPendingFile}
                      echo "hermes-rex: updated plist/binary on disk; deferred reload while $active_sessions active Rex session(s) are running; background drain queued (org.nixos.hermes-drain-reload)." >&2
                      /bin/launchctl kickstart system/org.nixos.hermes-drain-reload >/dev/null 2>&1 || true
                    fi
                  fi
                ''}
                if [ "$defer_reload" -eq 0 ]; then
                  if [ "$loaded" -eq 1 ]; then
                    /bin/launchctl bootout gui/${toString cfg.uid}/${label} >/dev/null 2>&1 || true
                    for _ in $(/usr/bin/seq 1 40); do
                      /bin/launchctl print gui/${toString cfg.uid}/${label} >/dev/null 2>&1 || break
                      /bin/sleep 0.5
                    done
                  fi
                  bootstrapped=0
                  for _ in $(/usr/bin/seq 1 10); do
                    if /bin/launchctl bootstrap gui/${toString cfg.uid} "$dst" >/dev/null 2>&1; then
                      bootstrapped=1
                      break
                    fi
                    /bin/sleep 0.5
                  done
                  if [ "$bootstrapped" -ne 1 ]; then
                    /bin/launchctl bootstrap gui/${toString cfg.uid} "$dst"
                  fi
                  ${lib.optionalString deferWhenRexBusy ''
                    printf '%s\n' "$desired_rex" > ${lib.escapeShellArg rexActiveBinFile}
                    /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg rexActiveBinFile}
                    /bin/rm -f ${lib.escapeShellArg rexReloadPendingFile}
                  ''}
                fi
              ${lib.optionalString deferWhenRexBusy ''
                elif [ ! -f ${lib.escapeShellArg rexActiveBinFile} ]; then
                  printf '%s\n' "$desired_rex" > ${lib.escapeShellArg rexActiveBinFile}
                  /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg rexActiveBinFile}
              ''}
              fi
            fi
          ''}
        '';
      in
      {
        options.my.hermesCoordinator = {
          enable = lib.mkEnableOption "the Hermes coding coordinator";
          guiUser = lib.mkEnableOption "backing Hermes with an interactive macOS GUI account (created via sysadminctl)";
          autoLockConsole = lib.mkEnableOption "locking the physical console on GUI login when Hermes owns /dev/console";
          writableConfig = lib.mkEnableOption "allowing the Hermes WebUI and CLI to persist config.yaml changes while keeping infrastructure and security settings locked in /etc/hermes/config.yaml";
          model = mkOption {
            type = types.str;
            description = "Default model ID for the ChatGPT subscription (initial seed value when writableConfig is enabled).";
          };
          publicUrl = mkOption {
            type = types.strMatching "https://[^/ ]+";
            description = "Private HTTPS origin served by Caddy.";
          };
          port = mkOption {
            type = types.port;
            default = 9480;
            description = "Loopback HTTP port of the Hermes Webapp.";
          };
          username = mkOption {
            type = types.strMatching "[A-Za-z0-9._-]+";
            description = "Webapp login name.";
          };
          passwordHashSecret = mkOption {
            type = types.str;
            description = "SOPS key for the Hermes scrypt password verifier.";
          };
          signingKeySecret = mkOption {
            type = types.str;
            description = "SOPS key for signing Webapp sessions.";
          };
          workerEndpoint = mkOption {
            type = types.nullOr types.str;
            default = null;
            description = "Optional remote Rex login-server address for Linux coding tasks.";
          };
          extraAgentsMd = mkOption {
            type = types.lines;
            default = "";
            description = "Optional push/credential guidance appended to the generated AGENTS.md.";
          };
          gitUserName = mkOption {
            type = types.str;
            description = "Git user.name written to the coordinator account's .gitconfig.";
          };
          gitUserEmail = mkOption {
            type = types.str;
            description = "Git user.email written to the coordinator account's .gitconfig.";
          };
          user = mkOption {
            type = types.str;
            default = "hermes";
            description = "Dedicated macOS user running the Hermes coordinator.";
          };
          group = mkOption {
            type = types.str;
            default = "hermes";
            description = "Dedicated macOS group for the Hermes coordinator (isolated from staff).";
          };
          uid = mkOption {
            type = types.int;
            default = 450;
            description = "UID for the dedicated Hermes user (use >= 502 when guiUser is enabled).";
          };
          gid = mkOption {
            type = types.int;
            default = 450;
            description = "GID for the dedicated Hermes group.";
          };
          stateDir = mkOption {
            type = types.str;
            default = "/var/lib/hermes";
            description = "Private 0700 home and state directory for the Hermes user.";
          };
          operatorUsers = mkOption {
            type = types.listOf (types.strMatching "[a-z_][a-z0-9_-]*");
            default = [ ];
            description = "Local macOS users allowed to invoke hermes-ctl as the Hermes service user without a sudo password.";
          };
          androidSdkDir = mkOption {
            type = types.nullOr types.str;
            default = null;
            description = "Optional shared read-only Android SDK root exported via ANDROID_HOME and ANDROID_SDK_ROOT.";
          };
          extraPathDirs = mkOption {
            type = types.listOf types.str;
            default = [ ];
            description = "Additional binary directories appended to the Hermes PATH (e.g. /opt/homebrew/bin).";
          };
          extraPackages = mkOption {
            type = types.listOf types.package;
            default = [ ];
            description = "Extra Nix packages exposed on the Hermes user's PATH.";
          };
          extraPythonPackages = mkOption {
            type = types.functionTo (types.listOf types.package);
            default = _: [ ];
            defaultText = lib.literalExpression "_: [ ]";
            description = "Function from Hermes's Python package set to extra packages added to PYTHONPATH.";
          };
          plugins = mkOption {
            type = types.attrsOf types.path;
            default = { };
            description = "Declarative Hermes plugins linked under ~/.hermes/plugins/<name>.";
          };
          scripts = mkOption {
            type = types.attrsOf types.path;
            default = { };
            description = "Executable scripts copied as regular files into ~/.hermes/scripts/<name>.";
          };
          profileScripts = mkOption {
            type = types.attrsOf (types.attrsOf types.path);
            default = { };
            description = "Per-profile executable scripts copied as regular files into ~/.hermes/profiles/<profile>/scripts/<name>.";
          };
          webhook = {
            enable = lib.mkEnableOption "Hermes loopback webhook receiver";
            host = mkOption {
              type = types.str;
              default = "127.0.0.1";
              description = "Bind host for the Hermes webhook HTTP listener.";
            };
            port = mkOption {
              type = types.port;
              default = 8644;
              description = "Loopback HTTP port for the Hermes webhook listener.";
            };
            rateLimit = mkOption {
              type = types.ints.positive;
              default = 30;
              description = "Maximum webhook requests per minute per route.";
            };
          };
          honcho = {
            enable = lib.mkEnableOption "wiring a workspace-scoped Honcho bearer JWT into Hermes gateway and CLI";
            jwtSecret = mkOption {
              type = types.nullOr types.str;
              default = null;
              description = "SOPS key holding the workspace-scoped Honcho bearer JWT.";
            };
          };
          inherit (forge.options) github;
          gitea = forge.options.gitea // {
            criticTokenSecret = mkOption {
              type = types.nullOr types.str;
              default = null;
              description = "Optional SOPS key for a scoped read/review Gitea PAT used exclusively by critic PR review submission.";
            };
          };
          qmd = {
            enable = lib.mkEnableOption "running a warm QMD HTTP MCP daemon under the Hermes user";
            package = mkOption {
              type = types.package;
              default = inputs.llm-agents.packages.${system}.qmd;
              description = "QMD package providing the local hybrid Markdown search MCP server.";
            };
            port = mkOption {
              type = types.port;
              default = 8181;
              description = "Loopback HTTP port for the QMD MCP server.";
            };
            refreshIntervalSeconds = mkOption {
              type = types.ints.positive;
              default = 900;
              description = "Interval in seconds between scheduled QMD collection update and embed runs.";
            };
            collections = mkOption {
              type = types.listOf (
                types.submodule {
                  options = {
                    name = mkOption {
                      type = types.strMatching "[A-Za-z0-9._-]+";
                      description = "QMD collection name.";
                    };
                    path = mkOption {
                      type = types.str;
                      description = "Absolute directory path indexed by this QMD collection.";
                    };
                    context = mkOption {
                      type = types.str;
                      default = "";
                      description = "Optional collection description passed to qmd context add.";
                    };
                  };
                }
              );
              default = [ ];
              description = "Markdown collections managed and refreshed by the QMD timer.";
            };
          };
          repoSync = {
            checkouts = mkOption {
              type = types.listOf types.str;
              default = [ ];
              description = "Absolute paths of Git checkouts to keep fast-forwarded to `origin/main`, because Hermes starts each Kanban worktree from the checkout's current commit.";
            };
            intervalSeconds = mkOption {
              type = types.ints.positive;
              default = 300;
              description = "Interval in seconds between checkout sync runs.";
            };
          };
          extraEnv = mkOption {
            type = types.attrsOf types.str;
            default = { };
            description = "Additional environment variables exported to the Hermes gateway, CLI, and Rex agents.";
          };
          homeManager.enable = lib.mkEnableOption "managing the Hermes user's stowed dotfiles, zsh shell, dev tools, and AI CLI tools via Home Manager (`home-profiles/hermes`)";
          colima = {
            enable = lib.mkEnableOption "isolated Colima Docker VM under the Hermes user (gvproxy user-mode networking)";
            profile = mkOption {
              type = types.strMatching "[A-Za-z0-9._-]+";
              default = "hermes";
              description = "Colima profile name for Hermes's isolated VM (kept separate from the stowed default profile).";
            };
            cpus = mkOption {
              type = types.ints.positive;
              default = 4;
              description = "CPU count for Hermes's isolated Colima VM.";
            };
            memory = mkOption {
              type = types.ints.positive;
              default = 4;
              description = "Memory in GiB for Hermes's isolated Colima VM.";
            };
            disk = mkOption {
              type = types.ints.positive;
              default = 40;
              description = "Disk size in GiB for Hermes's isolated Colima VM.";
            };
          };
          logMaxMiB = mkOption {
            type = types.ints.positive;
            default = 50;
            description = "Maximum size in MiB for Hermes daemon logs before daily in-place trimming.";
          };
          diskSweep = {
            enable = lib.mkOption {
              type = types.bool;
              default = true;
              description = "Run a periodic local `worker-disk-watch --sweep-only` background daemon without invoking an LLM.";
            };
            intervalSeconds = mkOption {
              type = types.ints.positive;
              default = 1800;
              description = "Interval in seconds between background local disk sweep runs.";
            };
            colimaPrune = {
              enable = lib.mkOption {
                type = types.bool;
                default = true;
                description = "Run a daily Docker/Colima prune of unused containers, images, and build cache when Colima is enabled.";
              };
              maxAgeHours = mkOption {
                type = types.ints.positive;
                default = 24;
                description = "Minimum age in hours before unused Docker/Colima resources are pruned.";
              };
            };
          };
          rex = {
            enable = lib.mkOption {
              type = types.bool;
              default = true;
              description = "Run a persistent Rex server under the Hermes user for local coding sessions.";
            };
            tailnetPort = mkOption {
              type = types.nullOr types.port;
              default = null;
              description = "Optional tailnet TCP port for remote attach via Tailscale WhoIs (admits peers permitted by Headscale ACLs).";
            };
            logLevel = mkOption {
              type = types.enum [
                "debug"
                "info"
                "warn"
                "error"
              ];
              default = "warn";
              description = "Minimum log level passed to `rex server run`.";
            };
            logMaxSize = mkOption {
              type = types.nullOr types.str;
              default = "50MiB";
              description = "Passed to `rex server run --log-max-size`; null disables Rex's self-truncation.";
            };
          };
          pf = {
            enable = lib.mkOption {
              type = types.bool;
              default = true;
              description = "Enforce macOS pf per-UID outbound egress confinement for the Hermes user.";
            };
            allowedDnsServers = mkOption {
              type = types.listOf types.str;
              default = [ "100.100.100.100" ];
              description = "DNS server IPs the Hermes user may query on port 53.";
            };
            allowedTcpEndpoints = mkOption {
              type = types.listOf (
                types.submodule {
                  options = {
                    address = mkOption {
                      type = types.str;
                      description = "Allowed private/tailnet destination IP address.";
                    };
                    port = mkOption {
                      type = types.port;
                      description = "Allowed destination TCP port.";
                    };
                  };
                }
              );
              default = [ ];
              description = "Explicit private/tailnet TCP endpoints the Hermes user may reach.";
            };
          };
        };

        config = lib.mkIf cfg.enable (
          lib.mkMerge [
            {
              assertions = [
                {
                  assertion = (!cfg.autoLockConsole) || cfg.guiUser;
                  message = "my.hermesCoordinator.autoLockConsole requires guiUser = true.";
                }
                {
                  assertion = (!cfg.colima.enable) || cfg.guiUser;
                  message = "my.hermesCoordinator.colima.enable requires guiUser = true (Aqua LaunchAgent).";
                }
                {
                  assertion = (!cfg.homeManager.enable) || (options ? home-manager);
                  message = "my.hermesCoordinator.homeManager.enable requires the nix-darwin home-manager module (modules.darwin.base).";
                }
                {
                  assertion = (!cfg.honcho.enable) || (cfg.honcho.jwtSecret != null);
                  message = "my.hermesCoordinator.honcho.jwtSecret is unset; Honcho requires a workspace-scoped JWT.";
                }
              ]
              ++ forge.assertions;

              users = {
                knownGroups = [ cfg.group ];
                groups.${cfg.group}.gid = cfg.gid;
                knownUsers = lib.optionals (!cfg.guiUser) [ cfg.user ];
                users.${cfg.user} = {
                  home = cfg.stateDir;
                  shell = if cfg.homeManager.enable then pkgs.zsh else "${pkgs.bash}/bin/bash";
                }
                // lib.optionalAttrs (!cfg.guiUser) {
                  inherit (cfg) uid gid;
                  createHome = false;
                  isHidden = true;
                  description = "Hermes Agent Coordinator";
                };
              };

              environment.systemPackages = [ hermesCtl ];

              # Permit named operator users to drop to cfg.user via the immutable hermes-ctl helper without root.
              security.sudo.extraConfig = lib.mkIf (cfg.operatorUsers != [ ]) (
                lib.concatMapStringsSep "\n" (
                  user: "${user} ALL=(${cfg.user}) NOPASSWD: ${hermesCtlExec}"
                ) cfg.operatorUsers
              );

              sops = {
                secrets.${cfg.passwordHashSecret} = { };
                secrets.${cfg.signingKeySecret} = { };
                templates."hermes-web.env" = {
                  owner = cfg.user;
                  inherit (cfg) group;
                  mode = "0400";
                  content = ''
                    HERMES_DASHBOARD_BASIC_AUTH_USERNAME=${cfg.username}
                    HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH=${config.sops.placeholder.${cfg.passwordHashSecret}}
                    HERMES_DASHBOARD_BASIC_AUTH_SECRET=${config.sops.placeholder.${cfg.signingKeySecret}}
                  '';
                };
              };

              # Provision private state, config, shell profiles, and logs after user creation.
              system.activationScripts.users.text = lib.mkAfter (
                lib.optionalString cfg.guiUser ''
                  if ! /usr/bin/id -u ${lib.escapeShellArg cfg.user} >/dev/null 2>&1; then
                    echo "hermesCoordinator: GUI user '${cfg.user}' missing; create via sysadminctl before switching." >&2
                    exit 1
                  fi
                  actual_uid=$(/usr/bin/id -u ${lib.escapeShellArg cfg.user})
                  actual_gid=$(/usr/bin/id -g ${lib.escapeShellArg cfg.user})
                  if [ "$actual_uid" != "${toString cfg.uid}" ] || [ "$actual_gid" != "${toString cfg.gid}" ]; then
                    echo "hermesCoordinator: '${cfg.user}' has $actual_uid:$actual_gid, expected ${toString cfg.uid}:${toString cfg.gid}." >&2
                    exit 1
                  fi
                  if /usr/sbin/dseditgroup -o checkmember -m ${lib.escapeShellArg cfg.user} staff >/dev/null 2>&1 \
                    || /usr/sbin/dseditgroup -o checkmember -m ${lib.escapeShellArg cfg.user} admin >/dev/null 2>&1; then
                    echo "hermesCoordinator: '${cfg.user}' must not belong to staff or admin." >&2
                    exit 1
                  fi
                ''
                + lib.optionalString (cfg.guiUser && cfg.homeManager.enable) ''
                  /usr/bin/dscl . -create /Users/${lib.escapeShellArg cfg.user} UserShell /run/current-system/sw/bin/zsh
                ''
                + ''
                  /usr/bin/install -d -m 0755 /var/lib
                  /usr/bin/install -d -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                    ${lib.escapeShellArg cfg.stateDir} \
                    ${lib.escapeShellArg hermesHome} \
                    ${lib.escapeShellArg "${hermesHome}/cron"} \
                    ${lib.escapeShellArg "${hermesHome}/sessions"} \
                    ${lib.escapeShellArg "${hermesHome}/logs"} \
                    ${lib.escapeShellArg "${hermesHome}/memories"} \
                    ${lib.escapeShellArg "${hermesHome}/plugins"} \
                    ${lib.escapeShellArg "${hermesHome}/profiles"} \
                    ${lib.escapeShellArg "${hermesHome}/scripts"} \
                    ${lib.escapeShellArg workspaceDir} \
                    ${lib.escapeShellArg reposDir} \
                    ${lib.escapeShellArg logDir} \
                    ${lib.escapeShellArg "${cfg.stateDir}/Library"} \
                    ${lib.escapeShellArg "${cfg.stateDir}/Library/Application Support"} \
                    ${lib.escapeShellArg "${cfg.stateDir}/Library/Application Support/rex"} \
                    ${lib.escapeShellArg launchAgentsDir} \
                    ${lib.escapeShellArg "${cfg.stateDir}/.local"} \
                    ${lib.escapeShellArg "${cfg.stateDir}/.local/state"} \
                    ${lib.escapeShellArg "${cfg.stateDir}/.local/state/rex"} \
                    ${lib.escapeShellArg "${cfg.stateDir}/.android"}
                  /usr/bin/install -m 0644 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                    ${gitConfig} ${lib.escapeShellArg "${cfg.stateDir}/.gitconfig"}
                  /usr/bin/install -m 0644 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                    ${shellProfile} ${lib.escapeShellArg "${cfg.stateDir}/.bash_profile"}
                  /usr/bin/install -m 0644 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                    ${shellProfile} ${lib.escapeShellArg "${cfg.stateDir}/.bashrc"}
                  /bin/rm -f ${lib.escapeShellArg "${workspaceDir}/AGENTS.md"}
                  /usr/bin/install -m 0644 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                    ${agentsMd} ${lib.escapeShellArg "${workspaceDir}/AGENTS.md"}
                ''
                + lib.concatStringsSep "\n" (
                  lib.mapAttrsToList (name: src: ''
                    /usr/bin/install -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                      ${lib.escapeShellArg "${src}"} ${lib.escapeShellArg "${hermesHome}/scripts/${name}"}
                  '') cfg.scripts
                )
                + lib.concatStringsSep "\n" (
                  lib.mapAttrsToList (
                    profile: scripts:
                    ''
                      /usr/bin/install -d -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                        ${lib.escapeShellArg "${hermesHome}/profiles/${profile}"} \
                        ${lib.escapeShellArg "${hermesHome}/profiles/${profile}/scripts"}
                    ''
                    + lib.concatStringsSep "\n" (
                      lib.mapAttrsToList (name: src: ''
                        /usr/bin/install -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                          ${lib.escapeShellArg "${src}"} ${lib.escapeShellArg "${hermesHome}/profiles/${profile}/scripts/${name}"}
                      '') scripts
                    )
                  ) cfg.profileScripts
                )
                + lib.concatStringsSep "\n" (
                  lib.mapAttrsToList (
                    name: src:
                    let
                      dst = "${hermesHome}/plugins/${name}";
                      stamp = "${hermesHome}/plugins/.${name}.nix-source";
                      srcStr = "${src}";
                    in
                    ''
                      # Keep a writable copy so desktop_plugin_halves can write .hermes-package.json after copytree.
                      if [ -e ${lib.escapeShellArg dst} ] && [ ! -L ${lib.escapeShellArg dst} ] && [ ! -f ${lib.escapeShellArg stamp} ]; then
                        echo "hermesCoordinator: '${dst}' exists and is not Nix-managed; remove or migrate first." >&2
                        exit 1
                      fi
                      if [ -L ${lib.escapeShellArg dst} ] || [ ! -d ${lib.escapeShellArg dst} ] || [ "$(/bin/cat ${lib.escapeShellArg stamp} 2>/dev/null || true)" != ${lib.escapeShellArg srcStr} ]; then
                        _p_stage=${lib.escapeShellArg "${hermesHome}/plugins/.${name}.stage"}.$$
                        _p_prev=${lib.escapeShellArg "${hermesHome}/plugins/.${name}.prev"}.$$
                        /bin/rm -rf "$_p_stage" "$_p_prev"
                        /bin/mkdir -p "$_p_stage"
                        /bin/cp -R ${lib.escapeShellArg "${srcStr}/."} "$_p_stage/"
                        /bin/chmod -R u+w "$_p_stage"
                        /usr/sbin/chown -R ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} "$_p_stage"
                        if [ -L ${lib.escapeShellArg dst} ]; then
                          /bin/rm -f ${lib.escapeShellArg dst}
                        elif [ -e ${lib.escapeShellArg dst} ]; then
                          /bin/mv ${lib.escapeShellArg dst} "$_p_prev"
                        fi
                        /bin/mv "$_p_stage" ${lib.escapeShellArg dst}
                        /bin/rm -rf "$_p_prev"
                        printf '%s\n' ${lib.escapeShellArg srcStr} > ${lib.escapeShellArg stamp}
                        /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg stamp}
                        /bin/chmod 0644 ${lib.escapeShellArg stamp}
                      fi
                      if [ -d ${lib.escapeShellArg "${hermesHome}/profiles"} ]; then
                        for _pdir in ${lib.escapeShellArg "${hermesHome}/profiles"}/*; do
                          [ -d "$_pdir" ] || continue
                          /usr/bin/install -d -m 0755 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} "$_pdir/plugins"
                          _plink="$_pdir/plugins/"${lib.escapeShellArg name}
                          if [ -L "$_plink" ] || [ ! -e "$_plink" ]; then
                            /bin/ln -sfn ${lib.escapeShellArg dst} "$_plink"
                            /usr/sbin/chown -h ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} "$_plink"
                          fi
                        done
                      fi
                    ''
                  ) cfg.plugins
                )
                + (
                  if cfg.writableConfig then
                    ''
                      /bin/rm -f ${lib.escapeShellArg "${hermesHome}/.managed"}
                      if [ ! -f ${lib.escapeShellArg "${hermesHome}/config.yaml"} ]; then
                        /usr/bin/install -m 0600 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                          ${hermesSeedConfig} ${lib.escapeShellArg "${hermesHome}/config.yaml"}
                      fi
                    ''
                  else
                    ''
                      /usr/bin/install -m 0600 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                        ${hermesConfig} ${lib.escapeShellArg "${hermesHome}/config.yaml"}
                      /usr/bin/install -m 0600 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                        ${pkgs.writeText "hermes-managed" "nix-darwin"} ${lib.escapeShellArg "${hermesHome}/.managed"}
                    ''
                )
                + lib.optionalString cfg.colima.enable (
                  lib.optionalString (cfg.colima.profile != "default") ''
                    # Transition: remove pre-profile regular colima.yaml so stow can link default/colima.yaml; drop after all Darwin Hermes hosts switch.
                    if [ -f ${lib.escapeShellArg "${cfg.stateDir}/.config/colima/default/colima.yaml"} ] \
                      && [ ! -L ${lib.escapeShellArg "${cfg.stateDir}/.config/colima/default/colima.yaml"} ]; then
                      /bin/rm -f ${lib.escapeShellArg "${cfg.stateDir}/.config/colima/default/colima.yaml"}
                    fi
                  ''
                  + ''
                    /usr/bin/install -d -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                      ${lib.escapeShellArg colimaSharedDir} \
                      ${lib.escapeShellArg "${cfg.stateDir}/.config"} \
                      ${lib.escapeShellArg "${cfg.stateDir}/.config/colima"} \
                      ${lib.escapeShellArg colimaConfigDir}
                    /usr/bin/install -m 0600 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                      ${colimaYaml} ${lib.escapeShellArg "${colimaConfigDir}/colima.yaml"}
                  ''
                )
              );

              environment.etc = {
                "hermes/launch-gateway".source = hermesLaunch;
                "hermes/drain-reload".source = hermesDrainReloadLaunch;
              }
              // lib.optionalAttrs cfg.rex.enable {
                "hermes/launch-rex".source = hermesRexLaunch;
              }
              // lib.optionalAttrs cfg.colima.enable {
                "hermes/launch-colima".source = hermesColimaLaunch;
              };

              launchd.daemons.hermes-agent = {
                serviceConfig = {
                  # Matches upstream macOS launchd label so Hermes's orphan reaper excludes it.
                  Label = "ai.hermes.gateway";
                  ProgramArguments = wait4pathArgs "/etc/hermes/launch-gateway";
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = workspaceDir;
                  RunAtLoad = true;
                  KeepAlive = true;
                  ThrottleInterval = 10;
                  ExitTimeOut = 60;
                  ProcessType = "Interactive";
                  Nice = -10;
                  StandardOutPath = "${logDir}/gateway.stdout.log";
                  StandardErrorPath = "${logDir}/gateway.stderr.log";
                  EnvironmentVariables =
                    stableAgentEnv
                    // {
                      HERMES_SUPERVISED_CHILD = "1";
                      HERMES_RESTART_DRAIN_TIMEOUT = "30";
                    }
                    // lib.optionalAttrs (!cfg.writableConfig) {
                      HERMES_MANAGED = "nix-darwin";
                    };
                };
              };

              launchd.daemons.hermes-drain-reload = {
                serviceConfig = {
                  Label = "org.nixos.hermes-drain-reload";
                  ProgramArguments = wait4pathArgs "/etc/hermes/drain-reload";
                  WorkingDirectory = workspaceDir;
                  RunAtLoad = true;
                  StartInterval = 300;
                  KeepAlive = false;
                  ProcessType = "Standard";
                  StandardOutPath = "${logDir}/drain-reload.stdout.log";
                  StandardErrorPath = "${logDir}/drain-reload.stderr.log";
                };
              };

              # Run after sops-install-secrets (mkAfter=1500); defer gateway reload while Kanban turns run.
              system.activationScripts.postActivation.text = lib.mkOrder 2000 ''
                desired_gateway_hash=$(
                  {
                    printf 'launch=%s\n' ${lib.escapeShellArg "${hermesLaunch}"}
                    [ -r ${
                      lib.escapeShellArg config.sops.templates."hermes-web.env".path
                    } ] && /usr/bin/shasum -a 256 ${lib.escapeShellArg config.sops.templates."hermes-web.env".path}
                    ${lib.optionalString cfg.honcho.enable "[ -r ${lib.escapeShellArg honchoEnvPath} ] && /usr/bin/shasum -a 256 ${lib.escapeShellArg honchoEnvPath}"}
                  } | /usr/bin/shasum -a 256 | /usr/bin/awk '{print $1}'
                )
                printf '%s\n' "$desired_gateway_hash" > ${lib.escapeShellArg gatewayDesiredHashFile}
                /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg gatewayDesiredHashFile}
                /bin/chmod 0600 ${lib.escapeShellArg gatewayDesiredHashFile}
                active_gateway_hash=$(/bin/cat ${lib.escapeShellArg gatewayActiveHashFile} 2>/dev/null || true)
                if [ -z "$active_gateway_hash" ]; then
                  printf '%s\n' "$desired_gateway_hash" > ${lib.escapeShellArg gatewayActiveHashFile}
                  /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg gatewayActiveHashFile}
                  /bin/chmod 0600 ${lib.escapeShellArg gatewayActiveHashFile}
                  /bin/rm -f ${lib.escapeShellArg gatewayReloadPendingFile}
                elif [ "$desired_gateway_hash" = "$active_gateway_hash" ]; then
                  /bin/rm -f ${lib.escapeShellArg gatewayReloadPendingFile}
                elif /bin/launchctl print system/ai.hermes.gateway >/dev/null 2>&1; then
                  running_kanban=$(${lib.escapeShellArg drainReloadBin} running-kanban-count --hermes-home ${lib.escapeShellArg hermesHome} 2>/dev/null || echo "0")
                  if [ "$running_kanban" = "0" ]; then
                    if /bin/launchctl kickstart -k system/ai.hermes.gateway >/dev/null 2>&1; then
                      printf '%s\n' "$desired_gateway_hash" > ${lib.escapeShellArg gatewayActiveHashFile}
                      /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg gatewayActiveHashFile}
                      /bin/chmod 0600 ${lib.escapeShellArg gatewayActiveHashFile}
                      /bin/rm -f ${lib.escapeShellArg gatewayReloadPendingFile}
                    fi
                  else
                    /usr/bin/touch ${lib.escapeShellArg gatewayReloadPendingFile}
                    /usr/sbin/chown ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg gatewayReloadPendingFile}
                    echo "hermes-gateway: deferred reload while $running_kanban Kanban task(s) are running; background drain queued (org.nixos.hermes-drain-reload)." >&2
                    /bin/launchctl kickstart system/org.nixos.hermes-drain-reload >/dev/null 2>&1 || true
                  fi
                fi
              '';
            }
            (lib.mkIf cfg.writableConfig {
              environment.etc."hermes/config.yaml".source = managedPolicyConfig;
            })
            (lib.mkIf cfg.homeManager.enable (
              {
                programs.zsh.enableGlobalCompInit = lib.mkDefault false;
              }
              // lib.optionalAttrs (options ? home-manager) {
                home-manager = {
                  useUserPackages = lib.mkDefault true;
                  extraSpecialArgs.pkgs = lib.mkDefault pkgs;
                  users.${cfg.user} = {
                    imports = [
                      (
                        { config, lib, ... }:
                        import (lib.my.relativeToRoot "home-profiles/hermes") {
                          inherit (modules) homeManager;
                          inherit config lib;
                        }
                      )
                    ];
                    home.packages = [
                      hermesPkg
                    ]
                    ++ lib.optional cfg.github.enable githubGhWrapper
                    ++ colimaPackages
                    ++ cfg.extraPackages;
                    home.sessionVariables = {
                      HERMES_HOME = hermesHome;
                    }
                    // lib.optionalAttrs (cfg.androidSdkDir != null) {
                      ANDROID_HOME = cfg.androidSdkDir;
                      ANDROID_SDK_ROOT = cfg.androidSdkDir;
                      ANDROID_USER_HOME = "${cfg.stateDir}/.android";
                    }
                    // lib.optionalAttrs cfg.colima.enable {
                      COLIMA_PROFILE = cfg.colima.profile;
                      DOCKER_HOST = "unix://${colimaSocket}";
                    }
                    // lib.optionalAttrs cfg.gitea.enable {
                      HERMES_GITEA_URL = cfg.gitea.baseUrl;
                      HERMES_GITEA_TOKEN_FILE = giteaTokenPath;
                    }
                    // lib.optionalAttrs (giteaCriticTokenPath != null) {
                      HERMES_GITEA_CRITIC_TOKEN_FILE = giteaCriticTokenPath;
                    }
                    // lib.optionalAttrs cfg.github.enable githubEnvVars;
                    # Escape extraEnv explicitly so JSON values are not corrupted by HM double-quoting.
                    home.sessionVariablesExtra = lib.concatStrings (
                      lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}\n") cfg.extraEnv
                    );
                  };
                };
              }
            ))
            (lib.mkIf (cfg.rex.enable && !cfg.guiUser) {
              launchd.daemons.hermes-rex = {
                serviceConfig = {
                  Label = "org.nixos.hermes-rex";
                  ProgramArguments = wait4pathArgs "/etc/hermes/launch-rex";
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = reposDir;
                  RunAtLoad = true;
                  KeepAlive = true;
                  ThrottleInterval = 5;
                  ProcessType = "Background";
                  StandardOutPath = "${logDir}/rex.stdout.log";
                  StandardErrorPath = "${logDir}/rex.stderr.log";
                  EnvironmentVariables = stableAgentEnv;
                };
              };
            })
            (lib.mkIf cfg.guiUser {
              # Enable Fast User Switching so admins can switch from the locked hermes screen
              # without logging hermes out and killing gui/<uid>.
              system.defaults.CustomSystemPreferences."/Library/Preferences/.GlobalPreferences".MultipleSessionEnabled =
                true;

              system.activationScripts.postActivation.text = lib.mkAfter (
                lib.optionalString cfg.rex.enable (
                  installAndReloadAgent "org.nixos.hermes-rex" rexAgentPlist true true
                )
                + lib.optionalString cfg.autoLockConsole (
                  installAndReloadAgent "org.nixos.hermes-screen-lock" lockAgentPlist false false
                )
                + lib.optionalString cfg.colima.enable (
                  installAndReloadAgent "org.nixos.hermes-colima" colimaAgentPlist true false
                )
              );
            })
            (lib.mkIf cfg.pf.enable {
              environment.etc."pf.anchors/${pfAnchorName}".text = pfRules;

              launchd.daemons.hermes-pf = {
                command = "${pfLoadScript}";
                serviceConfig = {
                  Label = "org.nixos.hermes-pf";
                  RunAtLoad = true;
                  KeepAlive = false;
                };
              };

              system.activationScripts.postActivation.text = lib.mkAfter ''
                ${pfLoadScript}
              '';
            })
            (lib.mkIf cfg.honcho.enable {
              sops = {
                secrets.${cfg.honcho.jwtSecret} = { };
                templates."hermes-honcho.env" = {
                  owner = cfg.user;
                  inherit (cfg) group;
                  mode = "0400";
                  content = ''
                    HONCHO_API_KEY=${config.sops.placeholder.${cfg.honcho.jwtSecret}}
                  '';
                };
              };

              # Managed scope (/etc/hermes/.env) delivers HONCHO_API_KEY to all multiplexed profiles.
              system.activationScripts.postActivation.text = lib.mkOrder 1900 ''
                /usr/bin/install -d -m 0755 /etc/hermes
                /bin/ln -sfn ${lib.escapeShellArg honchoEnvPath} /etc/hermes/.env
              '';
            })
            (lib.mkIf (!cfg.honcho.enable) {
              system.activationScripts.postActivation.text = lib.mkOrder 1900 ''
                if [ -L /etc/hermes/.env ]; then
                  /bin/rm -f /etc/hermes/.env
                fi
              '';
            })
            (lib.mkIf cfg.gitea.enable {
              sops = {
                secrets = {
                  ${cfg.gitea.tokenSecret} = {
                    owner = cfg.user;
                    inherit (cfg) group;
                    mode = "0400";
                  };
                }
                // lib.optionalAttrs (cfg.gitea.criticTokenSecret != null) {
                  ${cfg.gitea.criticTokenSecret} = {
                    owner = cfg.user;
                    inherit (cfg) group;
                    mode = "0400";
                  };
                };
                templates."hermes-tea-config.yml" = {
                  owner = cfg.user;
                  inherit (cfg) group;
                  mode = "0600";
                  content = forge.teaConfig;
                };
              };

              # Link both XDG and macOS Application Support paths so tea finds config with or without XDG_CONFIG_HOME.
              system.activationScripts.postActivation.text = lib.mkOrder 1900 ''
                /usr/bin/install -d -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                  ${lib.escapeShellArg "${cfg.stateDir}/.config"} \
                  ${lib.escapeShellArg "${cfg.stateDir}/.config/tea"} \
                  ${lib.escapeShellArg "${cfg.stateDir}/Library/Application Support/tea"}
                /bin/ln -sfn ${lib.escapeShellArg teaConfigPath} ${lib.escapeShellArg "${cfg.stateDir}/.config/tea/config.yml"}
                /usr/sbin/chown -h ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg "${cfg.stateDir}/.config/tea/config.yml"}
                /bin/ln -sfn ${lib.escapeShellArg teaConfigPath} ${lib.escapeShellArg "${cfg.stateDir}/Library/Application Support/tea/config.yml"}
                /usr/sbin/chown -h ${lib.escapeShellArg cfg.user}:${lib.escapeShellArg cfg.group} ${lib.escapeShellArg "${cfg.stateDir}/Library/Application Support/tea/config.yml"}
              '';
            })
            (lib.mkIf cfg.github.enable {
              sops.secrets = lib.mapAttrs' (
                _: ownerCfg:
                lib.nameValuePair ownerCfg.tokenSecret {
                  owner = cfg.user;
                  inherit (cfg) group;
                  mode = "0400";
                }
              ) cfg.github.owners;
            })
            (lib.mkIf cfg.qmd.enable {
              launchd.daemons.hermes-qmd = {
                command = "${qmdLaunch}";
                serviceConfig = {
                  Label = "org.nixos.hermes-qmd";
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = workspaceDir;
                  RunAtLoad = true;
                  KeepAlive = true;
                  ThrottleInterval = 10;
                  ProcessType = "Background";
                  StandardOutPath = "${logDir}/qmd.stdout.log";
                  StandardErrorPath = "${logDir}/qmd.stderr.log";
                  EnvironmentVariables = sharedEnv;
                };
              };

              launchd.daemons.hermes-qmd-refresh = {
                command = "${qmdRefresh}";
                serviceConfig = {
                  Label = "org.nixos.hermes-qmd-refresh";
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = workspaceDir;
                  RunAtLoad = true;
                  StartInterval = cfg.qmd.refreshIntervalSeconds;
                  ProcessType = "Background";
                  StandardOutPath = "${logDir}/qmd-refresh.stdout.log";
                  StandardErrorPath = "${logDir}/qmd-refresh.stderr.log";
                  EnvironmentVariables = sharedEnv;
                };
              };
            })
            (lib.mkIf (cfg.repoSync.checkouts != [ ]) {
              launchd.daemons.hermes-repo-sync = {
                command = "${lib.getExe pkgs.hermes-repo-sync} ${lib.escapeShellArgs cfg.repoSync.checkouts}";
                serviceConfig = {
                  Label = "org.nixos.hermes-repo-sync";
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = workspaceDir;
                  RunAtLoad = true;
                  StartInterval = cfg.repoSync.intervalSeconds;
                  ProcessType = "Background";
                  StandardOutPath = "${logDir}/repo-sync.stdout.log";
                  StandardErrorPath = "${logDir}/repo-sync.stderr.log";
                  EnvironmentVariables = sharedEnv;
                };
              };
            })
            (lib.optionalAttrs (options ? my.backup.sqliteDatabases) {
              my.backup.sqliteDatabases.hermes = "${hermesHome}/state.db";
            })
            (lib.mkIf cfg.diskSweep.enable {
              launchd.daemons.hermes-disk-sweep = {
                command = "${pkgs.hermes-automation}/bin/worker-disk-watch --sweep-only";
                serviceConfig = {
                  Label = "org.nixos.hermes-disk-sweep";
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = workspaceDir;
                  RunAtLoad = false;
                  StartInterval = cfg.diskSweep.intervalSeconds;
                  LowPriorityIO = true;
                  ProcessType = "Background";
                  StandardOutPath = "${logDir}/disk-sweep.log";
                  StandardErrorPath = "${logDir}/disk-sweep.log";
                  EnvironmentVariables = sharedEnv;
                };
              };
            })
            (lib.mkIf (cfg.colima.enable && cfg.diskSweep.colimaPrune.enable) {
              launchd.daemons.hermes-colima-prune = {
                command = "${hermesColimaPrune}";
                serviceConfig = {
                  Label = "org.nixos.hermes-colima-prune";
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = cfg.stateDir;
                  RunAtLoad = false;
                  StartCalendarInterval = [
                    {
                      Hour = 4;
                      Minute = 0;
                    }
                  ];
                  LowPriorityIO = true;
                  ProcessType = "Background";
                  StandardOutPath = "${logDir}/colima-prune.log";
                  StandardErrorPath = "${logDir}/colima-prune.log";
                  EnvironmentVariables = sharedEnv;
                };
              };
            })
            {
              launchd.daemons.hermes-log-trim = {
                command = "${hermesLogTrim}";
                serviceConfig = {
                  Label = "org.nixos.hermes-log-trim";
                  UserName = cfg.user;
                  GroupName = cfg.group;
                  WorkingDirectory = logDir;
                  StartCalendarInterval = [
                    {
                      Hour = 3;
                      Minute = 30;
                    }
                  ];
                  ProcessType = "Background";
                  StandardOutPath = "${logDir}/log-trim.stdout.log";
                  StandardErrorPath = "${logDir}/log-trim.stderr.log";
                };
              };
            }
          ]
        );
      };
  };
}
