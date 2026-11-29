_: {
  flake.modules.darwin.colima =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.my.colima;
      # Inherit session variables so XDG_CONFIG_HOME, COLIMA_PROFILE, etc.
      # are baked into the plist, with no dependency on launchctl setenv ordering.
      inherit (config.system) primaryUser;
      homeDir = config.home-manager.users.${primaryUser}.home.homeDirectory;
      sessionVars = config.home-manager.users.${primaryUser}.home.sessionVariables;

      colimaArgs = [
        "start"
        "--foreground"
        "--save-config=false"
        "--ssh-config=false"
      ]
      ++ lib.optionals (cfg.cpus != null) [
        "--cpus"
        (toString cfg.cpus)
      ]
      ++ lib.optionals (cfg.memory != null) [
        "--memory"
        (toString cfg.memory)
      ]
      ++ lib.optionals (cfg.disk != null) [
        "--disk"
        (toString cfg.disk)
      ];

      # Wait for stowed colima.yaml so first switch never boots with $HOME RW
      # mounts or overwrites ~/.ssh/config; launchd retries after ThrottleInterval.
      colimaStart = pkgs.writeShellScript "colima-launchd-start" ''
        [ -f ${lib.escapeShellArg "${homeDir}/.config/colima/default/colima.yaml"} ] || exit 1
        /bin/mkdir -p -m 0700 ${lib.escapeShellArg "${homeDir}/colima-shared"}
        exec "${pkgs.colima}/bin/colima" ${lib.escapeShellArgs colimaArgs}
      '';
    in
    {
      options.my.colima = {
        cpus = lib.mkOption {
          type = lib.types.nullOr lib.types.int;
          default = null;
          description = "Override Colima VM CPU count (null uses colima.yaml default).";
        };
        memory = lib.mkOption {
          type = lib.types.nullOr lib.types.int;
          default = null;
          description = "Override Colima VM memory in GiB (null uses colima.yaml default).";
        };
        disk = lib.mkOption {
          type = lib.types.nullOr lib.types.int;
          default = null;
          description = "Override Colima VM disk size in GiB (null uses colima.yaml default).";
        };
      };

      config = {
        environment.systemPackages = [ pkgs.colima ];

        launchd.user.agents.colima = {
          serviceConfig = {
            ProgramArguments = [ "${colimaStart}" ];
            RunAtLoad = true;
            KeepAlive = {
              # Restart on unexpected failures, but allow a clean manual stop.
              SuccessfulExit = false;
            };
            ThrottleInterval = 30;
            WorkingDirectory = homeDir;
            EnvironmentVariables = sessionVars // {
              PATH =
                lib.makeBinPath [
                  pkgs.colima
                  pkgs.docker-client
                  pkgs.docker-compose
                  pkgs.docker-credential-helpers
                ]
                + ":/usr/bin:/bin:/usr/sbin:/sbin";
            };
            StandardOutPath = "${homeDir}/Library/Logs/colima.stdout.log";
            StandardErrorPath = "${homeDir}/Library/Logs/colima.stderr.log";
          };
        };
      };
    };
}
