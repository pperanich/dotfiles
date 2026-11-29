#!/usr/bin/env bash
# Sandboxed test suite for bin/install.sh.
# Runs directly (`./bin/tests/install-test.sh`) or via `nix build .#checks.<sys>.install-script-test`.

set -euo pipefail

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
INSTALL_SH="${REPO_ROOT}/bin/install.sh"

TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT

PASS=0
fail() {
	printf 'FAIL: %s\n' "$*" >&2
	exit 1
}
pass() {
	PASS=$((PASS + 1))
	printf 'PASS: %s\n' "$*"
}

assert_eq() {
	local actual="$1" expected="$2" msg="$3"
	[ "$actual" = "$expected" ] || fail "$msg (expected '$expected', got '$actual')"
}

assert_contains() {
	local haystack="$1" needle="$2" msg="$3"
	printf '%s' "$haystack" | grep -qF -- "$needle" || fail "$msg (missing '$needle' in: $haystack)"
}

assert_not_contains() {
	local haystack="$1" needle="$2" msg="$3"
	if printf '%s' "$haystack" | grep -qF -- "$needle"; then
		fail "$msg (unexpected '$needle')"
	fi
}

# --- 1. Syntax checks -----------------------------------------------------

bash -n "$INSTALL_SH" || fail "bash -n failed"
if [ -x /bin/bash ]; then
	/bin/bash -n "$INSTALL_SH" || fail "/bin/bash -n failed"
fi
pass "syntax check (bash -n)"

# --- 2. Pure helper & template rename unit tests --------------------------

