# Unified Nix configuration module for all platforms
{ inputs, ... }:
{
  flake.modules = {
    # NixOS Nix configuration
    nixos.base =
      {
        config,
        lib,
        pkgs,
        options,
        ...
      }:
      {
        imports = [
          inputs.home-manager.nixosModules.home-manager
          inputs.nix-index-database.nixosModules.nix-index
          inputs.determinate.nixosModules.default
        ];

        options.my.desktop.enable = lib.mkEnableOption "desktop workstation profile (GUI applications and roaming workstation defaults)";

        config = {
          system.stateVersion = "26.05";

          # Disable NixOS manual/options doc generation to avoid builtins.toFile warning
          # (options.json references store paths without proper context)
          documentation.nixos.enable = false;
          documentation.nixos.options.splitBuild = false;

          home-manager.backupFileExtension = "hm-back";

          # Resolve bare fleet hostnames via the router's DNS; tailnet
          # connections use explicit *.pp-ts names instead.
          networking.search = [ "home.arpa" ];

          # With systemd-resolved, the global search domains above also become
          # routing domains; resolved's compiled-in fallback (Cloudflare/Google)
          # would then answer *.home.arpa with NXDOMAIN. No fallback → queries
          # fall through to the LAN link's DHCP-provided DNS instead.
          services.resolved.settings.Resolve.FallbackDNS = [ ];

          # networkd ignores DHCP/RA-provided search domains (option 119 / DNSSL)
          # unless UseDomains is set; without a per-link domain, resolved won't
          # expand bare fleet hostnames
          systemd.network.config = {
            dhcpV4Config.UseDomains = true;
            dhcpV6Config.UseDomains = true;
          };

          environment.systemPackages = with pkgs; [
            ghostty.terminfo
            # Merged from former file-exploration + networkUtilities modules
            openssh
            fzf
            curl
            wget
            bandwhich
          ];

          nixpkgs = {
            overlays = builtins.attrValues (import ../../overlays { inherit inputs; });
            config = {
              allowUnfree = true;
              allowUnfreePredicate = _: true;
              allowBroken = true;
              permittedInsecurePackages =
                lib.optionals config.my.desktop.enable [
                  # TODO: drop once nixos-26.05 bumps bitwarden-desktop off EOL electron 39
                  "electron-39.8.10"
                ]
                ++ lib.optionals (config.services.immich.enable or false) [
                  # TODO: drop at the 26.11 bump (Immich 3). 26.05 only ships 2.7.5, which
                  # is end-of-life and flagged for CVE-2026-59258 / CVE-2026-82272.
                  # Scoped strictly to hosts enabling services.immich (pp-nas1).
                  "immich-2.7.5"
                ];
            };
          };

          # Every host gets every cache, so a package that first lands with a deploy is
          # downloaded rather than compiled under the previous generation's settings.
          nix.settings = {
            extra-substituters = [
              "https://nix-community.cachix.org"
              "https://cache.numtide.com"
            ];
            extra-trusted-public-keys = [
              "nix-community.cachix.org-1:mB9FSh9qf2dCimDSUo8Zy7bkq5CX+/rkCWyvRCYg3Fs="
              "niks3.numtide.com-1:DTx8wZduET09hRmMtKdQDxNNthLQETkc/yaX7M4qK0g="
            ];
          };

          programs.nh = {
            enable = true;
            clean = {
              enable = true;
              dates = "weekly";
              extraArgs = "--keep 5 --keep-since 7d --keep-one";
            };
          };

          # sudo prints its "usual lecture" the first time an account is asked for a password.
          security.sudo.extraConfig = "Defaults lecture = never";

          programs.ssh.knownHosts = lib.my.mkKnownHosts lib.my.sshHostKeys;

          programs.nix-ld = {
            enable = true;
            libraries =
              options.programs.nix-ld.libraries.default
              ++ (with pkgs; [
                dbus # libdbus-1.so.3
                fontconfig # libfontconfig.so.1
                freetype # libfreetype.so.6
                glib # libglib-2.0.so.0
                libGL # libGL.so.1
                libxkbcommon # libxkbcommon.so.0
                libX11 # libX11.so.6
                wayland
              ]);
          };
        };
      };

    # Darwin Nix configuration
    darwin.base =
      {
        config,
        lib,
        pkgs,
        ...
      }:
      let
        primaryUser = config.system.primaryUser;
        sshAllowUsers =
          lib.optional (primaryUser != null) primaryUser ++ lib.optional config.my.remoteDeploy.enable "root";
        primaryUserEsc = lib.escapeShellArg primaryUser;
        primaryUserHome =
          if
            config.users.users ? ${primaryUser} && (config.users.users.${primaryUser}.home or null) != null
          then
            config.users.users.${primaryUser}.home
          else
            "/Users/${primaryUser}";
        userLaunchAgents = lib.filter (f: f.enable) (lib.attrValues config.environment.userLaunchAgents);
        userLaunchdVars = lib.mapAttrsToList (
          name: value:
          "  launchctl asuser \"$primary_uid\" sudo --user=${primaryUserEsc} -- launchctl setenv ${lib.escapeShellArg name} ${lib.escapeShellArg (toString value)}"
        ) config.launchd.user.envVariables;
        userLaunchdActivation =
          target:
          let
            src = "${config.system.build.launchd}/user/Library/LaunchAgents/${target}";
            dst = "${primaryUserHome}/Library/LaunchAgents/${target}";
          in
          ''
            if ! diff ${lib.escapeShellArg src} ${lib.escapeShellArg dst} &> /dev/null; then
              if test -f ${lib.escapeShellArg dst}; then
                echo "reloading user service $(basename ${lib.escapeShellArg target} .plist)" >&2
                if [[ "$gui_active" -eq 1 ]]; then
                  launchctl asuser "$primary_uid" sudo --user=${primaryUserEsc} -- launchctl unload ${lib.escapeShellArg dst} || true
                fi
              else
                echo "creating user service $(basename ${lib.escapeShellArg target} .plist)" >&2
              fi
              if test -L ${lib.escapeShellArg dst}; then
                sudo --user=${primaryUserEsc} -- rm ${lib.escapeShellArg dst}
              fi
              sudo --user=${primaryUserEsc} -- cp -f ${lib.escapeShellArg src} ${lib.escapeShellArg dst}
              if [[ "$gui_active" -eq 1 ]]; then
                launchctl asuser "$primary_uid" sudo --user=${primaryUserEsc} -- launchctl load -w ${lib.escapeShellArg dst}
              else
                echo "gui/$primary_uid inactive; updated $(basename ${lib.escapeShellArg target} .plist) plist without loading" >&2
              fi
            fi
          '';
      in
      {
        imports = [
          inputs.home-manager.darwinModules.home-manager
          inputs.nix-index-database.darwinModules.nix-index
          inputs.determinate.darwinModules.default
        ];

        options.my = {
          desktop.enable = lib.mkEnableOption "desktop workstation profile (GUI applications and roaming workstation defaults)";
          remoteDeploy.enable = lib.mkEnableOption "key-only root SSH login (lib.my.deploySshKeys) and Nix PATH for remote deploy-rs activation";
        };

        config = {
          assertions = [
            {
              assertion = !config.my.remoteDeploy.enable || config.services.openssh.enable == true;
              message = "my.remoteDeploy.enable requires services.openssh.enable = true.";
            }
          ];

          home-manager.backupFileExtension = "hm-back";

          # Determinate's NixOS module substitutes from here already; on darwin it is only
          # trusted, so Determinate Nix itself compiled locally. Its keys are already trusted.
          determinateNix.customSettings = {
            extra-substituters = [
              "https://install.determinate.systems"
              # llm-agents' cache, here rather than with the tools so it is configured first.
              "https://cache.numtide.com"
            ];
            extra-trusted-public-keys = [ "niks3.numtide.com-1:DTx8wZduET09hRmMtKdQDxNNthLQETkc/yaX7M4qK0g=" ];
          };

          determinateNix.determinateNixd.garbageCollector.strategy = "automatic";

          # programs.nh.clean.enable asserts nix.enable, which Determinate disables.
          launchd.daemons.nh-clean = {
            command = "${lib.getExe pkgs.nh} clean all --keep 5 --keep-since 7d --keep-one";
            environment.PATH = "/nix/var/nix/profiles/default/bin:/usr/bin:/bin:/usr/sbin:/sbin";
            serviceConfig = {
              RunAtLoad = false;
              StartCalendarInterval = [
                {
                  Weekday = 7;
                  Hour = 3;
                  Minute = 15;
                }
              ];
              WorkingDirectory = "/var/root";
              LowPriorityIO = true;
              LowPriorityBackgroundIO = true;
              ProcessType = "Background";
            };
          };

          system = {
            stateVersion = 6;

            # Per-power-source sleep policy (nix-darwin's power.sleep.* is global
            # via systemsetup, so use pmset directly): sleep on battery, stay
            # awake with wake-on-LAN on AC. Reasserted on every activation;
            # System Settings toggles can drift it between rebuilds.
            activationScripts = {
              extraActivation.text = ''
                pmset -c sleep 0 womp 1
              '';

              # Sandboxed apps live under ~/Library/Containers, which TCC denies over SSH/non-FDA.
              userDefaults.text = lib.mkIf (primaryUser != null) (
                lib.mkAfter ''
                  if [[ "$(launchctl managername 2>/dev/null || true)" == Aqua ]] \
                    && /bin/launchctl print "gui/$(id -u -- ${primaryUserEsc})" >/dev/null 2>&1; then
                    _maccy_uid="$(id -u -- ${primaryUserEsc})"
                    _maccy_write() {
                      launchctl asuser "$_maccy_uid" sudo --user=${primaryUserEsc} -- defaults write org.p0deje.Maccy "$@"
                    }
                    if _maccy_write KeyboardShortcuts_popup -string '{"carbonModifiers":768,"carbonKeyCode":9}' 2>/dev/null; then
                      _maccy_write pasteByDefault -bool true
                      _maccy_write searchMode -string fuzzy
                      _maccy_write historySize -int 200
                      _maccy_write popupPosition -string cursor
                      _maccy_write showInStatusBar -bool false
                      _maccy_write ignoredApps -array "com.1password.1password"
                    else
                      echo "warning: skipping org.p0deje.Maccy defaults (sandbox container TCC denied)" >&2
                    fi
                  else
                    echo "skipping sandboxed org.p0deje.Maccy defaults (non-Aqua session)" >&2
                  fi
                ''
              );

              # Guard Aqua LaunchAgent loads when gui/$uid is inactive (headless switch
              # otherwise exits 134 trying to load Aqua plists into Background).
              userLaunchd.text =
                lib.mkIf
                  (primaryUser != null && (config.launchd.user.envVariables != { } || userLaunchAgents != [ ]))
                  (
                    lib.mkForce ''
                      # Set up user launchd services in ~/Library/LaunchAgents
                      echo "setting up user launchd services..."

                      primary_uid="$(id -u -- ${primaryUserEsc})"
                      gui_active=0
                      if /bin/launchctl print "gui/$primary_uid" >/dev/null 2>&1; then
                        gui_active=1
                      fi

                      ${lib.optionalString (userLaunchdVars != [ ]) ''
                        if [[ "$gui_active" -eq 1 ]]; then
                        ${lib.concatStringsSep "\n" userLaunchdVars}
                        else
                          echo "gui/$primary_uid inactive; skipping launchctl setenv" >&2
                        fi
                      ''}

                      ${lib.optionalString (userLaunchAgents != [ ]) ''
                        sudo --user=${primaryUserEsc} -- mkdir -p ${lib.escapeShellArg "${primaryUserHome}/Library/LaunchAgents"}
                      ''}
                      ${lib.concatMapStringsSep "\n" (attr: userLaunchdActivation attr.target) userLaunchAgents}

                      for f in /run/current-system/user/Library/LaunchAgents/*; do
                        [[ -e "$f" ]] || break
                        f=''${f#/run/current-system/user/Library/LaunchAgents/}

                        if [[ ! -e "${config.system.build.launchd}/user/Library/LaunchAgents/$f" ]]; then
                          echo "removing user service $(basename "$f" .plist)" >&2
                          if [[ "$gui_active" -eq 1 ]]; then
                            launchctl asuser "$primary_uid" sudo --user=${primaryUserEsc} -- launchctl unload ${lib.escapeShellArg "${primaryUserHome}/Library/LaunchAgents"}/"$f" || true
                          fi
                          if [[ -e ${lib.escapeShellArg "${primaryUserHome}/Library/LaunchAgents"}/"$f" ]]; then
                            sudo --user=${primaryUserEsc} -- rm -f ${lib.escapeShellArg "${primaryUserHome}/Library/LaunchAgents"}/"$f"
                          fi
                        fi
                      done
                    ''
                  );
            };

            defaults = {
              spaces.spans-displays = false;
              # universalaccess.reduceMotion = true;
              dock = {
                autohide = true;
                showhidden = true;
                mru-spaces = false;
                launchanim = false;
                persistent-apps = [
                  # Workspace 1: Term
                  "/Applications/Rex.app"
                  # Workspace 2: Web
                  "/Applications/Brave Browser.app"
                  # Workspace 3: Notes
                  "/Applications/Obsidian.app"
                  "/System/Applications/Notes.app"
                  # Workspace 4: IDE
                  "/Applications/Visual Studio Code.app"
                  # Workspace 5: Comms
                  # "/Applications/Slack.app"
                  # "/Applications/Microsoft Outlook.app"
                  # "/Applications/zoom.us.app"
                  # Workspace 6: Creative
                  "/Applications/GIMP.app"
                  "/Applications/Blender.app"
                  # "/Applications/REAPER.app"
                  # Workspace 7: Social
                  "/System/Applications/Messages.app"
                  "/Applications/Discord.app"
                  "/Applications/Element.app"
                  # Utils
                  "/System/Applications/System Settings.app"
                ];
              };
              finder = {
                AppleShowAllExtensions = true;
                QuitMenuItem = true;
              };
              NSGlobalDomain = {
                AppleKeyboardUIMode = 3;
                ApplePressAndHoldEnabled = false;
                AppleFontSmoothing = 1;
                InitialKeyRepeat = 10;
                KeyRepeat = 1;
                "com.apple.mouse.tapBehavior" = 1;
                "com.apple.swipescrolldirection" = false;
              };
              trackpad = {
                Clicking = true;
                TrackpadThreeFingerDrag = false;
              };
              # Keep sandboxed apps out of CustomUserPreferences; TCC denies ~/Library/Containers writes over SSH.
              CustomUserPreferences = {
                # Leader Key keeps its actions in config.json (stowed from
                # home/Library/Application Support/), but the activation hotkey
                # and popup theme live in UserDefaults only.
                "com.brnbw.Leader-Key" = {
                  # ctrl-space: carbon controlKey (0x1000) + kVK_Space (49).
                  KeyboardShortcuts_navigate = ''{"carbonModifiers":4096,"carbonKeyCode":49}'';
                  theme = "cheater";
                  autoOpenCheatsheet = "always";
                };
                # Keep controller Home/Share buttons from opening macOS Games/Launchpad during streams.
                "com.apple.GameController" = {
                  bluetoothPrefsMenuLongPressAction = 0;
                  bluetoothPrefsShareLongPressSystemGestureMode = -1;
                };
              };
            };
          };

          security.pam.services.sudo_local = {
            enable = true;
            touchIdAuth = true;
            reattach = true;
          };
          # Keep Remote Login off by default on laptops; stationary Macs opt in
          # with `services.openssh.enable = true` and inherit key-only hardening.
          services.openssh = {
            enable = lib.mkDefault false;
            extraConfig = lib.mkIf (config.services.openssh.enable == true) (
              ''
                PasswordAuthentication no
                KbdInteractiveAuthentication no
                PermitRootLogin ${if config.my.remoteDeploy.enable then "prohibit-password" else "no"}
              ''
              + lib.optionalString (sshAllowUsers != [ ]) ''
                AllowUsers ${lib.concatStringsSep " " sshAllowUsers}
              ''
              + lib.optionalString config.my.remoteDeploy.enable ''
                SetEnv PATH=/nix/var/nix/profiles/default/bin:/run/current-system/sw/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
              ''
            );
          };

          users.users = lib.mkIf config.my.remoteDeploy.enable {
            root.openssh.authorizedKeys.keys = lib.my.deploySshKeys;
          };

          programs.ssh.knownHosts = lib.my.mkKnownHosts lib.my.sshHostKeys;
          homebrew = {
            enable = true;
            greedyCasks = true;
            taps = [
              {
                name = "nikitabobko/tap";
                trusted = true;
              }
            ];
            brews = [
              "xcode-build-server"
              "xcbeautify"
              "xcp"
              "uv"
              "docker"
              "docker-compose"
              "docker-credential-helper"
            ];
            casks = [
              "slack"
              "ghostty"
              "discord"
              "element"
              "visual-studio-code"
              "reaper"
              "brave-browser"
              "gimp"
              "xquartz"
              "obsidian"
              "aerospace"
              "leader-key"
              "maccy"
            ];
            onActivation = {
              autoUpdate = lib.mkDefault true;
              upgrade = lib.mkDefault true;
            };
          };

          # No Nix openssh here: macOS's ssh supports GSSAPI (Colima's ssh_config) and
          # UseKeychain, and overriding pkgs.openssh rebuilt everything that depends on it.
          environment.systemPackages = with pkgs; [ nh ];

          nixpkgs = {
            overlays = builtins.attrValues (import ../../overlays { inherit inputs; });
            config = {
              allowUnfree = true;
              allowUnfreePredicate = _: true;
              allowBroken = true;
            };
          };
        };
      };

    # Home Manager Nix configuration
    homeManager.base =
      {
        lib,
        pkgs,
        config,
        ...
      }:
      let
        homePrefix = if pkgs.stdenv.hostPlatform.isDarwin then "Users" else "home";
        dotfilesSync = pkgs.callPackage ../../pkgs/dotfiles-sync { };
        # Absent when the flake was built from a dirty tree; the sync then skips.
        deployedRev = inputs.self.rev or "";
      in
      {
        imports = [
          inputs.nix-index-database.homeModules.nix-index
        ];
        # User-level Nix configuration via Home Manager
        # Note: This configures the user's environment, not the system daemon
        manual.manpages.enable = false;

        xdg.enable = true;

        # Default programs
        programs = {
          home-manager.enable = true;
          pandoc.enable = true;
          gpg.enable = true;
          dircolors.enable = true;
          # nix-direnv restores TMPDIR after loading the dev shell; the stdlib
          # use_flake leaks nix-shell.XXXXXX, overflowing macOS's 104-byte
          # unix socket limit (direnv/direnv#1057).
          direnv = {
            enable = true;
            nix-direnv.enable = true;
          };
          atuin = {
            enable = true;
            daemon.enable = true;
          };
          zoxide.enable = true;
          nix-index-database.comma.enable = true;
          # vscode.enable = true;
        };

        # Run Atuin daemon in user/$uid so it starts at boot and on headless switches.
        launchd.agents.atuin-daemon =
          lib.mkIf (pkgs.stdenv.hostPlatform.isDarwin && config.programs.atuin.daemon.enable)
            {
              domain = "user";
            };

        # Configure user nixpkgs
        nixpkgs = {
          config = {
            allowUnfree = true;
            allowUnfreePredicate = _: true;
            allowBroken = true;
          };
        };

        home = {
          # User session variables
          sessionVariables = {
            NH_FLAKE = "${config.home.homeDirectory}/dotfiles/";
            SHELL = "${pkgs.zsh}/bin/zsh";
            LANG = "en_US.UTF-8";
            LC_ALL = "en_US.UTF-8";
            EDITOR = "nvim";
            VISUAL = "nvim";
            PAGER = "less";
            MANPAGER = "less -R --use-color -Dd+r -Du+b";
          };
          enableNixpkgsReleaseCheck = false;
          stateVersion = "26.05";
          homeDirectory = lib.mkDefault "/${homePrefix}/${config.home.username}";

          activation = {
            stowHome = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
              DOTFILES_DIR="${config.home.homeDirectory}/dotfiles"
              if [ ! -d "$DOTFILES_DIR" ]; then
                echo "Cloning dotfiles repo to $DOTFILES_DIR..."
                ${pkgs.git}/bin/git clone https://github.com/pperanich/dotfiles.git "$DOTFILES_DIR"
              fi
              run ${lib.getExe dotfilesSync} "$DOTFILES_DIR" "${deployedRev}" \
                || echo "dotfiles-sync failed; stowing the checkout as it is"
              pushd "$DOTFILES_DIR" >/dev/null
              # A folded directory sends every file an app writes there into the repo.
              ${pkgs.stow}/bin/stow --no-folding home
              popd >/dev/null
              DOTFILES_REAL=$(${pkgs.coreutils}/bin/realpath -m -- "$DOTFILES_DIR")

              # Stow keeps a link after its source file leaves the repo, and a
              # dangling link breaks anything that enumerates the directory:
              # lazy.nvim failed to load five removed plugin files under
              # lua/plugins. Check only the directories the repo manages, one
              # level deep, and remove links that point into this repo at a path
              # that no longer exists. Every other link is left alone.
              managed=("$HOME")
              home_prefix="$DOTFILES_DIR/home"
              while IFS= read -r -d "" dir; do
                managed+=("$HOME''${dir#"$home_prefix"}")
              done < <(${pkgs.findutils}/bin/find "$DOTFILES_DIR/home" -type d -print0)
              while IFS= read -r -d "" link; do
                if [ -e "$link" ]; then
                  continue
                fi
                points_to=$(readlink -- "$link")
                case $points_to in
                  /*) resolved=$points_to ;;
                  *) resolved=$(dirname -- "$link")/$points_to ;;
                esac
                target=$(${pkgs.coreutils}/bin/realpath -m -- "$resolved")
                case $target in
                  "$DOTFILES_REAL"/*)
                    echo "stow: removing dangling link $link"
                    ${pkgs.coreutils}/bin/rm -f -- "$link"
                    ;;
                esac
              done < <(${pkgs.findutils}/bin/find "''${managed[@]}" -maxdepth 1 -type l -print0 2>/dev/null)
            '';
          };

          # User-level packages that enhance Nix experience
          packages = with pkgs; [
            # Nix development tools
            nil # Nix LSP
            nixfmt # Nix formatter
            nix-tree # Explore Nix store dependencies
            nix-diff # Compare Nix derivations

            # Development environment tools
            devenv # Developer environments with Nix
          ];
        };
      };
  };
}
