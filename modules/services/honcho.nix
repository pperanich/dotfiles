{ inputs, ... }:
{
  flake.modules.darwin.honcho =
    {
      config,
      lib,
      options,
      pkgs,
      ...
    }:
    let
      cfg = config.my.honcho;
      inherit (lib) mkOption types;

      configDir = "${cfg.homeDir}/.config/honcho";
      sharedDir = "${cfg.homeDir}/colima-shared/honcho";
      logDir = "${cfg.homeDir}/logs";
      composePath = "${configDir}/docker-compose.yml";
      initSqlPath = "${sharedDir}/init.sql";
      colimaSocket = "${cfg.homeDir}/.colima/${cfg.colimaProfile}/docker.sock";

      runtimePath =
        lib.makeBinPath [
          pkgs.colima
          pkgs.docker-client
          pkgs.docker-compose
          pkgs.docker-credential-helpers
          pkgs.curl
          pkgs.zstd
        ]
        + ":/usr/bin:/bin:/usr/sbin:/sbin";

      composeFile = (pkgs.formats.yaml { }).generate "honcho-docker-compose.yml" {
        services = {
          database = {
            image = cfg.postgresImage;
            restart = "unless-stopped";
            command = [
              "postgres"
              "-c"
              "max_connections=200"
            ];
            environment = {
              POSTGRES_DB = "postgres";
              POSTGRES_USER = "postgres";
              PGDATA = "/var/lib/postgresql/data/pgdata";
            };
            env_file = [ config.sops.templates."honcho-db.env".path ];
            volumes = [
              "${initSqlPath}:/docker-entrypoint-initdb.d/init.sql:ro"
              "honcho-pgdata:/var/lib/postgresql/data"
            ];
            healthcheck = {
              test = [
                "CMD-SHELL"
                "pg_isready -U postgres -d postgres"
              ];
              interval = "5s";
              timeout = "5s";
              retries = 5;
            };
          };

          redis = {
            image = cfg.redisImage;
            restart = "unless-stopped";
            volumes = [ "honcho-redis-data:/data" ];
            healthcheck = {
              test = [
                "CMD-SHELL"
                "redis-cli ping"
              ];
              interval = "5s";
              timeout = "5s";
              retries = 5;
            };
          };

          api = {
            inherit (cfg) image;
            restart = "unless-stopped";
            entrypoint = [
              "sh"
              "docker/entrypoint.sh"
            ];
            depends_on = {
              database.condition = "service_healthy";
              redis.condition = "service_healthy";
            };
            ports = [ "127.0.0.1:${toString cfg.port}:8000" ];
            env_file = [ config.sops.templates."honcho-app.env".path ];
            healthcheck = {
              test = [
                "CMD"
                "/app/.venv/bin/python"
                "-c"
                "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=2).read()"
              ];
              interval = "5s";
              timeout = "5s";
              retries = 5;
              start_period = "10s";
            };
          };

          deriver = {
            inherit (cfg) image;
            restart = "unless-stopped";
            entrypoint = [
              "/app/.venv/bin/python"
              "-m"
              "src.deriver"
            ];
            depends_on = {
              api.condition = "service_healthy";
              database.condition = "service_healthy";
              redis.condition = "service_healthy";
            };
            env_file = [ config.sops.templates."honcho-app.env".path ];
          };
        };

        volumes = {
          honcho-pgdata = { };
          honcho-redis-data = { };
        };
      };

      honchoStart = pkgs.writeShellScript "honcho-launchd-start" ''
        set -euo pipefail
        # compose=${composeFile} init=${inputs.honcho}/database/init.sql
        [ -S ${lib.escapeShellArg colimaSocket} ] || exit 1
        [ -r ${lib.escapeShellArg config.sops.templates."honcho-db.env".path} ] || exit 1
        [ -r ${lib.escapeShellArg config.sops.templates."honcho-app.env".path} ] || exit 1
        /bin/mkdir -p -m 0700 ${lib.escapeShellArg configDir} ${lib.escapeShellArg sharedDir}
        /usr/bin/install -m 0644 ${composeFile} ${lib.escapeShellArg composePath}
        /usr/bin/install -m 0644 ${inputs.honcho}/database/init.sql ${lib.escapeShellArg initSqlPath}
        export DOCKER_HOST=${lib.escapeShellArg "unix://${colimaSocket}"}
        ${pkgs.docker-compose}/bin/docker-compose -p honcho -f ${lib.escapeShellArg composePath} up -d --remove-orphans
        for _ in $(/usr/bin/seq 1 30); do
          if ${pkgs.curl}/bin/curl -fsS ${lib.escapeShellArg "http://127.0.0.1:${toString cfg.port}/health"} >/dev/null 2>&1; then
            exit 0
          fi
          /bin/sleep 2
        done
        echo "honcho: api did not become healthy on 127.0.0.1:${toString cfg.port}" >&2
        exit 1
      '';

      honchoBackup = pkgs.writeShellScript "honcho-pg-backup" ''
        set -euo pipefail
        [ -S ${lib.escapeShellArg colimaSocket} ] || exit 1
        [ -f ${lib.escapeShellArg composePath} ] || exit 1
        export DOCKER_HOST=${lib.escapeShellArg "unix://${colimaSocket}"}
        tmp=${lib.escapeShellArg "${cfg.backupDir}/honcho.sql.zst.tmp"}
        dst=${lib.escapeShellArg "${cfg.backupDir}/honcho.sql.zst"}
        trap 'rm -f "$tmp"' EXIT
        ${pkgs.docker-compose}/bin/docker-compose -p honcho -f ${lib.escapeShellArg composePath} \
          exec -T database pg_dump -U postgres postgres \
          | ${pkgs.zstd}/bin/zstd -q -c > "$tmp"
        /bin/chmod 0640 "$tmp"
        /bin/mv -f "$tmp" "$dst"
      '';
    in
    {
      options.my.honcho = {
        enable = lib.mkEnableOption "self-hosted Honcho memory server via Colima Docker Compose";
        user = mkOption {
          type = types.str;
          default = "honcho";
          description = "macOS user owning the target Colima profile and Honcho compose stack.";
        };
        group = mkOption {
          type = types.str;
          default = "staff";
          description = "macOS group owning Honcho SOPS env files and backup directory.";
        };
        homeDir = mkOption {
          type = types.str;
          default = "/var/lib/honcho";
          description = "Home directory containing .colima/<profile>/docker.sock and colima-shared.";
        };
        colimaProfile = mkOption {
          type = types.strMatching "[A-Za-z0-9._-]+";
          default = "default";
          description = "Colima profile name whose Docker socket runs Honcho containers.";
        };
        port = mkOption {
          type = types.port;
          default = 8000;
          description = "Loopback HTTP port for the Honcho API server.";
        };
        image = mkOption {
          type = types.str;
          default = "ghcr.io/plastic-labs/honcho:v3.8.0";
          description = "OCI image for Honcho API and deriver containers.";
        };
        postgresImage = mkOption {
          type = types.str;
          default = "pgvector/pgvector:pg15";
          description = "OCI image for Honcho PostgreSQL with pgvector.";
        };
        redisImage = mkOption {
          type = types.str;
          default = "redis:8.2";
          description = "OCI image for Honcho Redis cache.";
        };
        openaiApiKeySecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding the OpenAI API key for Honcho LLMs and 1536-dim embeddings.";
        };
        postgresPasswordSecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding the internal Honcho PostgreSQL password.";
        };
        jwtSecret = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = "SOPS key holding Honcho's AUTH_JWT_SECRET signing secret.";
        };
        backupDir = mkOption {
          type = types.str;
          default = "/var/backups/honcho";
          description = "Host directory where nightly compressed Honcho pg_dump backups are written.";
        };
      };

      config = lib.mkIf cfg.enable (
        {
          assertions = [
            {
              assertion = cfg.openaiApiKeySecret != null;
              message = "my.honcho.openaiApiKeySecret is unset; Honcho requires an LLM/embedding provider key.";
            }
            {
              assertion = cfg.postgresPasswordSecret != null;
              message = "my.honcho.postgresPasswordSecret is unset; refusing to boot Honcho database without a password.";
            }
            {
              assertion = cfg.jwtSecret != null;
              message = "my.honcho.jwtSecret is unset; AUTH_USE_AUTH=true requires AUTH_JWT_SECRET.";
            }
          ];

          sops = {
            secrets.${cfg.openaiApiKeySecret} = { };
            secrets.${cfg.postgresPasswordSecret} = { };
            secrets.${cfg.jwtSecret} = { };

            templates."honcho-db.env" = {
              owner = cfg.user;
              inherit (cfg) group;
              mode = "0400";
              content = ''
                POSTGRES_PASSWORD=${config.sops.placeholder.${cfg.postgresPasswordSecret}}
              '';
            };

            templates."honcho-app.env" = {
              owner = cfg.user;
              inherit (cfg) group;
              mode = "0400";
              content = ''
                DB_CONNECTION_URI=postgresql+psycopg://postgres:${
                  config.sops.placeholder.${cfg.postgresPasswordSecret}
                }@database:5432/postgres
                AUTH_USE_AUTH=true
                AUTH_JWT_SECRET=${config.sops.placeholder.${cfg.jwtSecret}}
                LLM_OPENAI_API_KEY=${config.sops.placeholder.${cfg.openaiApiKeySecret}}
                EMBEDDING_VECTOR_DIMENSIONS=1536
                CACHE_ENABLED=true
                CACHE_URL=redis://redis:6379/0?suppress=true
                VECTOR_STORE_TYPE=pgvector
                SENTRY_ENABLED=false
                TELEMETRY_ENABLED=false
              '';
            };
          };

          system.activationScripts.users.text = lib.mkAfter ''
            /usr/bin/install -d -m 0755 "$(/usr/bin/dirname ${lib.escapeShellArg cfg.backupDir})"
            /usr/bin/install -d -m 0750 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
              ${lib.escapeShellArg cfg.backupDir}
            /usr/bin/install -d -m 0700 -o ${lib.escapeShellArg cfg.user} -g ${lib.escapeShellArg cfg.group} \
              ${lib.escapeShellArg logDir}
          '';

          launchd.daemons.honcho = {
            command = "${honchoStart}";
            serviceConfig = {
              Label = "org.nixos.honcho";
              UserName = cfg.user;
              GroupName = cfg.group;
              WorkingDirectory = cfg.homeDir;
              RunAtLoad = true;
              KeepAlive.SuccessfulExit = false;
              ThrottleInterval = 30;
              ProcessType = "Background";
              EnvironmentVariables = {
                HOME = cfg.homeDir;
                USER = cfg.user;
                LOGNAME = cfg.user;
                COLIMA_PROFILE = cfg.colimaProfile;
                DOCKER_HOST = "unix://${colimaSocket}";
                PATH = runtimePath;
              };
              StandardOutPath = "${logDir}/honcho.stdout.log";
              StandardErrorPath = "${logDir}/honcho.stderr.log";
            };
          };

          launchd.daemons.honcho-backup = {
            command = "${honchoBackup}";
            serviceConfig = {
              Label = "org.nixos.honcho-backup";
              UserName = cfg.user;
              GroupName = cfg.group;
              WorkingDirectory = cfg.homeDir;
              StartCalendarInterval = [
                {
                  Hour = 1;
                  Minute = 30;
                }
              ];
              ProcessType = "Background";
              EnvironmentVariables = {
                HOME = cfg.homeDir;
                USER = cfg.user;
                LOGNAME = cfg.user;
                COLIMA_PROFILE = cfg.colimaProfile;
                DOCKER_HOST = "unix://${colimaSocket}";
                PATH = runtimePath;
              };
              StandardOutPath = "${logDir}/honcho-backup.stdout.log";
              StandardErrorPath = "${logDir}/honcho-backup.stderr.log";
            };
          };

          system.activationScripts.postActivation.text = lib.mkOrder 2000 ''
            if /bin/launchctl print system/org.nixos.honcho >/dev/null 2>&1; then
              /bin/launchctl kickstart -k system/org.nixos.honcho >/dev/null 2>&1 || true
            fi
          '';
        }
        // lib.optionalAttrs (options ? my.backup.googleDrive) {
          my.backup.googleDrive.paths = [ cfg.backupDir ];
        }
      );
    };
}