(
	INSTALL_LIB_ONLY=1
	INSTALL_NO_DEFAULT_PATHS=1
	export INSTALL_LIB_ONLY INSTALL_NO_DEFAULT_PATHS
	# shellcheck disable=SC1090
	source "$INSTALL_SH"

	valid_name "pp-ms1" || fail "valid_name rejected pp-ms1"
	valid_name "my_host.1" || fail "valid_name rejected my_host.1"
	for bad in "" "." ".." "a/b" "a|b" "a&b" "a b"; do
		if valid_name "$bad"; then
			fail "valid_name accepted '$bad'"
		fi
	done

	assert_eq "$(sed_escape 'a&b|c\d')" 'a\&b\|c\\d' "sed_escape"
	assert_eq "$(HOME=/home/test expand_tilde '~')" "/home/test" "expand_tilde bare"
	# shellcheck disable=SC2088 # testing literal tilde expansion
	assert_eq "$(HOME=/home/test expand_tilde '~/sub/dir')" "/home/test/sub/dir" "expand_tilde subpath"
	assert_eq "$(HOME=/home/test expand_tilde '/abs/path')" "/abs/path" "expand_tilde absolute"

	# darwin_etc_conflicts: regular files only, filtered by built system etc/
	fake_etc="$TMP_ROOT/unit-etc"
	fake_sys="$TMP_ROOT/unit-sys"
	mkdir -p "$fake_etc/nix" "$fake_sys/etc/nix"
	printf 'custom\n' >"$fake_etc/nix/nix.custom.conf"
	printf 'rc\n' >"$fake_etc/bashrc"
	printf 'zp\n' >"$fake_etc/zprofile"
	ln -s /etc/static/zshrc "$fake_etc/zshrc"
	touch "$fake_sys/etc/nix/nix.custom.conf" "$fake_sys/etc/bashrc" "$fake_sys/etc/zshrc"

	export INSTALL_ETC_DIR="$fake_etc"
	all_conflicts="$(darwin_etc_conflicts)"
	assert_contains "$all_conflicts" "nix/nix.custom.conf" "unfiltered conflict nix.custom.conf"
	assert_contains "$all_conflicts" "zprofile" "unfiltered conflict zprofile"
	assert_not_contains "$all_conflicts" "zshrc" "symlinked zshrc must not conflict"

	filtered="$(darwin_etc_conflicts "$fake_sys")"
	assert_contains "$filtered" "nix/nix.custom.conf" "filtered conflict nix.custom.conf"
	assert_contains "$filtered" "bashrc" "filtered conflict bashrc"
	assert_not_contains "$filtered" "zprofile" "unmanaged zprofile must be ignored"
	pass "helper unit tests (valid_name, sed_escape, expand_tilde, darwin_etc_conflicts)"

	# --- 3. Template rename tests (dendritic + private, darwin + nixos) ---

	# dendritic darwin
	d1="$TMP_ROOT/tpl-dendritic-darwin"
	cp -R "$REPO_ROOT/templates/dendritic" "$d1"
	chmod -R u+w "$d1"
	template_rename_user "$d1" "alice" dendritic
	template_rename_machine "$d1" "darwin" "alice-ms1" "aarch64-darwin" dendritic
	[ -f "$d1/modules/users/alice.nix" ] || fail "dendritic user module missing"
	[ -f "$d1/home-profiles/alice/default.nix" ] || fail "dendritic home profile missing"
	[ -f "$d1/machines/darwin/alice-ms1/configuration.nix" ] || fail "dendritic darwin host missing"
	[ ! -d "$d1/machines/nixos" ] || fail "dendritic opposite class not removed"
	grep -q 'networking.hostName = "alice-ms1";' "$d1/machines/darwin/alice-ms1/configuration.nix" || fail "dendritic hostName"
	grep -q 'nixpkgs.hostPlatform = "aarch64-darwin";' "$d1/machines/darwin/alice-ms1/configuration.nix" || fail "dendritic hostPlatform"
	grep -q 'withSystem "aarch64-darwin"' "$d1/modules/flake-parts/home.nix" || fail "dendritic home.nix platform"
	grep -q '&alice-ms1' "$d1/sops/.sops.yaml" || fail "dendritic sops anchor"
	if grep -q 'example-nixos' "$d1/sops/.sops.yaml"; then fail "dendritic sops kept example-nixos"; fi

	# private darwin (flat machines/<host>/ layout)
	p1="$TMP_ROOT/tpl-private-darwin"
	cp -R "$REPO_ROOT/templates/private" "$p1"
	chmod -R u+w "$p1"
	private_rename "$p1" "github:alice/dotfiles"
	template_rename_user "$p1" "alice" private
	template_rename_machine "$p1" "darwin" "alice-ms1" "aarch64-darwin" private
	[ -f "$p1/modules/users/alice.nix" ] || fail "private darwin user module missing"
	[ -f "$p1/home-profiles/alice/default.nix" ] || fail "private darwin home profile missing"
	[ -f "$p1/machines/alice-ms1/configuration.nix" ] || fail "private darwin flat host missing"
	[ ! -d "$p1/machines/example-nixos" ] || fail "private darwin did not remove example-nixos"
	grep -q 'github:alice/dotfiles' "$p1/flake.nix" || fail "private upstream rename"
	grep -q '^    alice$' "$p1/machines/alice-ms1/configuration.nix" || fail "private darwin user import"
	grep -q 'my.alice.desktop = true;' "$p1/machines/alice-ms1/configuration.nix" || fail "private darwin my.<user>.desktop"
	grep -q 'networking.hostName = "alice-ms1";' "$p1/machines/alice-ms1/configuration.nix" || fail "private darwin hostName"
	if grep -q 'example' "$p1/machines/alice-ms1/configuration.nix"; then fail "private darwin leftover example"; fi

	# private nixos (flat machines/<host>/ layout + next steps path)
	p2="$TMP_ROOT/tpl-private-nixos"
	cp -R "$REPO_ROOT/templates/private" "$p2"
	chmod -R u+w "$p2"
	private_rename "$p2" "github:bob/dotfiles"
	template_rename_user "$p2" "bob" private
	template_rename_machine "$p2" "nixos" "bob-srv1" "x86_64-linux" private
	[ -f "$p2/machines/bob-srv1/configuration.nix" ] || fail "private nixos flat host missing"
	[ ! -d "$p2/machines/example-darwin" ] || fail "private nixos did not remove example-darwin"
	grep -q 'my.bob.desktop = false;' "$p2/machines/bob-srv1/configuration.nix" || fail "private nixos my.<user>.desktop"
	next_out="$(private_next_steps "$p2" nixos bob-srv1 github:bob/dotfiles true 2>/dev/null)"
	assert_contains "$next_out" "machines/bob-srv1/hardware-configuration.nix" "private_next_steps flat path"
	assert_not_contains "$next_out" "machines/nixos/bob-srv1" "private_next_steps stale nested path"
)
PASS=$((PASS + 2))
printf 'PASS: template scaffolding renames (dendritic + private, darwin + nixos)\n'

