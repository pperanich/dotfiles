#!/usr/bin/env bash
# Bash 3.2+ test suite for the bin/install.sh bootstrap shim.
# The Python installer logic is tested in pkgs/dotfiles-installer/tests/.

set -Eeuo pipefail

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
INSTALL_SH="$REPO_ROOT/bin/install.sh"

PASS=0
FAIL=0

pass() {
	PASS=$((PASS + 1))
	printf '  PASS  %s\n' "$1"
}

fail() {
	FAIL=$((FAIL + 1))
	printf '  FAIL  %s\n' "$1" >&2
	if [ -n "${2:-}" ]; then
		printf '        %s\n' "$2" >&2
	fi
}

assert_eq() {
	local actual="$1" expected="$2" label="$3"
	if [ "$actual" = "$expected" ]; then
		pass "$label"
	else
		fail "$label" "expected '$expected', got '$actual'"
	fi
}

assert_contains() {
	local haystack="$1" needle="$2" label="$3"
	case "$haystack" in
	*"$needle"*) pass "$label" ;;
	*) fail "$label" "output did not contain '$needle'" ;;
	esac
}

assert_not_contains() {
	local haystack="$1" needle="$2" label="$3"
	case "$haystack" in
	*"$needle"*) fail "$label" "output unexpectedly contained '$needle'" ;;
	*) pass "$label" ;;
	esac
}

make_stub() {
	local dir="$1" name="$2"
	mkdir -p "$dir"
	{
		printf '#!/usr/bin/env bash\nset -euo pipefail\n'
		cat
	} >"$dir/$name"
	chmod +x "$dir/$name"
}

# Build a PATH containing stub_dir plus standard tools, excluding any directory
# that provides a real `nix` binary so "missing nix" scenarios are deterministic.
path_without_nix() {
	local stub_dir="$1"
	local out="$stub_dir" dir IFS=':'
	for dir in $PATH; do
		if [ -n "$dir" ] && [ ! -x "$dir/nix" ]; then
			out="$out:$dir"
		fi
	done
	printf '%s\n' "$out"
}

TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT

printf 'Testing bin/install.sh shim (%s)\n' "$INSTALL_SH"

# 1. Syntax check under the running bash
if bash -n "$INSTALL_SH"; then
	pass "bash -n syntax check"
else
	fail "bash -n syntax check"
fi

# 2. --help documents key flags and exits 0
help_out="$("$INSTALL_SH" --help 2>&1)"
assert_contains "$help_out" "--prepare-darwin" "--help mentions --prepare-darwin"
assert_contains "$help_out" "--prepare-extra-files" "--help mentions --prepare-extra-files"
assert_contains "$help_out" "--host" "--help mentions --host"
assert_contains "$help_out" "--dry-run" "--help mentions --dry-run"

# 3. Unsupported OS fails fast
t3="$TMP_ROOT/t3"
make_stub "$t3/bin" "uname" <<'EOF'
echo "FreeBSD"
EOF
set +e
t3_out="$(PATH="$t3/bin:$PATH" "$INSTALL_SH" --dry-run 2>&1)"
t3_rc=$?
set -e
assert_eq "$t3_rc" "1" "unsupported OS exits 1"
assert_contains "$t3_out" "unsupported operating system: FreeBSD" "unsupported OS error message"

# 4. Darwin missing CLT: --dry-run reports missing without mutating; real run auto-installs via softwareupdate
t4="$TMP_ROOT/t4"
t4_sentinel="$t4/clt.sentinel"
t4_installed="$t4/clt.installed"
t4_log="$t4/calls.log"
make_stub "$t4/bin" "uname" <<'EOF'
if [ "${1:-}" = "-m" ]; then echo "arm64"; else echo "Darwin"; fi
EOF
cat >"$t4/bin/xcode-select" <<EOF
#!/usr/bin/env bash
set -euo pipefail
if [ "\${1:-}" = "-p" ]; then
	[ -f "$t4_installed" ] && { echo "/Library/Developer/CommandLineTools"; exit 0; }
	exit 2
