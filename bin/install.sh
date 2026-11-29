#!/usr/bin/env bash
#
# Zero-dependency bootstrap shim for the dotfiles flake (Bash 3.2+ safe).
#
#   Remote: curl -fsSL https://raw.githubusercontent.com/pperanich/dotfiles/main/bin/install.sh | bash
#   Local:  ./bin/install.sh
#
# Clones or updates the repo, installs Determinate Nix when missing, and hands
# off to `nix run <flake>#dotfiles-installer` (pkgs/dotfiles-installer/).

set -Eeuo pipefail

USER="${USER:-$(id -un)}"
HOME="${HOME:-$(cd ~ && pwd)}"
export USER HOME

REPO_URL="${DOTFILES_REPO:-https://github.com/pperanich/dotfiles.git}"
REPO_REF="${DOTFILES_REF:-main}"
CLONE_DIR="${DOTFILES_DIR:-$HOME/dotfiles}"
NIX_INSTALLER_URL="${NIX_INSTALLER_URL:-https://install.determinate.systems/nix}"
INSTALL_NO_DEFAULT_PATHS="${INSTALL_NO_DEFAULT_PATHS:-0}"
CLT_SENTINEL="${INSTALL_CLT_SENTINEL:-/tmp/.com.apple.dt.CommandLineTools.installondemand.in-progress}"
CLT_SENTINEL_CREATED=false

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != "dumb" ]; then
	C_RED=$'\033[0;31m'
	C_GREEN=$'\033[0;32m'
	C_YELLOW=$'\033[1;33m'
	C_BLUE=$'\033[0;34m'
	C_BOLD=$'\033[1m'
	C_RESET=$'\033[0m'
else
	C_RED='' C_GREEN='' C_YELLOW='' C_BLUE='' C_BOLD='' C_RESET=''
fi

log_info() { printf '%s[info]%s %s\n' "$C_GREEN" "$C_RESET" "$*" >&2; }
log_step() { printf '%s[step]%s %s\n' "$C_BLUE" "$C_RESET" "$*" >&2; }
log_warn() { printf '%s[warn]%s %s\n' "$C_YELLOW" "$C_RESET" "$*" >&2; }
log_error() { printf '%s[error]%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; }

on_error() { log_error "failed at line $1 (exit $2)"; }
cleanup() {
	if [ "$CLT_SENTINEL_CREATED" = true ]; then
		rm -f "$CLT_SENTINEL"
	fi
}
trap 'on_error "$LINENO" "$?"' ERR
trap cleanup EXIT

command_exists() { command -v "$1" >/dev/null 2>&1; }

have_tty() {
	[ "${INSTALL_NO_TTY:-0}" = "1" ] && return 1
	[ -e /dev/tty ] || return 1
	(
		trap - ERR
		exec 3<>/dev/tty
	) 2>/dev/null
}

reattach_tty_stdin() {
	[ -t 0 ] && return 0
	[ "${INSTALL_NO_TTY:-0}" = "1" ] && return 0
	# Prefer the real pty slave (/dev/ttysNNN) over /dev/tty: macOS kqueue
	# rejects /dev/tty with EINVAL, which breaks prompt_toolkit/questionary.
	local tty_dev=""
	if [ -t 2 ]; then
		tty_dev="$(tty <&2 2>/dev/null || true)"
	elif [ -t 1 ]; then
		{ tty_dev="$(tty <&3 2>/dev/null || true)"; } 3<&1
	fi
	if [ -n "$tty_dev" ] && [ -r "$tty_dev" ]; then
		exec <"$tty_dev"
		return 0
	fi
	if have_tty; then
		exec </dev/tty
	fi
}

confirm_prompt() {
	local question="$1" reply
	if [ "$opt_assume_yes" = true ]; then
		return 0
	fi
	if ! have_tty; then
		log_error "no terminal available to confirm ($question); re-run with --yes"
		exit 1
	fi
	printf '%s%s%s [y/N] ' "$C_BOLD" "$question" "$C_RESET" >/dev/tty
	read -r reply </dev/tty || reply=""
	case "$reply" in
	[yY] | [yY][eE][sS]) return 0 ;;
	*)
		log_info "aborted"
		exit 0
		;;
	esac
}