# --- 4. --help, invalid flags, and --prepare-extra-files ------------------

help_out="$("$INSTALL_SH" --help)"
assert_contains "$help_out" "--host <name>" "--help lists --host"
assert_contains "$help_out" "--prepare-extra-files" "--help lists --prepare-extra-files"

if "$INSTALL_SH" --definitely-unknown-flag >/dev/null 2>&1; then
	fail "unknown flag should fail"
fi

extra_dir="$TMP_ROOT/extra-files"
recip1="$("$INSTALL_SH" --host pp-ms1 --prepare-extra-files "$extra_dir" 2>"$TMP_ROOT/extra.err")"
case "$recip1" in
age1*) ;;
*) fail "--prepare-extra-files did not print age1 recipient: '$recip1'" ;;
esac
[ -f "$extra_dir/etc/ssh/ssh_host_ed25519_key" ] || fail "host private key missing"
[ -f "$extra_dir/etc/ssh/ssh_host_ed25519_key.pub" ] || fail "host public key missing"
# Re-running reuses the exact same key
recip2="$("$INSTALL_SH" --host pp-ms1 --prepare-extra-files "$extra_dir" 2>"$TMP_ROOT/extra2.err")"
assert_eq "$recip2" "$recip1" "--prepare-extra-files reuse idempotency"
assert_contains "$(cat "$TMP_ROOT/extra2.err")" "reusing existing host key" "reuse log message"
pass "CLI flags and --prepare-extra-files end-to-end"

# --- Helper to build isolated stubbed checkout & PATH ---------------------

setup_mock_env() {
	local name="$1"
	local env_dir="$TMP_ROOT/$name"
	mkdir -p "$env_dir/bin" "$env_dir/repo/bin" "$env_dir/repo/machines/pp-ms1" "$env_dir/home" "$env_dir/etc/nix" "$env_dir/etc/ssh"
	cp "$INSTALL_SH" "$env_dir/repo/bin/install.sh"
	chmod +x "$env_dir/repo/bin/install.sh"
	printf '{ }\n' >"$env_dir/repo/flake.nix"
	printf '{ }\n' >"$env_dir/repo/machines/pp-ms1/configuration.nix"
	: >"$env_dir/calls.log"

	# Minimal real utilities linked into the isolated PATH so host /opt/homebrew
	# or /run/current-system binaries never leak into tests.
	local util real_bin
	for util in awk bash basename cat chmod cp cut date dirname env grep head id ln mkdir mktemp mv rm sed sh touch tr; do
		real_bin="$(type -P "$util" || true)"
		if [ -n "$real_bin" ]; then
			ln -sf "$real_bin" "$env_dir/bin/$util"
		fi
	done

	cat >"$env_dir/bin/curl" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
	chmod +x "$env_dir/bin/curl"

	cat >"$env_dir/bin/sudo" <<EOF
#!/usr/bin/env bash
printf 'sudo %s\n' "\$*" >>"$env_dir/calls.log"
if [ "\${1:-}" = "-n" ] && [ "\${2:-}" = "true" ]; then
	exit 0
fi
if [ "\${1:-}" = "-v" ]; then
	exit 0
fi
exec "\$@"
EOF
	chmod +x "$env_dir/bin/sudo"

	printf '%s\n' "$env_dir"
}

write_darwin_stubs() {
	local env_dir="$1" clt_ok="$2" brew_ok="$3"
	cat >"$env_dir/bin/uname" <<'EOF'
#!/usr/bin/env bash
case "${1:-}" in
-s) printf 'Darwin\n' ;;
-m) printf 'arm64\n' ;;
*) printf 'Darwin\n' ;;
esac
EOF
	chmod +x "$env_dir/bin/uname"

	cat >"$env_dir/bin/scutil" <<'EOF'
#!/usr/bin/env bash
printf 'pp-ms1\n'
EOF
	chmod +x "$env_dir/bin/scutil"

	cat >"$env_dir/bin/xcode-select" <<EOF
#!/usr/bin/env bash
if [ "$clt_ok" = "1" ]; then
	printf '/Library/Developer/CommandLineTools\n'
	exit 0
fi
exit 2
EOF
	chmod +x "$env_dir/bin/xcode-select"

	if [ "$brew_ok" = "1" ]; then
		cat >"$env_dir/bin/brew" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
		chmod +x "$env_dir/bin/brew"
	fi

	cat >"$env_dir/bin/nix" <<EOF