fi
echo "xcode-select \$*" >>"$t4_log"
EOF
chmod +x "$t4/bin/xcode-select"
cat >"$t4/bin/softwareupdate" <<EOF
#!/usr/bin/env bash
set -euo pipefail
echo "softwareupdate \$*" >>"$t4_log"
if [ "\${1:-}" = "-l" ]; then
	[ -f "$t4_sentinel" ] || { echo "missing sentinel" >&2; exit 1; }
	cat <<'OUT'
Software Update Tool
   * Label: Command Line Tools for Xcode-15.3
       Title: Command Line Tools for Xcode, Version: 15.3
   * Label: Command Line Tools for Xcode-16.2
       Title: Command Line Tools for Xcode, Version: 16.2
OUT
	exit 0
fi
if [ "\${1:-}" = "-i" ]; then
	touch "$t4_installed"
	exit 0
fi
EOF
chmod +x "$t4/bin/softwareupdate"
cat >"$t4/bin/sudo" <<EOF
#!/usr/bin/env bash
set -euo pipefail
echo "sudo \$*" >>"$t4_log"
exec "\$@"
EOF
chmod +x "$t4/bin/sudo"
make_stub "$t4/bin" "curl" <<'EOF'
echo "curl-should-not-run" >&2
exit 99
EOF
make_stub "$t4/bin" "fake-installer" <<'EOF'
printf "ARGV:"
for a in ${1+"$@"}; do printf " [%s]" "$a"; done
printf "\n"
EOF
t4_path="$(path_without_nix "$t4/bin")"

set +e
t4_dry_out="$(INSTALL_NO_DEFAULT_PATHS=1 INSTALL_CLT_SENTINEL="$t4_sentinel" PATH="$t4_path" "$INSTALL_SH" --dry-run 2>&1)"
t4_dry_rc=$?
set -e
assert_eq "$t4_dry_rc" "0" "Darwin --dry-run without CLT/Nix exits 0"
assert_contains "$t4_dry_out" "dotfiles bootstrap (dry run)" "dry-run prints bootstrap header"
assert_contains "$t4_dry_out" "missing (will install)" "dry-run reports CLT missing"
assert_not_contains "$t4_dry_out" "curl-should-not-run" "dry-run never calls curl"
if [ ! -e "$t4_log" ] && [ ! -e "$t4_sentinel" ]; then
	pass "dry-run never invokes softwareupdate or touches sentinel"
else
	fail "dry-run never invokes softwareupdate or touches sentinel"
fi

# 4a. Headless softwareupdate installs latest CLT (16.2 > 15.3), removes sentinel, and hands off
make_stub "$t4/bin" "nix" <<'EOF'
echo "nix 2.28.0"
EOF
set +e
t4_ok_out="$(INSTALL_NO_DEFAULT_PATHS=1 INSTALL_CLT_SENTINEL="$t4_sentinel" INSTALL_BIN="$t4/bin/fake-installer" \
	PATH="$t4/bin:$PATH" "$INSTALL_SH" --yes 2>&1)"
t4_ok_rc=$?
set -e
assert_eq "$t4_ok_rc" "0" "Darwin auto-installs CLT via softwareupdate and hands off"
assert_contains "$(cat "$t4_log")" "sudo softwareupdate -i Command Line Tools for Xcode-16.2 --verbose" "selects latest CLT label via sort -V"
assert_contains "$t4_ok_out" "[--flake-dir] [$REPO_ROOT]" "hands off after CLT install"
if [ ! -e "$t4_sentinel" ]; then
	pass "removes CLT sentinel file after softwareupdate"
else
	fail "removes CLT sentinel file after softwareupdate"
fi

# 4b. Fallback to xcode-select --install when softwareupdate exposes no label
t4b="$TMP_ROOT/t4b"
t4b_log="$t4b/calls.log"
make_stub "$t4b/bin" "uname" <<'EOF'
if [ "${1:-}" = "-m" ]; then echo "arm64"; else echo "Darwin"; fi
EOF
cat >"$t4b/bin/xcode-select" <<EOF
#!/usr/bin/env bash
set -euo pipefail
if [ "\${1:-}" = "-p" ]; then exit 2; fi
echo "xcode-select \$*" >>"$t4b_log"
EOF
chmod +x "$t4b/bin/xcode-select"
make_stub "$t4b/bin" "softwareupdate" <<'EOF'
echo "No new software available."
EOF
set +e
t4b_out="$(INSTALL_NO_TTY=1 INSTALL_NO_DEFAULT_PATHS=1 INSTALL_CLT_SENTINEL="$t4b/sentinel" PATH="$t4b/bin:$PATH" "$INSTALL_SH" --yes </dev/null 2>&1)"
t4b_rc=$?
set -e
assert_eq "$t4b_rc" "1" "CLT fallback exits 1 when CLT still absent"
assert_contains "$t4b_out" "Xcode Command Line Tools are not installed" "CLT fallback reports actionable error"
assert_contains "$(cat "$t4b_log")" "xcode-select --install" "falls back to xcode-select --install"