find_darwin_clt_label() {
	softwareupdate -l 2>/dev/null |
		awk '
			/^[[:space:]]*\*[[:space:]]+(Label:[[:space:]]*)?Command Line Tools/ {
				sub(/^[[:space:]]*\*[[:space:]]+(Label:[[:space:]]*)?/, "")
				sub(/[[:space:]]+$/, "")
				print
			}
		' |
		sort -V |
		tail -n 1
}

install_darwin_clt() {
	if command_exists xcode-select && xcode-select -p >/dev/null 2>&1; then
		return 0
	fi
	if ! command_exists xcode-select; then
		log_error "xcode-select was not found; install Xcode Command Line Tools manually"
		exit 1
	fi
	log_warn "Xcode Command Line Tools are not installed (required for git, Homebrew, and builds)"
	confirm_prompt "Install Xcode Command Line Tools now?"

	local label=""
	if command_exists softwareupdate; then
		log_step "Checking Apple Software Update for Xcode Command Line Tools"
		touch "$CLT_SENTINEL"
		CLT_SENTINEL_CREATED=true
		label="$(find_darwin_clt_label || true)"
		if [ -n "$label" ]; then
			log_step "Installing $label (headless via softwareupdate)"
			if [ "$(id -u)" -eq 0 ]; then
				softwareupdate -i "$label" --verbose
			elif have_tty; then
				{ sudo softwareupdate -i "$label" --verbose; } </dev/tty
			else
				sudo softwareupdate -i "$label" --verbose
			fi
		fi
		rm -f "$CLT_SENTINEL"
		CLT_SENTINEL_CREATED=false
	fi

	if xcode-select -p >/dev/null 2>&1; then
		log_info "Xcode Command Line Tools installed"
		return 0
	fi

	# Fallback when softwareupdate exposes no CLT label (e.g. macOS betas).
	log_step "Launching macOS Command Line Tools installer dialog (xcode-select --install)"
	xcode-select --install >/dev/null 2>&1 || true
	if ! have_tty; then
		log_error "Xcode Command Line Tools are not installed; finish installing and re-run"
		exit 1
	fi
	log_info "Complete the macOS installer dialog, then press Enter to continue..."
	local _unused=""
	read -r _unused </dev/tty || true

	if ! xcode-select -p >/dev/null 2>&1; then
		log_error "Xcode Command Line Tools still not detected; finish installing and re-run"
		exit 1
	fi
	log_info "Xcode Command Line Tools installed"
}

detect_os() {
	case "$(uname -s)" in
	Darwin*) printf 'darwin\n' ;;
	Linux*) printf 'linux\n' ;;
	esac
}