#!/usr/bin/env bash
printf 'nix %s\n' "\$*" >>"$env_dir/calls.log"
case "\${1:-}" in
--version)
	printf 'nix (Determinate Nix) 2.28.0\n'
	;;
eval)
	case "\$*" in
	*"--expr 1"*) printf '1\n' ;;
	*"config.sops.secrets"*) printf '%s\n' "\${MOCK_SYS_SECRET_COUNT:-0}" ;;
	*"homebrew.enable"*) printf 'true\n' ;;
	*"sops.age.keyFile"*) printf '%s/.config/sops/age/keys.txt\n' "$env_dir/home" ;;
	*"extra-substituters"*) printf 'https://install.determinate.systems https://cache.numtide.com\n' ;;
	*"extra-trusted-public-keys"*) printf 'niks3.numtide.com-1:TESTKEY=\n' ;;
	*"builtins.currentSystem"*) printf 'aarch64-darwin\n' ;;
	*"darwinConfigurations"*"attrNames"*) printf 'pp-ml1\npp-ms1\n' ;;
	*) exit 1 ;;
	esac
	;;
build)
	out=""
	shift
	while [ \$# -gt 0 ]; do
		if [ "\$1" = "--out-link" ]; then
			out="\$2"
			shift 2
			continue
		fi
		shift
	done
	mkdir -p "$env_dir/built-system/etc/nix" "$env_dir/built-system/sw/bin"
	touch "$env_dir/built-system/etc/nix/nix.custom.conf" "$env_dir/built-system/etc/bashrc"
	cat >"$env_dir/built-system/sw/bin/darwin-rebuild" <<'DR'
#!/usr/bin/env bash
printf 'darwin-rebuild %s\n' "\$*" >>"\$MOCK_CALLS_LOG"
# Verify nix.custom.conf was already backed up before activation runs
if [ -f "\$INSTALL_ETC_DIR/nix/nix.custom.conf" ] && [ ! -L "\$INSTALL_ETC_DIR/nix/nix.custom.conf" ]; then
	echo "ERROR: nix.custom.conf was not moved aside before darwin-rebuild" >&2
	exit 99
fi
exit 0
DR
	chmod +x "$env_dir/built-system/sw/bin/darwin-rebuild"
	ln -sfn "$env_dir/built-system" "\$out"
	;;
esac
EOF
	chmod +x "$env_dir/bin/nix"
}

# --- 5. Darwin --dry-run diagnostics & --dir warning ----------------------

env_dry="$(setup_mock_env darwin-dry)"
write_darwin_stubs "$env_dry" 0 0
printf 'custom\n' >"$env_dry/etc/nix/nix.custom.conf"

dry_out="$(
	PATH="$env_dry/bin" \
		HOME="$env_dry/home" \
		USER="pperanich" \
		NO_COLOR=1 \
		INSTALL_NO_DEFAULT_PATHS=1 \
		INSTALL_ETC_DIR="$env_dry/etc" \
		INSTALL_ROSETTA_PATH="$env_dry/no-rosetta" \
		"$env_dry/repo/bin/install.sh" --dry-run --dir /tmp/ignored-dir 2>"$env_dry/stderr"
)"
assert_contains "$dry_out" "CLT: missing" "dry-run reports missing CLT"
assert_contains "$dry_out" "Rosetta: missing" "dry-run reports missing Rosetta"
assert_contains "$dry_out" "Homebrew: missing" "dry-run reports missing Homebrew"
assert_contains "$dry_out" "host-ssh: missing" "dry-run reports missing host ssh key"
assert_contains "$dry_out" "age-key: missing" "dry-run reports missing age key"
assert_contains "$dry_out" "etc-backup: nix/nix.custom.conf" "dry-run reports /etc conflict"
assert_contains "$(cat "$env_dry/stderr")" "--dir is ignored" "--dir warning on local checkout"

# Real run with missing CLT must fail fast
if PATH="$env_dry/bin" HOME="$env_dry/home" USER="pperanich" NO_COLOR=1 \
	INSTALL_NO_DEFAULT_PATHS=1 INSTALL_ETC_DIR="$env_dry/etc" \
	INSTALL_ROSETTA_PATH="$env_dry/no-rosetta" \
	"$env_dry/repo/bin/install.sh" --yes >"$env_dry/clt.out" 2>"$env_dry/clt.err"; then
	fail "missing CLT should fail non-dry-run"