# 4c. Linux with nix installed never touches xcode-select/softwareupdate and needs no curl
t4c="$TMP_ROOT/t4c"
make_stub "$t4c/bin" "uname" <<'EOF'
if [ "${1:-}" = "-m" ]; then echo "x86_64"; else echo "Linux"; fi
EOF
make_stub "$t4c/bin" "xcode-select" <<'EOF'
echo "xcode-select-called-on-linux" >&2
exit 99
EOF
make_stub "$t4c/bin" "nix" <<'EOF'
echo "nix (Nix) 2.28.0"
EOF
make_stub "$t4c/bin" "fake-installer" <<'EOF'
printf "LINUX_OK:"
for a in ${1+"$@"}; do printf " [%s]" "$a"; done
printf "\n"
EOF
# Construct a PATH with only basic POSIX tools + t4c/bin (no curl)
t4c_out="$(INSTALL_NO_DEFAULT_PATHS=1 INSTALL_BIN="$t4c/bin/fake-installer" PATH="$t4c/bin:$PATH" "$INSTALL_SH" 2>&1)"
assert_contains "$t4c_out" "LINUX_OK: [--flake-dir] [$REPO_ROOT] [--source-mode] [local]" "Linux local handoff skips Darwin CLT checks"
assert_not_contains "$t4c_out" "xcode-select-called-on-linux" "Linux never calls xcode-select"

# 5. Piped (curl|bash simulation) --dry-run in clone mode never clones or calls curl
t5="$TMP_ROOT/t5"
make_stub "$t5/bin" "uname" <<'EOF'
if [ "${1:-}" = "-m" ]; then echo "x86_64"; else echo "Linux"; fi
EOF
make_stub "$t5/bin" "curl" <<'EOF'
echo "curl-should-not-run" >&2
exit 99
EOF
t5_path="$(path_without_nix "$t5/bin")"

set +e
t5_out="$(INSTALL_NO_DEFAULT_PATHS=1 PATH="$t5_path" bash -s -- --dir "$t5/cloned" --dry-run <"$INSTALL_SH" 2>&1)"
t5_rc=$?
set -e
assert_eq "$t5_rc" "0" "piped clone --dry-run exits 0"
assert_contains "$t5_out" "(clone)" "piped --dry-run reports clone mode"
if [ ! -e "$t5/cloned" ]; then
	pass "piped --dry-run does not create clone directory"
else
	fail "piped --dry-run does not create clone directory"
fi

# 6. INSTALL_BIN handoff with ZERO args (Bash 3.2 set -u safety) and with user args
t6="$TMP_ROOT/t6"
make_stub "$t6/bin" "uname" <<'EOF'
if [ "${1:-}" = "-m" ]; then echo "arm64"; else echo "Darwin"; fi
EOF
make_stub "$t6/bin" "xcode-select" <<'EOF'
echo "/Library/Developer/CommandLineTools"
EOF
make_stub "$t6/bin" "nix" <<'EOF'
echo "nix 2.28.0"
EOF
make_stub "$t6/bin" "curl" <<'EOF'
exit 0
EOF
make_stub "$t6/bin" "fake-installer" <<'EOF'
printf "ARGV:"
for a in ${1+"$@"}; do printf " [%s]" "$a"; done
printf "\n"
EOF

t6_zero="$(INSTALL_NO_DEFAULT_PATHS=1 INSTALL_BIN="$t6/bin/fake-installer" PATH="$t6/bin:$PATH" "$INSTALL_SH" 2>&1)"
assert_contains "$t6_zero" "[--flake-dir] [$REPO_ROOT] [--source-mode] [local]" "zero-arg handoff passes flake-dir and source-mode"

