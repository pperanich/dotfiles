# ~/.zshrc
# Exit early for non-interactive shells used by IDE agents.
[[ -n "$PAGER" && "$PAGER" == "head -n 10000 | cat" ]] && return

# ==============================================================================
# Main Zsh configuration file.
#
# Sections:
#   1. Plugin Management (zim)
#   2. Nix Environment
#   3. Shell Configuration
#   4. History Settings
#   5. Tool-specific Initializations
#   6. Keybindings
#   7. Local Customizations
# ==============================================================================

# ------------------------------------------------------------------------------
# 1. Plugin Management (zim)
# ------------------------------------------------------------------------------
# Zim plugin manager setup. See ~/.config/zsh/zimrc for the list of modules.

ZIM_CONFIG_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/zsh/zimrc"
ZIM_HOME="$HOME/.zim"
source "${XDG_CONFIG_HOME:-$HOME/.config}/zsh/powerlevel10k-config/p10k.zsh"

# Download zimfw plugin manager if missing (pinned release + SHA-256 verification).
if [[ ! -e "$ZIM_HOME/zimfw.zsh" ]]; then
  () {
    local zim_version="v1.21.0"
    local zim_sha256="8f631937bc6afdfdf26f91a8080dad86e84051f92bb1d91db8004dd1c3383cbd"
    local tmp_zim actual_sha256
    mkdir -p "$ZIM_HOME"
    tmp_zim="$(mktemp "$ZIM_HOME/zimfw.zsh.XXXXXX")" || return 1
    if ! curl -fsSL --proto '=https' --tlsv1.2 -o "$tmp_zim" \
        "https://github.com/zimfw/zimfw/releases/download/${zim_version}/zimfw.zsh"; then
      rm -f "$tmp_zim"
      print -u2 "ERROR: Failed to download zimfw ${zim_version}"
      return 1
    fi
    if command -v shasum >/dev/null 2>&1; then
      actual_sha256="$(shasum -a 256 "$tmp_zim" | awk '{print $1}')"
    elif command -v sha256sum >/dev/null 2>&1; then
      actual_sha256="$(sha256sum "$tmp_zim" | awk '{print $1}')"
    else
      rm -f "$tmp_zim"
      print -u2 "ERROR: Neither shasum nor sha256sum available to verify zimfw.zsh"
      return 1
    fi
    if [[ "$actual_sha256" != "$zim_sha256" ]]; then
      rm -f "$tmp_zim"
      print -u2 "ERROR: SHA-256 mismatch for zimfw.zsh (${zim_version}): expected ${zim_sha256}, got ${actual_sha256}"
      return 1
    fi
    mv -f "$tmp_zim" "$ZIM_HOME/zimfw.zsh"
  }
fi

# Per-user completions, where tools that follow the XDG layout install them (tma, and anything
# else using `installShellCompletion --cmd`). Must precede init.zsh, which runs compinit.
zdatadir="${XDG_DATA_HOME:-$HOME/.local/share}/zsh/site-functions"
[[ -d "$zdatadir" ]] && fpath=("$zdatadir" $fpath)
unset zdatadir

# Install missing modules, update init.zsh if config is newer, and initialize modules.
if [[ -e "$ZIM_HOME/zimfw.zsh" ]]; then
  if [[ ! "$ZIM_HOME/init.zsh" -nt "${ZIM_CONFIG_FILE:-${ZDOTDIR:-$HOME}/.zimrc}" ]]; then
    source "$ZIM_HOME/zimfw.zsh" init
  fi
  [[ -e "$ZIM_HOME/init.zsh" ]] && source "$ZIM_HOME/init.zsh"
fi


# ------------------------------------------------------------------------------
# 2. Nix Environment
# ------------------------------------------------------------------------------
# Setup for Nix package manager and Home Manager.

# Source Home Manager session variables, but only once.
if [[ -z "$__HM_ZSH_SESS_VARS_SOURCED" ]]; then
  if [[ -f "/etc/profiles/per-user/$USER/etc/profile.d/hm-session-vars.sh" ]]; then
    source "/etc/profiles/per-user/$USER/etc/profile.d/hm-session-vars.sh"
    export __HM_ZSH_SESS_VARS_SOURCED=1
  elif [[ -f "$HOME/.nix-profile/etc/profile.d/hm-session-vars.sh" ]]; then
    source "$HOME/.nix-profile/etc/profile.d/hm-session-vars.sh"
    export __HM_ZSH_SESS_VARS_SOURCED=1
  fi
fi

# Source Nix profiles.
if [[ -e /etc/profile.d/nix.sh ]]; then source /etc/profile.d/nix.sh; fi

# Add Nix profile completions to fpath.
export NIX_PROFILES="${NIX_PROFILES:-$HOME/.nix-profile}"
for profile in ${(z)NIX_PROFILES}; do
  fpath+=("$profile/share/zsh/site-functions" "$profile/share/zsh/$ZSH_VERSION/functions" "$profile/share/zsh/vendor-completions")
done

# Ensure terminfo database from Nix profile is available.
if [[ -d "$HOME/.nix-profile/share/terminfo" ]]; then
  export TERMINFO_DIRS="${TERMINFO_DIRS:+"$TERMINFO_DIRS:"}$HOME/.nix-profile/share/terminfo"
fi


# ------------------------------------------------------------------------------
# 3. Shell Configuration
# ------------------------------------------------------------------------------