fi
assert_contains "$(cat "$env_dry/clt.err")" "xcode-select --install" "missing CLT guidance"
pass "Darwin --dry-run diagnostics, --dir warning, and missing CLT fail-fast"

# --- 6. Darwin first-run bootstrap (pp-ms1 simulation) --------------------

env_boot="$(setup_mock_env darwin-boot)"
write_darwin_stubs "$env_boot" 1 1
touch "$env_boot/rosetta"
mkdir -p "$env_boot/home/.config/sops/age"
printf 'AGE-SECRET-KEY-TEST\n' >"$env_boot/home/.config/sops/age/keys.txt"
printf 'determinate\n' >"$env_boot/etc/nix/nix.custom.conf"
printf 'bashrc\n' >"$env_boot/etc/bashrc"
printf 'unmanaged\n' >"$env_boot/etc/zprofile"

if ! PATH="$env_boot/bin" \
	HOME="$env_boot/home" \
	USER="pperanich" \
	NO_COLOR=1 \
	MOCK_CALLS_LOG="$env_boot/calls.log" \
	INSTALL_NO_DEFAULT_PATHS=1 \
	INSTALL_ETC_DIR="$env_boot/etc" \
	INSTALL_ROSETTA_PATH="$env_boot/rosetta" \
	"$env_boot/repo/bin/install.sh" --host pp-ms1 --yes >"$env_boot/out" 2>"$env_boot/err"; then
	fail "Darwin first-run bootstrap failed: $(cat "$env_boot/err")"
fi

calls="$(cat "$env_boot/calls.log")"
assert_contains "$calls" "sudo $env_boot/bin/nix build" "first Darwin build runs via sudo"
assert_contains "$calls" "--option extra-substituters https://install.determinate.systems https://cache.numtide.com" "first Darwin build passes extra-substituters"
assert_contains "$calls" "--option extra-trusted-public-keys niks3.numtide.com-1:TESTKEY=" "first Darwin build passes extra-trusted-public-keys"
assert_contains "$calls" "darwin-rebuild switch --flake $env_boot/repo#pp-ms1" "darwin-rebuild switch invoked"
[ -f "$env_boot/etc/nix/nix.custom.conf.before-nix-darwin" ] || fail "nix.custom.conf not backed up"
[ -f "$env_boot/etc/bashrc.before-nix-darwin" ] || fail "bashrc not backed up"
[ -f "$env_boot/etc/zprofile" ] || fail "unmanaged zprofile should not be moved"
[ ! -e "$env_boot/etc/zprofile.before-nix-darwin" ] || fail "unmanaged zprofile must not get backup"
pass "Darwin first-run bootstrap (root build + substituters + /etc backup + sudo switch)"

# --- 7. Darwin fail-fast on missing home-manager sops age key -------------

env_nokey="$(setup_mock_env darwin-nokey)"
write_darwin_stubs "$env_nokey" 1 1
touch "$env_nokey/rosetta"

if PATH="$env_nokey/bin" HOME="$env_nokey/home" USER="pperanich" NO_COLOR=1 \
	MOCK_CALLS_LOG="$env_nokey/calls.log" \
	INSTALL_NO_DEFAULT_PATHS=1 INSTALL_ETC_DIR="$env_nokey/etc" \
	INSTALL_ROSETTA_PATH="$env_nokey/rosetta" \
	"$env_nokey/repo/bin/install.sh" --host pp-ms1 --yes >"$env_nokey/out" 2>"$env_nokey/err"; then
	fail "missing HM age key should fail fast"
fi
assert_contains "$(cat "$env_nokey/err")" "missing home-manager sops age key" "missing HM key message"
assert_not_contains "$(cat "$env_nokey/calls.log")" "nix build" "must fail before nix build"
pass "Darwin fail-fast on missing home-manager SOPS age key"

# --- 7b. Darwin fail-fast on missing system SSH host key ------------------

