# Gitea Actions runner registered against the self-hosted Gitea. Docker labels
# run jobs under the host's own dockerd; `native:host` runs them on the host.
_: {
  flake.modules.nixos.giteaRunner =
    {
      config,
      lib,
      pkgs,
      utils,
      ...
    }:
    let
      cfg = config.my.giteaRunner;
      instanceName = config.networking.hostName;
      unitName = "gitea-runner-${utils.escapeSystemdPath instanceName}.service";

      mountFlags = map (m: "--volume ${m.hostPath}:${m.containerPath}") cfg.containerMounts;
      optionParts =
        lib.optional (cfg.containerOptions != null && cfg.containerOptions != "") cfg.containerOptions
        ++ mountFlags;
      effectiveContainerOptions =
        if optionParts == [ ] then null else lib.concatStringsSep " " optionParts;
      effectiveValidVolumes = cfg.validVolumes ++ map (m: m.hostPath) cfg.containerMounts;

      effectiveEnvs =
        lib.optionalAttrs cfg.sccacheWebdav.enable {
          SCCACHE_WEBDAV_ENDPOINT = "http://${cfg.sccacheWebdav.bindAddress}:${toString cfg.sccacheWebdav.port}/";
        }
        // cfg.envs;

      sccacheDir = "/var/cache/${cfg.sccacheWebdav.cacheDirName}";
    in
    {
      options.my.giteaRunner = {
        enable = lib.mkEnableOption "Gitea Actions runner";

        url = lib.mkOption {
          type = lib.types.str;
          example = "https://gitea.example.com";
          description = "Base URL of the Gitea instance the runner registers with.";
        };

        tokenSecret = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "gitea-runner-token";
          description = "sops key holding the runner registration token.";
        };

        labels = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [
            "ubuntu-latest:docker://docker.gitea.com/runner-images:ubuntu-latest"
            "ubuntu-24.04:docker://docker.gitea.com/runner-images:ubuntu-24.04"
            "native:host"
          ];
          description = ''
            Runner labels mapping `runs-on` values to an execution environment.
            Changing them makes the runner re-register on next start.
          '';
        };

        capacity = lib.mkOption {
          type = lib.types.ints.positive;
          default = 1;
          description = "Maximum number of concurrent jobs the runner will execute.";
        };

        envs = lib.mkOption {
          type = lib.types.attrsOf lib.types.str;
          default = { };
          description = "Extra environment variables injected into every job.";
        };

        containerPrivileged = lib.mkEnableOption "privileged mode for Docker job containers (needed for --device /dev/kvm)";

        containerOptions = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "--device /dev/kvm --volume /var/cache/ci:/cache/ci";
          description = "Extra Docker CLI options passed when launching job containers.";
        };

        validVolumes = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [ ];
          example = [ "/var/cache/ci" ];
          description = "Host paths or volume globs job containers are permitted to mount.";
        };

        containerMounts = lib.mkOption {
          type = lib.types.listOf (
            lib.types.submodule {
              options = {
                hostPath = lib.mkOption {
                  type = lib.types.str;
                  example = "/var/cache/ci-corpus";
                  description = "Host directory created via tmpfiles and allowlisted in valid_volumes.";
                };
                containerPath = lib.mkOption {
                  type = lib.types.str;
                  example = "/cache/ci-corpus";
                  description = "Mount target path inside Docker CI job containers.";
                };
                mode = lib.mkOption {
                  type = lib.types.str;
                  default = "0777";
                  description = "Directory permission mode for the host mount path.";
                };
              };
            }
          );
          default = [ ];
          description = "Pluggable persistent host-to-container bind mounts added by external or host modules.";
        };

        sccacheWebdav = {
          enable = lib.mkEnableOption "local WebDAV server for shared sccache across concurrent Docker CI jobs";

          bindAddress = lib.mkOption {
            type = lib.types.str;
            default = "172.17.0.1";
            description = "Host bridge IP (for example docker0) bound by the sccache WebDAV server.";
          };

          port = lib.mkOption {
            type = lib.types.port;
            default = 4227;
            description = "TCP port for the local sccache WebDAV server.";
          };

          cacheDirName = lib.mkOption {
            type = lib.types.str;
            default = "ci-sccache";
            description = "Subdirectory under /var/cache/ managed by systemd CacheDirectory.";
          };

          maxSizeGiB = lib.mkOption {
            type = lib.types.ints.positive;
            default = 30;
            description = "High-water mark in GiB that triggers daily sccache pruning.";
          };

          targetSizeGiB = lib.mkOption {
            type = lib.types.ints.positive;
            default = 25;
            description = "Low-water mark in GiB pruned down to once maxSizeGiB is exceeded.";
          };
        };

        dockerAutoPrune = {
          enable = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Automatically prune unused CI Docker images, containers, and layers.";
          };
          dates = lib.mkOption {
            type = lib.types.str;
            default = "daily";
            description = "Systemd OnCalendar schedule for Docker auto-pruning.";
          };
          maxAgeHours = lib.mkOption {
            type = lib.types.ints.positive;
            default = 168;
            description = "Keep Docker images and containers used within this many hours warm.";
          };
        };
      };

      config = lib.mkIf cfg.enable (
        lib.mkMerge [
          {
            assertions = [
              {
                assertion = cfg.tokenSecret != null;
                message = "my.giteaRunner.tokenSecret is unset; the runner cannot register with Gitea.";
              }
              {
                assertion =
                  (!cfg.sccacheWebdav.enable) || (cfg.sccacheWebdav.targetSizeGiB < cfg.sccacheWebdav.maxSizeGiB);
                message = "my.giteaRunner.sccacheWebdav.targetSizeGiB must be strictly less than maxSizeGiB.";
              }
            ];

            sops.secrets = lib.mkIf (cfg.tokenSecret != null) {
              ${cfg.tokenSecret}.restartUnits = [ unitName ];
            };

            systemd.tmpfiles.rules = map (m: "d ${m.hostPath} ${m.mode} root root -") cfg.containerMounts;

            virtualisation.docker = {
              enable = true;
              autoPrune = lib.mkIf cfg.dockerAutoPrune.enable {
                enable = true;
                inherit (cfg.dockerAutoPrune) dates;
                flags = [
                  "--all"
                  "--filter=until=${toString cfg.dockerAutoPrune.maxAgeHours}h"
                ];
              };
            };

            services.gitea-actions-runner.instances.${instanceName} = {
              enable = true;
              name = instanceName;
              inherit (cfg) url labels;
              settings = {
                runner = {
                  inherit (cfg) capacity;
                }
                // lib.optionalAttrs (effectiveEnvs != { }) {
                  envs = effectiveEnvs;
                };
                container =
                  lib.optionalAttrs cfg.containerPrivileged {
                    privileged = true;
                  }
                  // lib.optionalAttrs (effectiveContainerOptions != null) {
                    options = effectiveContainerOptions;
                  }
                  // lib.optionalAttrs (effectiveValidVolumes != [ ]) {
                    valid_volumes = effectiveValidVolumes;
                  };
              };
              tokenFile = lib.mkIf (cfg.tokenSecret != null) config.sops.secrets.${cfg.tokenSecret}.path;
              # Upstream defaults plus nix, so `native:host` jobs can run `nix build`.
              hostPackages = with pkgs; [
                bash
                coreutils
                curl
                gawk
                git-pages-cli
                gitMinimal
                gnused
                nix
                nodejs
                wget
              ];
            };
          }

          (lib.mkIf cfg.sccacheWebdav.enable {
            users.users.sccache = {
              isSystemUser = true;
              group = "sccache";
            };
            users.groups.sccache = { };

            systemd.services.sccache-webdav = {
              description = "Local WebDAV server for CI sccache";
              after = [
                "docker.service"
                "network.target"
              ];
              requires = [ "docker.service" ];
              wantedBy = [ "multi-user.target" ];
              serviceConfig = {
                User = "sccache";
                Group = "sccache";
                CacheDirectory = cfg.sccacheWebdav.cacheDirName;
                CacheDirectoryMode = "0755";
                ExecStart = "${pkgs.dufs}/bin/dufs --bind ${cfg.sccacheWebdav.bindAddress} --port ${toString cfg.sccacheWebdav.port} --allow-all ${sccacheDir}";
                Restart = "on-failure";
                RestartSec = "2s";
                NoNewPrivileges = true;
                PrivateTmp = true;
                ProtectSystem = "strict";
                ProtectHome = true;
                ReadWritePaths = [ sccacheDir ];
              };
            };

            systemd.services.sccache-webdav-prune = {
              description = "Bound ${sccacheDir} disk usage";
              serviceConfig = {
                Type = "oneshot";
                User = "sccache";
                Group = "sccache";
                NoNewPrivileges = true;
                PrivateTmp = true;
                ProtectSystem = "strict";
                ProtectHome = true;
                ReadWritePaths = [ sccacheDir ];
              };
              path = with pkgs; [
                coreutils
                findutils
              ];
              script = ''
                set -euo pipefail
                dir=${lib.escapeShellArg sccacheDir}
                [ -d "$dir" ] || exit 0
                max_bytes=$((${toString cfg.sccacheWebdav.maxSizeGiB} * 1024 * 1024 * 1024))
                target_bytes=$((${toString cfg.sccacheWebdav.targetSizeGiB} * 1024 * 1024 * 1024))
                total=$(du -sb "$dir" | cut -f1)
                [ "$total" -le "$max_bytes" ] && exit 0
                while IFS=$'\t' read -r _atime size path; do
                  [ -n "$path" ] || continue
                  rm -f -- "$path"
                  total=$((total - size))
                  [ "$total" -le "$target_bytes" ] && break
                done < <(find "$dir" -type f -printf '%A@\t%s\t%p\n' | sort -n)
                find "$dir" -mindepth 1 -type d -empty -delete
              '';
            };

            systemd.timers.sccache-webdav-prune = {
              description = "Daily prune of ${sccacheDir}";
              wantedBy = [ "timers.target" ];
              timerConfig = {
                OnCalendar = "daily";
                Persistent = true;
              };
            };
          })
        ]
      );
    };

  flake.modules.darwin.giteaRunner =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.giteaRunner;
      instanceName = config.networking.hostName;
      runnerPkg = pkgs.gitea-actions-runner;
      yamlFormat = pkgs.formats.yaml { };

      agentLabel = "org.nixos.gitea-runner";
      launchAgentsDir = "${cfg.stateDir}/Library/LaunchAgents";
      agentPlistDst = "${launchAgentsDir}/${agentLabel}.plist";
      workDir = "${cfg.stateDir}/work";
      cacheDir = "${cfg.stateDir}/cache";
      sccacheDir = "${cacheDir}/sccache";
      logDir = "${cfg.stateDir}/logs";

      effectiveEnvs =
        lib.optionalAttrs cfg.sccacheWebdav.enable {
          SCCACHE_WEBDAV_ENDPOINT = "http://127.0.0.1:${toString cfg.sccacheWebdav.port}/";
          # Isolate the runner's sccache daemon in its private 0700 dir so it never collides with other users' :4226.
          SCCACHE_SERVER_UDS = "${cacheDir}/sccache.sock";
        }
        // cfg.envs;

      runnerConfig = yamlFormat.generate "gitea-runner-config.yaml" {
        runner = {
          file = "${cfg.stateDir}/.runner";
          inherit (cfg) capacity labels;
        }
        // lib.optionalAttrs (effectiveEnvs != { }) {
          envs = effectiveEnvs;
        };
        cache = {
          enabled = true;
          dir = "${cacheDir}/actcache";
          v2 = true;
        };
        host.workdir_parent = workDir;
      };

      hostPackages =
        (with pkgs; [
          runnerPkg
          bash
          coreutils
          curl
          gawk
          git-pages-cli
          gitMinimal
          gnused
          nodejs
          wget
        ])
        ++ lib.optionals cfg.sccacheWebdav.enable [ pkgs.sccache ]
        ++ cfg.extraPackages;

      runtimePath =
        "${cfg.stateDir}/.cargo/bin:"
        + lib.makeBinPath hostPackages
        + lib.optionalString (cfg.extraPathDirs != [ ]) (":" + lib.concatStringsSep ":" cfg.extraPathDirs)
        + ":/run/current-system/sw/bin:/nix/var/nix/profiles/default/bin:/usr/bin:/bin:/usr/sbin:/sbin";

      tokenPath =
        if cfg.tokenSecret != null then config.sops.secrets.${cfg.tokenSecret}.path else "/dev/null";
      labelsSorted = lib.concatStringsSep "\n" (lib.sort (a: b: a < b) cfg.labels);

      runnerLaunch = pkgs.writeShellScript "gitea-runner-darwin-launch" ''
        set -euo pipefail
        state_dir=${lib.escapeShellArg cfg.stateDir}
        token_file=${lib.escapeShellArg tokenPath}
        [ -r "$token_file" ] || exit 1

        token_hash=$(/usr/bin/shasum -a 256 "$token_file" | /usr/bin/awk '{print $1}')
        stored_hash=$(/bin/cat "$state_dir/.token-hash" 2>/dev/null || true)
        labels_wanted=${lib.escapeShellArg labelsSorted}
        labels_current=$(/bin/cat "$state_dir/.labels" 2>/dev/null || true)

        if [ ! -e "$state_dir/.runner" ] || [ "$labels_wanted" != "$labels_current" ] || [ "$token_hash" != "$stored_hash" ]; then
          /bin/rm -f "$state_dir/.runner"
          ${lib.getExe runnerPkg} register --no-interactive \
            --instance ${lib.escapeShellArg cfg.url} \
            --token-file "$token_file" \
            --name ${lib.escapeShellArg instanceName} \
            --config ${runnerConfig}
          printf '%s' "$token_hash" > "$state_dir/.token-hash"
          printf '%s' "$labels_wanted" > "$state_dir/.labels"
        fi

        exec ${lib.getExe runnerPkg} daemon --config ${runnerConfig}
      '';

      agentEnv = {
        HOME = cfg.stateDir;
        USER = cfg.user;
        LOGNAME = cfg.user;
        PATH = runtimePath;
        SHELL = "${pkgs.bash}/bin/bash";
        CARGO_HOME = "${cfg.stateDir}/.cargo";
        RUSTUP_HOME = "${cfg.stateDir}/.rustup";
      }
      // lib.optionalAttrs (cfg.androidSdkDir != null) {
        ANDROID_HOME = cfg.androidSdkDir;
        ANDROID_SDK_ROOT = cfg.androidSdkDir;
        ANDROID_USER_HOME = "${cfg.stateDir}/.android";
      };

      agentPlist = pkgs.writeText "${agentLabel}.plist" (
        lib.generators.toPlist { escape = true; } {
          Label = agentLabel;
          LimitLoadToSessionType = "Background";
          ProgramArguments = [
            "/bin/sh"
            "-c"
            "/bin/wait4path /nix/store && exec ${lib.escapeShellArg (toString runnerLaunch)}"
          ];
          WorkingDirectory = cfg.stateDir;
          RunAtLoad = true;
          KeepAlive = true;
          ThrottleInterval = 10;
          ProcessType = "Background";
          StandardOutPath = "${logDir}/runner.stdout.log";
          StandardErrorPath = "${logDir}/runner.stderr.log";
          EnvironmentVariables = agentEnv;
        }
      );

      primerScript = pkgs.writeShellScript "gitea-runner-primer" ''
        set -euo pipefail
        domain="user/${toString cfg.uid}"
        if ! /bin/launchctl print "$domain/${agentLabel}" >/dev/null 2>&1; then
          /bin/launchctl bootstrap "$domain" ${lib.escapeShellArg agentPlistDst}
        fi
      '';

      sccachePruneScript = pkgs.writeShellScript "gitea-runner-sccache-prune" ''
        set -euo pipefail
        dir=${lib.escapeShellArg sccacheDir}
        [ -d "$dir" ] || exit 0
        max_bytes=$((${toString cfg.sccacheWebdav.maxSizeGiB} * 1024 * 1024 * 1024))
        target_bytes=$((${toString cfg.sccacheWebdav.targetSizeGiB} * 1024 * 1024 * 1024))
        total=$(${pkgs.coreutils}/bin/du -sb "$dir" | ${pkgs.coreutils}/bin/cut -f1)
        [ "$total" -le "$max_bytes" ] && exit 0
        while IFS=$'\t' read -r _atime size path; do
          [ -n "$path" ] || continue
          /bin/rm -f -- "$path"
          total=$((total - size))
          [ "$total" -le "$target_bytes" ] && break
        done < <(${pkgs.findutils}/bin/find "$dir" -type f -printf '%A@\t%s\t%p\n' | ${pkgs.coreutils}/bin/sort -n)
        ${pkgs.findutils}/bin/find "$dir" -mindepth 1 -type d -empty -delete
      '';

      cachePruneScript = pkgs.writeShellScript "gitea-runner-cache-prune" ''
        set -euo pipefail
        actcache=${lib.escapeShellArg "${cacheDir}/actcache"}
        if [ -d "$actcache" ]; then
          max_bytes=$((${toString cfg.cachePrune.actcacheMaxSizeGiB} * 1024 * 1024 * 1024))
          target_bytes=$((max_bytes * 80 / 100))
          total=$(${pkgs.coreutils}/bin/du -sb "$actcache" | ${pkgs.coreutils}/bin/cut -f1)
          if [ "$total" -gt "$max_bytes" ]; then
            while IFS=$'\t' read -r _atime size path; do
              [ -n "$path" ] || continue
              /bin/rm -f -- "$path"
              total=$((total - size))
              [ "$total" -le "$target_bytes" ] && break
            done < <(${pkgs.findutils}/bin/find "$actcache" -type f -printf '%A@\t%s\t%p\n' | ${pkgs.coreutils}/bin/sort -n)
            ${pkgs.findutils}/bin/find "$actcache" -mindepth 1 -type d -empty -delete
          fi
        fi

        dd=${lib.escapeShellArg "${cfg.stateDir}/Library/Developer/Xcode/DerivedData"}
        if [ -d "$dd" ] && ! /usr/bin/pgrep -u ${lib.escapeShellArg cfg.user} -x xcodebuild >/dev/null 2>&1; then
          ${pkgs.findutils}/bin/find "$dd" -mindepth 1 -maxdepth 1 -type d \
            ! -name '*.noindex' ! -name 'SDKExplicitPrecompiledModules' \
            -mmin +$((${toString cfg.cachePrune.derivedDataMaxAgeDays} * 1440)) \
            -exec /bin/rm -rf -- {} +
        fi

        if [ -x /usr/bin/xcrun ] && ! /usr/bin/pgrep -u ${lib.escapeShellArg cfg.user} -iE 'xcodebuild|simctl|xctest' >/dev/null 2>&1; then
          /usr/bin/xcrun simctl shutdown all >/dev/null 2>&1 || true
          /usr/bin/xcrun simctl delete unavailable >/dev/null 2>&1 || true
          # Reap orphaned ephemeral CI simulators left behind by hard-killed jobs.
          while IFS= read -r udid; do
            [ -n "$udid" ] && /usr/bin/xcrun simctl delete "$udid" >/dev/null 2>&1 || true
          done < <(/usr/bin/xcrun simctl list devices -j 2>/dev/null | ${pkgs.jq}/bin/jq -r '.devices[][]? | select((.name // "") | test("-ci-")) | .udid' 2>/dev/null || true)
          sim_devices=${lib.escapeShellArg "${cfg.stateDir}/Library/Developer/CoreSimulator/Devices"}
          if [ -d "$sim_devices" ]; then
            max_sim_kib=$((${toString cfg.cachePrune.simulatorMaxDeviceGiB} * 1024 * 1024))
            for dev_dir in "$sim_devices"/*; do
              [ -d "$dev_dir" ] || continue
              dev_kib=$(${pkgs.coreutils}/bin/du -sk "$dev_dir" | ${pkgs.coreutils}/bin/cut -f1)
              if [ "$dev_kib" -ge "$max_sim_kib" ]; then
                /usr/bin/xcrun simctl erase "$(/usr/bin/basename "$dev_dir")" >/dev/null 2>&1 || true
              fi
            done
          fi
        fi
      '';
    in
    {
      options.my.giteaRunner = {
        enable = lib.mkEnableOption "Gitea Actions runner (isolated macOS Background user domain)";

        url = lib.mkOption {
          type = lib.types.str;
          example = "https://gitea.example.com";
          description = "Base URL of the Gitea instance the runner registers with.";
        };

        tokenSecret = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "gitea-runner-token";
          description = "sops key holding the raw runner registration token.";
        };

        labels = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [
            "macos-arm64:host"
            "macos-latest:host"
            "darwin:host"
          ];
          description = "Runner labels mapping `runs-on` values to host execution; changes trigger re-registration.";
        };

        capacity = lib.mkOption {
          type = lib.types.ints.positive;
          default = 1;
          description = "Maximum number of concurrent jobs the runner will execute.";
        };

        envs = lib.mkOption {
          type = lib.types.attrsOf lib.types.str;
          default = { };
          description = "Extra environment variables injected into every job.";
        };

        user = lib.mkOption {
          type = lib.types.str;
          default = "_gitea-runner";
          description = "Dedicated isolated macOS user running Gitea Actions jobs.";
        };

        group = lib.mkOption {
          type = lib.types.str;
          default = "_gitea-runner";
          description = "Dedicated macOS group for the Gitea runner user (isolated from staff/admin).";
        };

        uid = lib.mkOption {
          type = lib.types.int;
          default = 503;
          description = "UID for the hidden runner account (>= 501 for a standard user/<uid> launchd domain).";
        };

        gid = lib.mkOption {
          type = lib.types.int;
          default = 503;
          description = "GID for the dedicated runner group.";
        };

        stateDir = lib.mkOption {
          type = lib.types.str;
          default = "/private/var/lib/gitea-runner";
          description = "Private 0700 home, workdir, and cache root for the runner user. Uses the canonical /private/var path so git includeIf.gitdir rules written by actions/checkout match realpath on macOS.";
        };

        developerGroup = lib.mkOption {
          type = lib.types.bool;
          default = true;
          description = "Add the runner user to Apple's _developer group for xcodebuild test and lldb.";
        };

        androidSdkDir = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          description = "Optional shared read-only Android SDK root exported via ANDROID_HOME and ANDROID_SDK_ROOT.";
        };

        extraPackages = lib.mkOption {
          type = lib.types.listOf lib.types.package;
          default = [ ];
          description = "Extra Nix packages exposed on the runner's PATH.";
        };

        extraPathDirs = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [ ];
          description = "Additional binary directories appended to the runner PATH (e.g. /opt/homebrew/bin).";
        };

        sccacheWebdav = {
          enable = lib.mkEnableOption "local loopback WebDAV server for sccache across CI jobs";

          port = lib.mkOption {
            type = lib.types.port;
            default = 4227;
            description = "Loopback TCP port for the local sccache WebDAV server.";
          };

          maxSizeGiB = lib.mkOption {
            type = lib.types.ints.positive;
            default = 20;
            description = "High-water mark in GiB that triggers daily sccache pruning.";
          };

          targetSizeGiB = lib.mkOption {
            type = lib.types.ints.positive;
            default = 15;
            description = "Low-water mark in GiB pruned down to once maxSizeGiB is exceeded.";
          };
        };

        cachePrune = {
          enable = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Periodic prune of actcache, stale Xcode DerivedData, and idle or orphaned simulators.";
          };

          actcacheMaxSizeGiB = lib.mkOption {
            type = lib.types.ints.positive;
            default = 20;
            description = "High-water mark in GiB for runner actcache LRU pruning.";
          };

          derivedDataMaxAgeDays = lib.mkOption {
            type = lib.types.ints.positive;
            default = 2;
            description = "Remove runner Xcode DerivedData directories untouched for this many days.";
          };

          simulatorMaxDeviceGiB = lib.mkOption {
            type = lib.types.ints.positive;
            default = 2;
            description = "Erase idle runner CoreSimulator devices larger than this many GiB.";
          };
        };
      };

      config = lib.mkIf cfg.enable (
        lib.mkMerge [
          {
            assertions = [
              {
                assertion = cfg.tokenSecret != null;
                message = "my.giteaRunner.tokenSecret is unset; the runner cannot register with Gitea.";
              }
              {
                assertion =
                  (!cfg.sccacheWebdav.enable) || (cfg.sccacheWebdav.targetSizeGiB < cfg.sccacheWebdav.maxSizeGiB);
                message = "my.giteaRunner.sccacheWebdav.targetSizeGiB must be strictly less than maxSizeGiB.";
              }
            ];

            users = {
              knownGroups = [ cfg.group ];
              groups.${cfg.group}.gid = cfg.gid;
              knownUsers = [ cfg.user ];
              users.${cfg.user} = {
                inherit (cfg) uid gid;
                home = cfg.stateDir;
                createHome = false;
                isHidden = true;
                shell = "${pkgs.bash}/bin/bash";
                description = "Gitea Actions Runner";
              };
            };

            sops.secrets = lib.optionalAttrs (cfg.tokenSecret != null) {
              ${cfg.tokenSecret} = {
                owner = cfg.user;
                inherit (cfg) group;
                mode = "0400";
              };
            };

            system.activationScripts.users.text = lib.mkAfter (
              ''
                if /usr/sbin/dseditgroup -o checkmember -m ${lib.escapeShellArg cfg.user} staff >/dev/null 2>&1 \
                  || /usr/sbin/dseditgroup -o checkmember -m ${lib.escapeShellArg cfg.user} admin >/dev/null 2>&1; then
                  echo "giteaRunner: '${cfg.user}' must not belong to staff or admin." >&2
                  exit 1
                fi
              ''
              + lib.optionalString cfg.developerGroup ''
                /usr/sbin/dseditgroup -o edit -a ${lib.escapeShellArg cfg.user} -t user _developer
              ''
              + ''
                /usr/bin/install -d -m 0755 /private/var/lib
                /usr/bin/install -d -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                  ${lib.escapeShellArg cfg.stateDir} \
                  ${lib.escapeShellArg workDir} \
                  ${lib.escapeShellArg cacheDir} \
                  ${lib.escapeShellArg "${cacheDir}/actcache"} \
                  ${lib.escapeShellArg logDir} \
                  ${lib.escapeShellArg "${cfg.stateDir}/Library"} \
                  ${lib.escapeShellArg launchAgentsDir} \
                  ${lib.escapeShellArg "${cfg.stateDir}/.android"} \
                  ${lib.escapeShellArg "${cfg.stateDir}/.cargo"} \
                  ${lib.escapeShellArg "${cfg.stateDir}/.rustup"}
              ''
              + lib.optionalString cfg.sccacheWebdav.enable ''
                /usr/bin/install -d -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                  ${lib.escapeShellArg sccacheDir}
              ''
            );

            # Bootstrap the runner into user/<uid> (Background domain) at boot so
            # CoreSimulatorService works without an Aqua login session.
            launchd.daemons.gitea-runner-primer = {
              command = "${primerScript}";
              serviceConfig = {
                Label = "org.nixos.gitea-runner-primer";
                RunAtLoad = true;
                KeepAlive = false;
                StandardOutPath = "${logDir}/primer.log";
                StandardErrorPath = "${logDir}/primer.log";
              };
            };

            # Run after sops-install-secrets (mkAfter=1500) so token rotations take effect on switch.
            system.activationScripts.postActivation.text = lib.mkOrder 2000 ''
              dst=${lib.escapeShellArg agentPlistDst}
              domain="user/${toString cfg.uid}"
              changed=0
              if [ ! -f "$dst" ] || ! /usr/bin/cmp -s ${agentPlist} "$dst"; then
                /usr/bin/install -m 0644 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
                  ${agentPlist} "$dst"
                changed=1
              fi
              token_changed=0
              if [ -r ${lib.escapeShellArg tokenPath} ]; then
                cur_hash=$(/usr/bin/shasum -a 256 ${lib.escapeShellArg tokenPath} | /usr/bin/awk '{print $1}')
                old_hash=$(/bin/cat ${lib.escapeShellArg "${cfg.stateDir}/.token-hash"} 2>/dev/null || true)
                [ "$cur_hash" != "$old_hash" ] && token_changed=1
              fi
              if [ "$changed" -eq 1 ] || [ "$token_changed" -eq 1 ] || ! /bin/launchctl print "$domain/${agentLabel}" >/dev/null 2>&1; then
                if /bin/launchctl print "$domain/${agentLabel}" >/dev/null 2>&1; then
                  /bin/launchctl bootout "$domain/${agentLabel}" >/dev/null 2>&1 || true
                  for _ in $(/usr/bin/seq 1 40); do
                    /bin/launchctl print "$domain/${agentLabel}" >/dev/null 2>&1 || break
                    /bin/sleep 0.5
                  done
                fi
                bootstrapped=0
                for _ in $(/usr/bin/seq 1 10); do
                  if /bin/launchctl bootstrap "$domain" "$dst" >/dev/null 2>&1; then
                    bootstrapped=1
                    break
                  fi
                  /bin/sleep 0.5
                done
                if [ "$bootstrapped" -ne 1 ]; then
                  /bin/launchctl bootstrap "$domain" "$dst"
                fi
              fi
            '';
          }
          (lib.mkIf cfg.sccacheWebdav.enable {
            launchd.daemons.gitea-runner-sccache-webdav = {
              command = "${pkgs.dufs}/bin/dufs --bind 127.0.0.1 --port ${toString cfg.sccacheWebdav.port} --allow-all ${lib.escapeShellArg sccacheDir}";
              serviceConfig = {
                Label = "org.nixos.gitea-runner-sccache-webdav";
                UserName = cfg.user;
                GroupName = cfg.group;
                RunAtLoad = true;
                KeepAlive = true;
                ThrottleInterval = 5;
                ProcessType = "Background";
                StandardOutPath = "${logDir}/sccache-webdav.stdout.log";
                StandardErrorPath = "${logDir}/sccache-webdav.stderr.log";
              };
            };

            launchd.daemons.gitea-runner-sccache-prune = {
              command = "${sccachePruneScript}";
              serviceConfig = {
                Label = "org.nixos.gitea-runner-sccache-prune";
                UserName = cfg.user;
                GroupName = cfg.group;
                RunAtLoad = false;
                StartCalendarInterval = [
                  {
                    Hour = 4;
                    Minute = 15;
                  }
                ];
                LowPriorityIO = true;
                ProcessType = "Background";
                StandardOutPath = "${logDir}/sccache-prune.log";
                StandardErrorPath = "${logDir}/sccache-prune.log";
              };
            };
          })
          (lib.mkIf cfg.cachePrune.enable {
            launchd.daemons.gitea-runner-cache-prune = {
              command = "${cachePruneScript}";
              serviceConfig = {
                Label = "org.nixos.gitea-runner-cache-prune";
                UserName = cfg.user;
                GroupName = cfg.group;
                RunAtLoad = false;
                StartCalendarInterval =
                  map
                    (hour: {
                      Hour = hour;
                      Minute = 30;
                    })
                    [
                      0
                      4
                      8
                      12
                      16
                      20
                    ];
                LowPriorityIO = true;
                ProcessType = "Background";
                StandardOutPath = "${logDir}/cache-prune.log";
                StandardErrorPath = "${logDir}/cache-prune.log";
              };
            };
          })
        ]
      );
    };
}