t6_args="$(INSTALL_NO_DEFAULT_PATHS=1 INSTALL_BIN="$t6/bin/fake-installer" PATH="$t6/bin:$PATH" "$INSTALL_SH" --host pp-ms1 --prepare-darwin --yes 2>&1)"
assert_contains "$t6_args" "[--flake-dir] [$REPO_ROOT] [--source-mode] [local] [--repo]" "multi-arg handoff includes flake-dir, source-mode, and repo"
assert_contains "$t6_args" "[--host] [pp-ms1] [--prepare-darwin] [--yes]" "multi-arg handoff forwards all flags intact"

# 7. sync_repo: clone, clean fast-forward update, and dirty checkout preservation
t7="$TMP_ROOT/t7"
mkdir -p "$t7/origin-work"
git -C "$t7/origin-work" init --quiet -b main
git -C "$t7/origin-work" config user.name "Test"
git -C "$t7/origin-work" config user.email "test@example.com"
printf '{}\n' >"$t7/origin-work/flake.nix"
printf 'v1\n' >"$t7/origin-work/version.txt"
git -C "$t7/origin-work" add -A
git -C "$t7/origin-work" commit --quiet -m "chore: v1"
git clone --quiet --bare "$t7/origin-work" "$t7/origin.git"

make_stub "$t7/bin" "uname" <<'EOF'
if [ "${1:-}" = "-m" ]; then echo "x86_64"; else echo "Linux"; fi
EOF
make_stub "$t7/bin" "nix" <<'EOF'
echo "nix 2.28.0"
EOF
make_stub "$t7/bin" "curl" <<'EOF'
exit 0
EOF
make_stub "$t7/bin" "fake-installer" <<'EOF'
printf "ARGV:"
for a in ${1+"$@"}; do printf " [%s]" "$a"; done
printf "\n"
EOF

# 7a. Initial clone via piped shim
t7_clone="$(INSTALL_NO_DEFAULT_PATHS=1 INSTALL_BIN="$t7/bin/fake-installer" PATH="$t7/bin:$PATH" \
	bash -s -- --repo "$t7/origin.git" --dir "$t7/checkout" --ref main <"$INSTALL_SH" 2>&1)"
assert_contains "$t7_clone" "[--flake-dir] [$t7/checkout] [--source-mode] [clone]" "sync_repo clones and hands off"
assert_eq "$(cat "$t7/checkout/version.txt")" "v1" "cloned checkout contains v1"

# Advance upstream to v2
printf 'v2\n' >"$t7/origin-work/version.txt"
git -C "$t7/origin-work" add -A
git -C "$t7/origin-work" commit --quiet -m "chore: v2"
git -C "$t7/origin-work" push --quiet "$t7/origin.git" main

# 7b. Clean checkout fast-forwards to v2
t7_upd="$(INSTALL_NO_DEFAULT_PATHS=1 INSTALL_BIN="$t7/bin/fake-installer" PATH="$t7/bin:$PATH" \
	bash -s -- --repo "$t7/origin.git" --dir "$t7/checkout" --ref main <"$INSTALL_SH" 2>&1)"
assert_contains "$t7_upd" "[--flake-dir] [$t7/checkout] [--source-mode] [update]" "sync_repo updates clean checkout"
assert_eq "$(cat "$t7/checkout/version.txt")" "v2" "clean checkout fast-forwarded to v2"

# 7c. Dirty checkout is left untouched
printf 'local-edit\n' >"$t7/checkout/version.txt"
t7_dirty="$(INSTALL_NO_DEFAULT_PATHS=1 INSTALL_BIN="$t7/bin/fake-installer" PATH="$t7/bin:$PATH" \
	bash -s -- --repo "$t7/origin.git" --dir "$t7/checkout" --ref main <"$INSTALL_SH" 2>&1)"
assert_contains "$t7_dirty" "uncommitted changes" "dirty checkout warns"
assert_eq "$(cat "$t7/checkout/version.txt")" "local-edit" "dirty checkout content preserved"

printf '\nResults: %d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