mkdir -p "$env_nokey/home/.config/sops/age"
printf 'AGE-SECRET-KEY-TEST\n' >"$env_nokey/home/.config/sops/age/keys.txt"
: >"$env_nokey/calls.log"
if PATH="$env_nokey/bin" HOME="$env_nokey/home" USER="pperanich" NO_COLOR=1 \
	MOCK_CALLS_LOG="$env_nokey/calls.log" MOCK_SYS_SECRET_COUNT=1 \
	INSTALL_NO_DEFAULT_PATHS=1 INSTALL_ETC_DIR="$env_nokey/etc" \
	INSTALL_ROSETTA_PATH="$env_nokey/rosetta" \
	"$env_nokey/repo/bin/install.sh" --host pp-ms1 --yes >"$env_nokey/ssh.out" 2>"$env_nokey/ssh.err"; then
	fail "missing system SSH host key should fail fast when host declares sops secrets"
fi
assert_contains "$(cat "$env_nokey/ssh.err")" "missing SSH host key" "missing host SSH key message"
assert_not_contains "$(cat "$env_nokey/calls.log")" "nix build" "must fail before nix build"
pass "Darwin fail-fast on missing system SSH host key"

# --- 8. Darwin re-run (darwin-rebuild already installed) ------------------

env_rerun="$(setup_mock_env darwin-rerun)"
write_darwin_stubs "$env_rerun" 1 1
touch "$env_rerun/rosetta"
mkdir -p "$env_rerun/home/.config/sops/age"
printf 'AGE-SECRET-KEY-TEST\n' >"$env_rerun/home/.config/sops/age/keys.txt"
cat >"$env_rerun/bin/darwin-rebuild" <<EOF
#!/usr/bin/env bash
printf 'installed-darwin-rebuild %s\n' "\$*" >>"$env_rerun/calls.log"
EOF
chmod +x "$env_rerun/bin/darwin-rebuild"

PATH="$env_rerun/bin" \
	HOME="$env_rerun/home" \
	USER="pperanich" \
	NO_COLOR=1 \
	INSTALL_NO_DEFAULT_PATHS=1 \
	INSTALL_ETC_DIR="$env_rerun/etc" \
	INSTALL_ROSETTA_PATH="$env_rerun/rosetta" \
	"$env_rerun/repo/bin/install.sh" --host pp-ms1 --yes >"$env_rerun/out" 2>"$env_rerun/err"

rerun_calls="$(cat "$env_rerun/calls.log")"
assert_contains "$rerun_calls" "sudo $env_rerun/bin/darwin-rebuild switch --flake $env_rerun/repo#pp-ms1" "re-run uses sudo darwin-rebuild"
assert_not_contains "$rerun_calls" "nix build" "re-run skips bootstrap nix build"
pass "Darwin re-run switches directly with installed darwin-rebuild"

# --- 9. Standalone home-manager system mismatch guard ---------------------

env_hm="$(setup_mock_env hm-mismatch)"
cat >"$env_hm/bin/uname" <<'EOF'
#!/usr/bin/env bash
case "${1:-}" in
-s) printf 'Linux\n' ;;
-m) printf 'aarch64\n' ;;
*) printf 'Linux\n' ;;
esac
EOF
chmod +x "$env_hm/bin/uname"
cat >"$env_hm/bin/hostname" <<'EOF'
#!/usr/bin/env bash
printf 'box\n'
EOF
chmod +x "$env_hm/bin/hostname"
cat >"$env_hm/bin/nix" <<'EOF'
#!/usr/bin/env bash
case "${1:-}" in
--version) printf 'nix 2.28.0\n' ;;
eval)
	case "$*" in
	*"--expr 1"*) printf '1\n' ;;
	*"homeConfigurations"*"attrNames"*) printf 'pperanich\n' ;;
	*"stdenv.hostPlatform.system"*) printf 'x86_64-linux\n' ;;
	*"builtins.currentSystem"*) printf 'aarch64-linux\n' ;;
	*) exit 1 ;;
	esac
	;;
esac
EOF
chmod +x "$env_hm/bin/nix"

if PATH="$env_hm/bin" HOME="$env_hm/home" USER="pperanich" NO_COLOR=1 \
	INSTALL_NO_DEFAULT_PATHS=1 \
	"$env_hm/repo/bin/install.sh" --home-only --yes >"$env_hm/out" 2>"$env_hm/err"; then
	fail "mismatched homeConfigurations system should fail"
fi
assert_contains "$(cat "$env_hm/err")" "is built for x86_64-linux, this machine is aarch64-linux" "home-manager arch mismatch error"
pass "home-manager system mismatch guard"

printf '\nAll %d install.sh test groups passed.\n' "$PASS"
