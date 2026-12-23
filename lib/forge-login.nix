# Git, tea and gh logins for Gitea and GitHub, shared by the Hermes coordinator and worker.
# Each caller declares the SOPS secrets itself, because their owner and mode differ.
{
  config,
  lib,
  pkgs,
  module,
  scriptPrefix,
}:
let
  cfg = config.my.${module};
  inherit (lib) mkOption types;

  giteaTokenPath = config.sops.secrets.${cfg.gitea.tokenSecret}.path;

  giteaCredentialHelper = pkgs.writeShellScript "${scriptPrefix}-gitea-credential-helper" ''
    set -euo pipefail
    [ "''${1:-}" = "get" ] || exit 0
    token_file=${lib.escapeShellArg giteaTokenPath}
    [ -r "$token_file" ] || exit 1
    printf 'username=%s\n' ${lib.escapeShellArg cfg.gitea.username}
    printf 'password=%s\n' "$(${pkgs.coreutils}/bin/tr -d '\r\n' < "$token_file")"
  '';

  teaConfigLines = [
    "logins:"
    "  - name: gitea"
    "    url: ${cfg.gitea.baseUrl}"
  ]
  ++ lib.optional (cfg.gitea.sshHost != null) "    ssh_host: ${cfg.gitea.sshHost}"
  ++ [
    "    token: ${config.sops.placeholder.${cfg.gitea.tokenSecret}}"
    "    default: true"
    "    user: ${cfg.gitea.username}"
  ];

  giteaGitLines =
    lib.optionals (cfg.gitea.rewriteFromUrl != null || cfg.gitea.sshHost != null) (
      [ "[url \"${cfg.gitea.baseUrl}/\"]" ]
      ++ lib.optional (cfg.gitea.rewriteFromUrl != null) "  insteadOf = ${cfg.gitea.rewriteFromUrl}/"
      ++ lib.optionals (cfg.gitea.sshHost != null) [
        "  insteadOf = git@${cfg.gitea.sshHost}:"
        "  insteadOf = ssh://git@${cfg.gitea.sshHost}/"
      ]
    )
    ++ [
      "[credential \"${cfg.gitea.baseUrl}\"]"
      "  helper ="
      "  helper = ${giteaCredentialHelper}"
    ];

  githubOwnerCases = lib.concatStringsSep "\n" (
    lib.mapAttrsToList (
      ownerName: ownerCfg:
      "  ${lib.toLower ownerName}) token_file=${
          lib.escapeShellArg config.sops.secrets.${ownerCfg.tokenSecret}.path
        } ;;"
    ) cfg.github.owners
  );

  githubDefaultTokenPath =
    if cfg.github.defaultOwner != null && cfg.github.owners ? ${cfg.github.defaultOwner} then
      config.sops.secrets.${cfg.github.owners.${cfg.github.defaultOwner}.tokenSecret}.path
    else
      "";

  githubEnvVars = lib.mapAttrs' (
    ownerName: ownerCfg:
    lib.nameValuePair (
      "HERMES_GITHUB_TOKEN_FILE_" + lib.toUpper (lib.replaceStrings [ "-" "." ] [ "_" "_" ] ownerName)
    ) config.sops.secrets.${ownerCfg.tokenSecret}.path
  ) cfg.github.owners;

  githubCredentialHelper = pkgs.writeShellScript "${scriptPrefix}-github-credential-helper" ''
    set -euo pipefail
    [ "''${1:-}" = "get" ] || exit 0
    path=""
    while IFS='=' read -r k v; do
      [ -z "$k" ] && break
      [ "$k" = "path" ] && path="$v"
    done
    path="''${path#/}"
    owner=$(printf '%s' "''${path%%/*}" | ${pkgs.coreutils}/bin/tr '[:upper:]' '[:lower:]')
    token_file=""
    case "$owner" in
    ${githubOwnerCases}
    esac
    [ -n "$token_file" ] || exit 0
    [ -r "$token_file" ] || exit 1
    printf 'username=%s\n' ${lib.escapeShellArg cfg.github.username}
    printf 'password=%s\n' "$(${pkgs.coreutils}/bin/tr -d '\r\n' < "$token_file")"
  '';

  githubGhWrapper = lib.hiPrio (
    pkgs.writeShellScriptBin "gh" ''
      set -euo pipefail
      gh_bin=${lib.escapeShellArg "${pkgs.gh}/bin/gh"}
      [ -z "''${GH_TOKEN:-}" ] && [ -z "''${GITHUB_TOKEN:-}" ] || exec "$gh_bin" "$@"
      repo_arg="" prev=""
      for arg in "$@"; do
        if [ "$prev" = "-R" ] || [ "$prev" = "--repo" ]; then repo_arg="$arg"; break; fi
        case "$arg" in
          --repo=*) repo_arg="''${arg#--repo=}"; break ;;
          -R?*) repo_arg="''${arg#-R}"; break ;;
          repos/*/*|/repos/*/*) if [ -z "$repo_arg" ]; then repo_arg="''${arg#/}"; repo_arg="''${repo_arg#repos/}"; fi ;;
          *github.com/*|*github.com:*) [ -z "$repo_arg" ] && repo_arg="$arg" ;;
          -*|.*|/*) ;;
          */*) [ "''${1:-}" = "repo" ] && [ -z "$repo_arg" ] && repo_arg="$arg" ;;
        esac
        prev="$arg"
      done
      [ -z "$repo_arg" ] && repo_arg="''${GH_REPO:-}"
      if [ -z "$repo_arg" ]; then
        origin_url=$(${pkgs.git}/bin/git remote get-url origin 2>/dev/null || true)
        case "$origin_url" in
          *github.com/*|*github.com:*) repo_arg="$origin_url" ;;
          *)
            for r in $(${pkgs.git}/bin/git remote 2>/dev/null || true); do
              u=$(${pkgs.git}/bin/git remote get-url "$r" 2>/dev/null || true)
              case "$u" in *github.com/*|*github.com:*) repo_arg="$u"; break ;; esac
            done
            ;;
        esac
      fi
      owner=""
      case "$repo_arg" in
        *github.com/*) owner="''${repo_arg#*github.com/}" ;;
        *github.com:*) owner="''${repo_arg#*github.com:}" ;;
        *://*) owner="" ;;
        */*) owner="$repo_arg" ;;
      esac
      owner=$(printf '%s' "''${owner%%/*}" | ${pkgs.coreutils}/bin/tr '[:upper:]' '[:lower:]')
      token_file=""
      if [ -z "$owner" ]; then
        token_file=${lib.escapeShellArg githubDefaultTokenPath}
      else
        case "$owner" in
        ${githubOwnerCases}
        esac
      fi
      [ -n "$token_file" ] && [ -r "$token_file" ] && GH_TOKEN="$(${pkgs.coreutils}/bin/tr -d '\r\n' < "$token_file")" exec "$gh_bin" "$@"
      exec "$gh_bin" "$@"
    ''
  );

  githubGitLines = [
    "[url \"https://github.com/\"]"
    "  insteadOf = git@github.com:"
    "  insteadOf = ssh://git@github.com/"
    "[credential \"https://github.com\"]"
    "  useHttpPath = true"
    "  helper ="
    "  helper = ${githubCredentialHelper}"
  ];