# Set a fallback TERM if the current one is not recognized.
if ! infocmp -L "$TERM" >/dev/null 2>&1; then
  export TERM=xterm-256color
fi

# Resolve zsh installation prefix for HELPDIR.
_zsh_bin_path() {
  if command -v realpath >/dev/null; then
    realpath "$(command -v zsh)"
  elif command -v readlink >/dev/null; then
    readlink -f "$(command -v zsh)"
  else
    command -v zsh
  fi
}
ZSH_PREFIX=${$(_zsh_bin_path):h:h}
HELPDIR="$ZSH_PREFIX/share/zsh/$ZSH_VERSION/help"
unset -f _zsh_bin_path

# Set colors for ls.
if command -v dircolors >/dev/null; then
  if [[ -f "$HOME/.dir_colors" ]]; then
    eval "$(dircolors -b "$HOME/.dir_colors")"
  else
    eval "$(dircolors -b)"
  fi
fi

# Increase open file descriptor limit.
ulimit -n unlimited

# Zim's environment module enables extendedglob, where `#` is a glob operator;
# keep flake refs like `.#pp-router1` literal for the tools that take them.
alias nix='noglob nix' deploy='noglob deploy' nh='noglob nh'

# Helper function for port-forwarding over SSH.
pfwd() {
  local_host_port=${3:-$2}
  ssh -M -fNT -o ExitOnForwardFailure=yes -L "127.0.0.1:${local_host_port}:127.0.0.1:$2" "$1" &&
    print -P "%F{green}Forwarded → http://127.0.0.1:%f${local_host_port}"
}

# ------------------------------------------------------------------------------
# 4. History Settings
# ------------------------------------------------------------------------------
# Using XDG Base Directory Specification for history file.

HISTFILE="${XDG_STATE_HOME:-$HOME/.local/state}/zsh/history"
HISTSIZE=10000
SAVEHIST=10000

mkdir -p "$(dirname "$HISTFILE")"
setopt HIST_FCNTL_LOCK SHARE_HISTORY HIST_IGNORE_DUPS HIST_IGNORE_SPACE INC_APPEND_HISTORY HIST_REDUCE_BLANKS
unsetopt APPEND_HISTORY EXTENDED_HISTORY


# ------------------------------------------------------------------------------
# 5. Tool-specific Initializations
# ------------------------------------------------------------------------------
# These sections are guarded to only run if the command exists.

# Homebrew
if [[ -f /opt/homebrew/bin/brew ]]; then
  eval "$(/opt/homebrew/bin/brew shellenv)"
fi

# Micromamba
if command -v micromamba >/dev/null; then
  export MAMBA_EXE="$(command -v micromamba)"
  export MAMBA_ROOT_PREFIX="${MAMBA_ROOT_PREFIX:-$HOME/micromamba}"
  eval "$("$MAMBA_EXE" shell hook --shell zsh --prefix "$MAMBA_ROOT_PREFIX" 2>/dev/null)"
fi

# Helper hooks (fast initialization)
command -v command-not-found >/dev/null && source "$(command-not-found --print-shell-hook-path zsh 2>/dev/null)"
command -v direnv >/dev/null && eval "$(direnv hook zsh)"
command -v mise >/dev/null && eval "$(mise activate zsh)"
command -v atuin >/dev/null && eval "$(atuin init zsh --disable-up-arrow)"
command -v zoxide >/dev/null && eval "$(zoxide init zsh)"

# Ghostty terminal integration
if [[ -f "$HOME/.nix-profile/zsh/ghostty-integration" ]]; then
  source "$HOME/.nix-profile/zsh/ghostty-integration"
fi

# Load API keys from sops-nix if not already set.
#
# (N.) is null-glob plus regular-files-only, so a missing directory (any
# profile that does not import an apiKeys module) is silent rather than an error.
_secrets_dir="${XDG_CONFIG_HOME:-$HOME/.config}/sops-nix/secrets/api_keys"
for _f in "$_secrets_dir"/*(N.); do
  _name="${_f:t}"
  _var="${(U)_name}"
  [[ -z "${(@P)_var}" ]] && export "$_var"="$(<"$_f")"
done
unset _secrets_dir _f _name _var

# ------------------------------------------------------------------------------
# 6. Keybindings (ZLE)
# ------------------------------------------------------------------------------

if [[ $options[zle] == on ]]; then
  # Atuin portable keybindings for up/down arrow search.
  if command -v atuin >/dev/null && (( $+widgets[_atuin_up_search_widget] )); then
    bindkey "${terminfo[kcuu1]}" _atuin_up_search_widget
  fi
fi

# ------------------------------------------------------------------------------
# 7. Local Customizations
# ------------------------------------------------------------------------------
# Drop-ins from another stow package (a private repo's work-only shell
# functions), the way ~/.ssh/config includes config.d/*: each package adds its
# own file, so two packages never claim the same one. Drop-ins are symlinks
# (stow, home-manager), so (N-.) follows them: plain (.) would skip them all,
# and a dangling one is skipped instead of failing to source.
for _f in "$HOME"/.zshrc.d/*.zsh(N-.); do
  source "$_f"
done
unset _f

# For settings specific to this machine, written by hand and never stowed.
if [[ -f "$HOME/.zshrc.local" ]]; then
  source "$HOME/.zshrc.local"
fi
