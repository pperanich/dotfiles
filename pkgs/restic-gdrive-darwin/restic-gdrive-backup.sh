# shellcheck shell=bash
set -euo pipefail

umask 077

: "${RESTIC_REPOSITORY:?RESTIC_REPOSITORY is required}"
: "${RESTIC_PASSWORD_FILE:?RESTIC_PASSWORD_FILE is required}"
: "${RCLONE_CONFIG:?RCLONE_CONFIG is required}"
: "${RCLONE_SERVE_ARGS:?RCLONE_SERVE_ARGS is required}"

RESTIC_CACHE_DIR="${RESTIC_CACHE_DIR:-/var/cache/restic-gdrive}"
STATUS_FILE="${STATUS_FILE:-/var/log/restic-gdrive.status}"
PACK_SIZE_MIB="${PACK_SIZE_MIB:-128}"
INITIALIZE="${INITIALIZE:-0}"
CHECK_READ_DATA_SUBSET="${CHECK_READ_DATA_SUBSET:-2%}"
HEALTHCHECKS_PING_URL_FILE="${HEALTHCHECKS_PING_URL_FILE:-}"
SQLITE_BACKUP_DIR="${SQLITE_BACKUP_DIR:-/var/backups/sqlite}"
SQLITE_SNAPSHOT_TIMEOUT="${SQLITE_SNAPSHOT_TIMEOUT:-15m}"
SQLITE_SNAPSHOT_SPECS="${SQLITE_SNAPSHOT_SPECS:-}"
BACKUP_PATHS="${BACKUP_PATHS:-}"
BACKUP_EXCLUDES="${BACKUP_EXCLUDES:-}"
PRUNE_OPTS="${PRUNE_OPTS:-}"
LAUNCHER_APP_BUNDLE="${LAUNCHER_APP_BUNDLE:-/Library/Application Support/ResticGDriveBackup/ResticGDriveBackup.app}"
NOTIFY_CONSOLE="${NOTIFY_CONSOLE:-1}"
RESTIC_BIN="${RESTIC_BIN:-restic}"

export RESTIC_REPOSITORY RESTIC_PASSWORD_FILE RCLONE_CONFIG RESTIC_CACHE_DIR

install -d -m 0700 "$RESTIC_CACHE_DIR"

hc_url=""
if [ -n "$HEALTHCHECKS_PING_URL_FILE" ] && [ -r "$HEALTHCHECKS_PING_URL_FILE" ]; then
	hc_url="$(tr -d '[:space:]' <"$HEALTHCHECKS_PING_URL_FILE")"
	hc_url="${hc_url%/}"
fi

ping_healthchecks() {
	local suffix="${1:-}"
	if [ -n "$hc_url" ]; then
		printf 'url = "%s%s"\n' "$hc_url" "$suffix" |
			curl -fsS --max-time 10 --retry 2 --config - >/dev/null 2>&1 || true
	fi
}

write_status() {
	local code="$1"
	local ts="$2"
	local dir
	dir="$(dirname "$STATUS_FILE")"
	install -d -m 0755 "$dir"
	printf 'exit_code=%s\ntimestamp=%s\n' "$code" "$ts" >"${STATUS_FILE}.tmp"
	chmod 0644 "${STATUS_FILE}.tmp"
	mv "${STATUS_FILE}.tmp" "$STATUS_FILE"
}

notify_console_failure() {
	local code="$1"
	if [ "$NOTIFY_CONSOLE" != "1" ] || [ ! -x /usr/bin/osascript ]; then
		return 0
	fi
	local console_uid
	console_uid="$(/usr/bin/stat -f '%u' /dev/console 2>/dev/null || echo 0)"
	if [ "$console_uid" != "0" ]; then
		/bin/launchctl asuser "$console_uid" /usr/bin/osascript \
			-e "display notification \"restic-gdrive exited with code ${code}. Check /var/log/restic-gdrive.err.log and Full Disk Access.\" with title \"Restic Backup Failed\"" \
			>/dev/null 2>&1 || true
	fi
}