in
{
  inherit giteaTokenPath githubEnvVars githubGhWrapper;

  options = {
    gitea = {
      enable = lib.mkEnableOption "direct Gitea HTTPS authentication (git, tea, and API token file)";
      baseUrl = mkOption {
        type = types.strMatching "https://[^/ ]+";
        default = "https://${lib.my.homelab.giteaDev.domain}:${toString lib.my.homelab.giteaDev.port}";
        defaultText = lib.literalExpression ''"https://''${lib.my.homelab.giteaDev.domain}:''${toString lib.my.homelab.giteaDev.port}"'';
        description = "Dedicated Gitea HTTPS origin reachable through egress confinement.";
      };
      rewriteFromUrl = mkOption {
        type = types.nullOr (types.strMatching "https://[^/ ]+");
        default = "https://${lib.my.homelab.giteaDev.domain}";
        defaultText = lib.literalExpression ''"https://''${lib.my.homelab.giteaDev.domain}"'';
        description = "Optional standard Gitea HTTPS origin rewritten to baseUrl via git url.insteadOf.";
      };
      sshHost = mkOption {
        type = types.nullOr types.str;
        default = lib.my.homelab.giteaDev.domain;
        defaultText = lib.literalExpression "lib.my.homelab.giteaDev.domain";
        description = "Optional Gitea hostname rewritten from SSH remotes to baseUrl and registered as tea ssh_host.";
      };
      username = mkOption {
        type = types.strMatching "[A-Za-z0-9._-]+";
        default = "hermes-bot";
        description = "Gitea username paired with the scoped personal access token.";
      };
      tokenSecret = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "SOPS key holding the scoped Gitea personal access token.";
      };
    };

    github = {
      enable = lib.mkEnableOption "direct owner-scoped GitHub HTTPS authentication (git and gh)";
      username = mkOption {
        type = types.strMatching "[A-Za-z0-9._-]+";
        default = "pperanich";
        description = "GitHub username paired with fine-grained personal access tokens.";
      };
      owners = mkOption {
        type = types.attrsOf (
          types.submodule {
            options = {
              tokenSecret = mkOption {
                type = types.str;
                description = "SOPS key holding the fine-grained GitHub PAT for this owner or org.";
              };
            };
          }
        );
        default = { };
        description = "Per-owner GitHub fine-grained PAT mapping (keyed by GitHub owner/org name).";
      };
      defaultOwner = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Optional owner key used by gh when invoked outside a matching GitHub repository.";
      };
    };
  };

  assertions = [
    {
      assertion = (!cfg.gitea.enable) || (cfg.gitea.tokenSecret != null);
      message = "my.${module}.gitea.tokenSecret is unset; Gitea auth requires a scoped PAT secret.";
    }
    {
      assertion = (!cfg.github.enable) || (cfg.github.owners != { });
      message = "my.${module}.github.owners is empty; GitHub auth requires at least one owner PAT.";
    }
    {
      assertion =
        (!cfg.github.enable)
        || (cfg.github.defaultOwner == null)
        || (cfg.github.owners ? ${cfg.github.defaultOwner});
      message = "my.${module}.github.defaultOwner must match a key in my.${module}.github.owners.";
    }
  ];

  teaConfig = lib.concatStringsSep "\n" teaConfigLines + "\n";

  gitConfig =
    lib.optionalString (cfg.gitea.enable || cfg.github.enable) ''
      [credential]
        helper =
    ''
    + lib.optionalString cfg.gitea.enable (lib.concatStringsSep "\n" giteaGitLines + "\n")
    + lib.optionalString cfg.github.enable (lib.concatStringsSep "\n" githubGitLines + "\n");
}