script_path() {
	local src="${BASH_SOURCE[0]:-}"
	case "$src" in
	'' | bash | sh | -* | /dev/fd/* | /proc/self/fd/*) return 0 ;;
	esac
	if [ -f "$src" ]; then
		printf '%s/%s\n' "$(cd "$(dirname "$src")" && pwd)" "$(basename "$src")"
	fi
}

load_nix_env() {
	command_exists nix && return 0
	if [ "$INSTALL_NO_DEFAULT_PATHS" != "1" ]; then
		local profile
		for profile in \
			/nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh \
			/nix/var/nix/profiles/default/etc/profile.d/nix.sh; do
			if [ -e "$profile" ]; then
				trap - ERR
				set +eu
				# shellcheck disable=SC1090
				. "$profile"
				set -eu
				trap 'on_error "$LINENO" "$?"' ERR
				break
			fi
		done
		if ! command_exists nix && [ -x /nix/var/nix/profiles/default/bin/nix ]; then
			PATH="/nix/var/nix/profiles/default/bin:$PATH"
			export PATH
		fi
	fi
	command_exists nix
}

install_nix() {
	if load_nix_env; then
		return 0
	fi
	if ! command_exists curl; then
		log_error "curl is required to install Determinate Nix"
		exit 1
	fi
	confirm_prompt "Install Determinate Nix and launch installer?"
	log_step "Installing Determinate Nix"
	curl --proto '=https' --tlsv1.2 -fsSL "$NIX_INSTALLER_URL" | sh -s -- install --no-confirm
	if ! load_nix_env; then
		log_error "Nix installed but 'nix' is still not on PATH; open a new shell and re-run"
		exit 1
	fi
	BOOTSTRAPPED=true
	log_info "Nix installed ($(nix --version))"
}

usage() {
	cat <<'EOF'
Bootstrap a Nix-based system configuration from this dotfiles flake.

Usage:
  install.sh [options]
  curl -fsSL https://raw.githubusercontent.com/pperanich/dotfiles/main/bin/install.sh | bash

Options:
  --host <name>                 Flake configuration to apply (default: local hostname)
  --home-only                   Apply standalone home-manager instead of the system config
  --prepare-extra-files <dir>   Generate <dir>/etc/ssh/ssh_host_ed25519_key (0600) and print
                                its age1... recipient for nixos-anywhere --extra-files
  --extra-files-dir <dir>       Alias for --prepare-extra-files <dir>
  --prepare-darwin              On a fresh Mac: set hostnames, generate local host/user SSH
                                and age keys (idempotent), and print public enrollment facts
  --dir <path>                  Where to clone the repo when not run from a checkout
  --ref <ref>                   Branch or tag to clone/update (default: main)
  --repo <url>                  Repository to clone (default: github.com/pperanich/dotfiles)
  --dry-run                     Print the plan and exit without changing anything
  -y, --yes                     Skip confirmation prompts
  -h, --help                    Show this help
EOF
}

OS=""
FLAKE_DIR=""
SOURCE_MODE=""
BOOTSTRAPPED=false
opt_dir=""
opt_repo=""
opt_assume_yes=false
opt_dry_run=false
opt_help=false

peek_args() {
	while [ $# -gt 0 ]; do
		case "$1" in
		--dir)
			opt_dir="${2:-}"
			[ -n "$opt_dir" ] || {
				log_error "--dir requires a value"
				exit 1
			}
			shift 2
			;;
		--ref)
			REPO_REF="${2:-}"
			[ -n "$REPO_REF" ] || {
				log_error "--ref requires a value"
				exit 1
			}
			shift 2
			;;
		--repo)
			REPO_URL="${2:-}"
			opt_repo="${2:-}"
			[ -n "$REPO_URL" ] || {
				log_error "--repo requires a value"
				exit 1
			}
			shift 2
			;;
		--dry-run)
			opt_dry_run=true
			shift
			;;
		-y | --yes)
			opt_assume_yes=true
			shift
			;;
		-h | --help)
			opt_help=true
			shift
			;;
		--host | --prepare-extra-files | --extra-files-dir)
			[ -n "${2:-}" ] || {
				log_error "$1 requires a value"
				exit 1
			}
			shift 2
			;;
		*)
			shift
			;;
		esac
	done
}

resolve_source() {
	if [ -n "$opt_dir" ]; then
		CLONE_DIR="$opt_dir"
	fi
	local self root
	self="$(script_path)"
	if [ -n "$self" ]; then
		root="$(cd "$(dirname "$self")/.." && pwd)"
		if [ -f "$root/flake.nix" ]; then
			FLAKE_DIR="$root"
			SOURCE_MODE="local"
			return 0
		fi
	fi
	FLAKE_DIR="$CLONE_DIR"
	if [ -d "$CLONE_DIR/.git" ]; then
		SOURCE_MODE="update"
	else
		SOURCE_MODE="clone"
	fi
}

sync_repo() {
	case "$SOURCE_MODE" in
	clone)
		if [ -e "$CLONE_DIR" ]; then
			log_error "$CLONE_DIR exists but is not a git checkout"
			exit 1
		fi
		log_step "Cloning $REPO_URL into $CLONE_DIR"
		git clone --branch "$REPO_REF" "$REPO_URL" "$CLONE_DIR"
		;;
	update)
		log_step "Updating existing checkout at $CLONE_DIR"
		if [ -n "$opt_repo" ]; then
			local origin
			origin="$(git -C "$CLONE_DIR" remote get-url origin 2>/dev/null || true)"
			if [ -n "$origin" ] && [ "$origin" != "$REPO_URL" ]; then
				log_warn "--repo is ignored for an existing checkout; it tracks $origin"
			fi
		fi
		if ! git -C "$CLONE_DIR" status --porcelain >/dev/null 2>&1; then
			log_error "cannot read git status in $CLONE_DIR"
			exit 1
		fi
		if [ -n "$(git -C "$CLONE_DIR" status --porcelain)" ]; then
			log_warn "uncommitted changes in $CLONE_DIR, leaving it untouched"
			return 0
		fi
		git -C "$CLONE_DIR" fetch --quiet origin "$REPO_REF"
		git -C "$CLONE_DIR" checkout --quiet "$REPO_REF"
		git -C "$CLONE_DIR" merge --ff-only --quiet "origin/$REPO_REF"
		;;
	esac
}

print_bootstrap_dry_run() {
	local nix_status="not installed (will install Determinate Nix)"
	if load_nix_env; then
		nix_status="$(nix --version)"
	fi
	printf '\n%sdotfiles bootstrap (dry run)%s\n\n' "$C_BOLD" "$C_RESET"
	printf '  %-10s %s (%s)\n' "Source" "$FLAKE_DIR" "$SOURCE_MODE"
	printf '  %-10s %s (%s)\n' "System" "$OS" "$(uname -m)"
	if [ "$OS" = darwin ]; then
		if command_exists xcode-select && xcode-select -p >/dev/null 2>&1; then
			printf '  %-10s %s\n' "CLT" "ok"
		else
			printf '  %-10s %s\n' "CLT" "missing (will install)"
		fi
	fi
	printf '  %-10s %s\n' "Nix" "$nix_status"
	printf '\n'
	log_info "dry run, nothing to do"
}

main() {
	peek_args ${1+"$@"}
	if [ "$opt_help" = true ]; then
		usage
		exit 0
	fi

	OS="$(detect_os)"
	if [ -z "$OS" ]; then
		log_error "unsupported operating system: $(uname -s)"
		exit 1
	fi

	resolve_source

	# Dry-run must never install CLT, clone, or install Nix when any is absent.
	if [ "$opt_dry_run" = true ]; then
		if [ "$SOURCE_MODE" = clone ] || ! load_nix_env; then
			print_bootstrap_dry_run
			exit 0
		fi
	else
		# On macOS, install Xcode CLT before git so /usr/bin/git never hits an opaque GUI trap.
		if [ "$OS" = darwin ]; then
			install_darwin_clt
		fi
		if [ "$SOURCE_MODE" != local ] && ! command_exists git; then
			log_error "required command not found: git"
			exit 1
		fi
		sync_repo
		install_nix
	fi

	local handoff=(--flake-dir "$FLAKE_DIR" --source-mode "$SOURCE_MODE" --repo "$REPO_URL")
	if [ "$BOOTSTRAPPED" = true ]; then
		handoff+=(--bootstrapped)
	fi

	# Reattach stdin after curl|bash so questionary, sudo, and YubiKey prompts
	# receive interactive input once the shim finishes reading the pipe.
	reattach_tty_stdin

	if [ -n "${INSTALL_BIN:-}" ]; then
		exec "$INSTALL_BIN" "${handoff[@]}" ${1+"$@"}
	fi
	exec nix run "${FLAKE_DIR}#dotfiles-installer" -- "${handoff[@]}" ${1+"$@"}
}

main ${1+"$@"}