fail_run() {
	local code="$1"
	local msg="$2"
	local ts
	ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
	echo "restic-gdrive-backup: $msg (exit $code at $ts)" >&2
	write_status "$code" "$ts"
	ping_healthchecks "/$code"
	notify_console_failure "$code"
	exit "$code"
}

if [ ! -r "$RESTIC_PASSWORD_FILE" ] || [ ! -r "$RCLONE_CONFIG" ]; then
	fail_run 1 "required sops secret file missing or unreadable"
fi

ping_healthchecks "/start"

# Snapshot registered SQLite databases online before reading backup paths.
if [ -n "$SQLITE_SNAPSHOT_SPECS" ]; then
	specs=()
	while IFS= read -r line; do
		[ -n "$line" ] && specs+=("$line")
	done <<<"$SQLITE_SNAPSHOT_SPECS"
	if [ "${#specs[@]}" -gt 0 ]; then
		rc=0
		sqlite-snapshot --out-dir "$SQLITE_BACKUP_DIR" --timeout "$SQLITE_SNAPSHOT_TIMEOUT" -- "${specs[@]}" || rc=$?
		if [ "$rc" -ne 0 ]; then
			fail_run "$rc" "sqlite-snapshot failed"
		fi
	fi
fi

rclone_opt="rclone.args=${RCLONE_SERVE_ARGS}"

# Lock-free repository probe; never auto-init on a failed probe unless explicitly requested.
probe_rc=0
"$RESTIC_BIN" -o "$rclone_opt" cat config >/dev/null 2>&1 || probe_rc=$?
if [ "$probe_rc" -ne 0 ]; then
	if [ "$INITIALIZE" = "1" ]; then
		init_rc=0
		"$RESTIC_BIN" -o "$rclone_opt" init || init_rc=$?
		if [ "$init_rc" -ne 0 ]; then
			fail_run "$init_rc" "restic init failed"
		fi
	else
		fail_run "$probe_rc" "repository probe (cat config) failed and initialize=false; refusing to auto-init (initialize manually once or check OAuth/network)"
	fi
fi

paths=()
while IFS= read -r line; do
	[ -n "$line" ] && paths+=("$line")
done <<<"$BACKUP_PATHS"
if [ "${#paths[@]}" -eq 0 ]; then
	fail_run 2 "no backup paths configured"
fi

exclude_args=()
while IFS= read -r line; do
	[ -n "$line" ] && exclude_args+=("--exclude=$line")
done <<<"$BACKUP_EXCLUDES"

rc=0
"$RESTIC_BIN" -o "$rclone_opt" backup \
	--pack-size="$PACK_SIZE_MIB" \
	--exclude-caches \
	"${exclude_args[@]}" \
	-- \
	"${paths[@]}" || rc=$?

if [ "$rc" -ne 0 ]; then
	fail_run "$rc" "backup failed (exit 3 on TCC-protected dirs means ${LAUNCHER_APP_BUNDLE} needs Full Disk Access)"
fi

if [ -n "$PRUNE_OPTS" ]; then
	prune_args=()
	while IFS= read -r line; do
		# Split each retention option line ("--keep-daily 7") into flag + value.
		# shellcheck disable=SC2206
		[ -n "$line" ] && prune_args+=($line)
	done <<<"$PRUNE_OPTS"
	if [ "${#prune_args[@]}" -gt 0 ]; then
		rc=0
		"$RESTIC_BIN" -o "$rclone_opt" unlock || rc=$?
		if [ "$rc" -eq 0 ]; then
			"$RESTIC_BIN" -o "$rclone_opt" forget --prune "${prune_args[@]}" || rc=$?
		fi
		if [ "$rc" -ne 0 ]; then
			fail_run "$rc" "unlock/forget --prune failed"
		fi
	fi
fi

if [ -n "$CHECK_READ_DATA_SUBSET" ]; then
	rc=0
	"$RESTIC_BIN" -o "$rclone_opt" check --read-data-subset="$CHECK_READ_DATA_SUBSET" || rc=$?
	if [ "$rc" -ne 0 ]; then
		fail_run "$rc" "post-backup restic check failed"
	fi
fi

write_status 0 "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
ping_healthchecks ""
exit 0
