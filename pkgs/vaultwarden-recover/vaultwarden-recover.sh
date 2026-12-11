# shellcheck shell=bash
set -euo pipefail

umask 077

usage() {
	cat <<'EOF'
usage: vaultwarden-recover <export|serve|stage> [OPTIONS]

Restore a Vaultwarden Restic backup into an isolated workspace, verify SQLite
integrity, and either export the vault to Bitwarden files, serve a local
ephemeral Vaultwarden instance, or stage the restored data directory.

Subcommands:
  export   Start local Vaultwarden, log in with bw, and export personal + org vaults
  serve    Start local Vaultwarden on 127.0.0.1 until Ctrl-C (API + optional Web Vault)
  stage    Restore and verify the Vaultwarden data directory into --out-dir

Source & credential options:
  --sops-file PATH           SOPS file holding rclone config and restic password
  --rclone-secret-key KEY    SOPS key for rclone.conf (default: rclone-gdrive-conf)
  --password-secret-key KEY  SOPS key for restic password (default: restic-gdrive-password)
  --rclone-config PATH       Plaintext rclone.conf (alternative to --sops-file)
  --restic-password-file P   Plaintext restic password file (alternative to --sops-file)
  --repo URL                 Restic repository URL (default: rclone:<remote>:<path>)
  --remote-name NAME         rclone remote name (default: gdrive)
  --remote-path PATH         rclone folder path (default: restic-backups/<host>)
  --host NAME                Host name for default remote-path (inferred from --sops-file)
  --snapshot ID              Restic snapshot ID to restore (default: latest)
  --sqlite-path PATH         SQLite snapshot path inside backup (default: /var/backups/sqlite/vaultwarden.sqlite3)
  --data-path PATH           Vaultwarden data path inside backup (default: /var/lib/vaultwarden)

Recovery & server options:
  --strip-2fa                Clear twofactor rows in the restored DB copy (e.g. domain-bound WebAuthn)
  --keep-config-json         Keep restored config.json instead of scrubbing admin overrides
  --port PORT                Localhost port for serve/export (default: 8222)
  --web-vault-dir DIR        Enable Web Vault from DIR (defaults to $VAULTWARDEN_RECOVER_WEB_VAULT_DIR if set)

Export-only options:
  -o, --output DIR           Output directory (default: ./vaultwarden-export-YYYYMMDD-HHMMSS)
  --format FMT               encrypted_json (default), json, or csv
  --skip-attachments         Do not copy restored attachments/ into output directory

Stage-only options:
  --out-dir DIR              Target directory for staged Vaultwarden data (required for stage)
  --force                    Allow writing into a non-empty --out-dir

  -h, --help                 Show this help message
EOF
}

die() {
	echo "vaultwarden-recover: $*" >&2
	exit 1
}

require_arg() {
	local flag="$1"
	local remaining="$2"
	if [[ $remaining -lt 2 ]]; then
		die "option '$flag' requires an argument"
	fi
}

cmd="${1:-}"
case "$cmd" in
export | serve | stage)
	shift
	;;
-h | --help | help)
	usage
	exit 0
	;;
"")
	usage >&2
	exit 2
	;;
*)
	echo "vaultwarden-recover: unknown subcommand '$cmd'" >&2
	usage >&2
	exit 2
	;;
esac

sops_file=""
rclone_secret_key="rclone-gdrive-conf"
password_secret_key="restic-gdrive-password"
rclone_config=""
restic_password_file=""
repo=""
remote_name="gdrive"
remote_path=""
host_name=""
snapshot="latest"
sqlite_path="/var/backups/sqlite/vaultwarden.sqlite3"
data_path="/var/lib/vaultwarden"
strip_2fa=0
keep_config_json=0
port="8222"
web_vault_dir="${VAULTWARDEN_RECOVER_WEB_VAULT_DIR:-}"
output_dir=""
export_format="encrypted_json"
skip_attachments=0
stage_out_dir=""
force_stage=0

while [[ $# -gt 0 ]]; do
	case "$1" in
	--sops-file)
		require_arg "$1" "$#"
		sops_file="$2"
		shift 2
		;;
	--rclone-secret-key)
		require_arg "$1" "$#"
		rclone_secret_key="$2"
		shift 2
		;;
	--password-secret-key)
		require_arg "$1" "$#"
		password_secret_key="$2"
		shift 2
		;;
	--rclone-config)
		require_arg "$1" "$#"
		rclone_config="$2"
		shift 2
		;;
	--restic-password-file)
		require_arg "$1" "$#"
		restic_password_file="$2"
		shift 2
		;;
	--repo)
		require_arg "$1" "$#"
		repo="$2"
		shift 2
		;;
	--remote-name)
		require_arg "$1" "$#"
		remote_name="$2"
		shift 2
		;;
	--remote-path)
		require_arg "$1" "$#"
		remote_path="$2"
		shift 2
		;;
	--host)
		require_arg "$1" "$#"
		host_name="$2"
		shift 2
		;;
	--snapshot)
		require_arg "$1" "$#"
		snapshot="$2"
		shift 2
		;;
	--sqlite-path)
		require_arg "$1" "$#"
		sqlite_path="$2"
		shift 2
		;;
	--data-path)
		require_arg "$1" "$#"
		data_path="$2"
		shift 2
		;;
	--strip-2fa)
		strip_2fa=1
		shift
		;;
	--keep-config-json)
		keep_config_json=1
		shift
		;;
	--port)
		require_arg "$1" "$#"
		port="$2"
		shift 2
		;;
	--web-vault-dir)
		require_arg "$1" "$#"
		web_vault_dir="$2"
		shift 2
		;;
	-o | --output)
		require_arg "$1" "$#"
		output_dir="$2"
		shift 2
		;;
	--format)
		require_arg "$1" "$#"
		export_format="$2"
		shift 2
		;;
	--skip-attachments)
		skip_attachments=1
		shift
		;;
	--out-dir)
		require_arg "$1" "$#"
		stage_out_dir="$2"
		shift 2
		;;
	--force)
		force_stage=1
		shift
		;;
	-h | --help)
		usage
		exit 0
		;;
	*)
		die "unknown option '$1' (run --help for usage)"
		;;
	esac
done

case "$export_format" in
encrypted_json | json | csv) ;;
*)
	die "unsupported --format '$export_format'; expected encrypted_json, json, or csv"
	;;
esac

if ! [[ $port =~ ^[0-9]+$ ]] || [[ $port -lt 1 || $port -gt 65535 ]]; then
	die "invalid --port '$port'"
fi

if [[ $cmd == "stage" && -z $stage_out_dir ]]; then
	die "stage subcommand requires --out-dir DIR"
fi

if [[ $cmd != "export" ]]; then
	if [[ -n $output_dir || $skip_attachments -eq 1 || $export_format != "encrypted_json" ]]; then
		die "--output, --format, and --skip-attachments apply only to 'export'"
	fi
fi

if [[ $cmd != "stage" && ($force_stage -eq 1 || -n $stage_out_dir) ]]; then
	die "--out-dir and --force apply only to 'stage'"
fi

if [[ -n $web_vault_dir && ! -d $web_vault_dir ]]; then
	die "web vault directory not found: $web_vault_dir"
fi

if [[ -z $repo ]]; then
	if [[ -z $remote_path ]]; then
		if [[ -z $host_name && -n $sops_file ]]; then
			host_name=$(basename -- "$sops_file")
			host_name=${host_name%.yaml}
			host_name=${host_name%.yml}
		fi
		if [[ -z $host_name ]]; then
			die "specify --repo, --remote-path, --host, or --sops-file"
		fi
		remote_path="restic-backups/$host_name"
	fi
	repo="rclone:${remote_name}:${remote_path}"
fi

if [[ -z $sops_file && -z $restic_password_file ]]; then
	die "provide --sops-file or --restic-password-file"
fi

if [[ -n $sops_file && ! -f $sops_file ]]; then
	die "SOPS file not found: $sops_file"
fi
if [[ -n $rclone_config && ! -f $rclone_config ]]; then
	die "rclone config not found: $rclone_config"
fi
if [[ -n $restic_password_file && ! -f $restic_password_file ]]; then
	die "restic password file not found: $restic_password_file"
fi

if [[ $repo == rclone:* && -z $rclone_config && -z $sops_file ]]; then
	die "rclone repository '$repo' requires --sops-file or --rclone-config"
fi

tmp=$(mktemp -d "${TMPDIR:-/tmp}/vaultwarden-recover.XXXXXX")
chmod 0700 "$tmp"

vw_pid=""
bw_logged_in=0
export_pw=""
bw_session=""

cleanup() {
	set +e
	export_pw=""
	bw_session=""
	if [[ $bw_logged_in -eq 1 ]]; then
		bw --nointeraction logout >/dev/null 2>&1 || true
	fi
	if [[ -n $vw_pid ]] && kill -0 "$vw_pid" 2>/dev/null; then
		kill "$vw_pid" 2>/dev/null || true
		for _ in 1 2 3 4 5 6 7 8 9 10; do
			if ! kill -0 "$vw_pid" 2>/dev/null; then
				break
			fi
			sleep 0.2
		done
		if kill -0 "$vw_pid" 2>/dev/null; then
			kill -9 "$vw_pid" 2>/dev/null || true
		fi
		wait "$vw_pid" 2>/dev/null || true
	fi
	if [[ -n $tmp && -d $tmp ]]; then
		rm -rf "$tmp"
	fi
}
trap cleanup EXIT

if [[ -n $sops_file ]]; then
	if [[ -z $restic_password_file ]]; then
		restic_password_file="$tmp/restic-password"
		sops -d --extract "[\"$password_secret_key\"]" "$sops_file" >"$restic_password_file"
		chmod 0400 "$restic_password_file"
	fi
	if [[ -z $rclone_config && $repo == rclone:* ]]; then
		rclone_config="$tmp/rclone.conf"
		sops -d --extract "[\"$rclone_secret_key\"]" "$sops_file" >"$rclone_config"
		chmod 0400 "$rclone_config"
	fi
fi

restic_args=(-r "$repo" --password-file "$restic_password_file")
if [[ $repo == rclone:* ]]; then
	export RCLONE_CONFIG="$rclone_config"
	restic_args+=(-o "rclone.args=serve restic --stdio --tpslimit 8 --tpslimit-burst 8 --drive-chunk-size 128M")
fi

restore_dir="$tmp/restore"
stage_dir="$tmp/data"
mkdir -p "$restore_dir" "$stage_dir"

echo "Restoring snapshot '$snapshot' from $repo..." >&2
restic "${restic_args[@]}" restore "$snapshot" \
	--target "$restore_dir" \
	--include "$sqlite_path" \
	--include "$data_path"

restored_sqlite="$restore_dir/${sqlite_path#/}"
restored_data="$restore_dir/${data_path#/}"
if [[ ! -f $restored_sqlite ]]; then
	if [[ -f "$restored_data/db.sqlite3" ]]; then
		restored_sqlite="$restored_data/db.sqlite3"
	else
		die "snapshot did not contain '$sqlite_path' or '$data_path/db.sqlite3'"
	fi
fi

if [[ -d $restored_data ]]; then
	cp -a "$restored_data/." "$stage_dir/"
fi
chmod -R u+rwX "$stage_dir"
rm -f "$stage_dir"/db.sqlite3*
cp -f "$restored_sqlite" "$stage_dir/db.sqlite3"
chmod 0600 "$stage_dir/db.sqlite3"

integrity=$(sqlite3 "$stage_dir/db.sqlite3" 'PRAGMA integrity_check;')
if [[ $integrity != "ok" ]]; then
	die "SQLite integrity_check failed: $integrity"
fi
echo "SQLite integrity_check: ok" >&2

if [[ $keep_config_json -eq 0 && -e "$stage_dir/config.json" ]]; then
	rm -f "$stage_dir/config.json"
fi

if [[ $strip_2fa -eq 1 ]]; then
	has_twofactor=$(sqlite3 "$stage_dir/db.sqlite3" "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='twofactor';")
	if [[ $has_twofactor -eq 1 ]]; then
		removed=$(sqlite3 "$stage_dir/db.sqlite3" "SELECT count(*) FROM twofactor;")
		sqlite3 "$stage_dir/db.sqlite3" "DELETE FROM twofactor;"
		echo "Cleared $removed 2FA record(s) from restored database copy." >&2
	else
		echo "No twofactor table present; skipping --strip-2fa." >&2
	fi
fi

if [[ $cmd == "stage" ]]; then
	if [[ -e $stage_out_dir ]]; then
		if [[ ! -d $stage_out_dir ]]; then
			die "--out-dir exists and is not a directory: $stage_out_dir"
		fi
		existing=$(find "$stage_out_dir" -mindepth 1 -maxdepth 1 -print -quit)
		if [[ -n $existing && $force_stage -ne 1 ]]; then
			die "--out-dir is not empty (pass --force to overwrite): $stage_out_dir"
		fi
	else
		mkdir -p "$stage_out_dir"
	fi
	chmod 0700 "$stage_out_dir"
	cp -a "$stage_dir/." "$stage_out_dir/"
	echo "Staged verified Vaultwarden data directory at: $stage_out_dir"
	exit 0
fi

start_vaultwarden() {
	local vw_env=(
		"DATA_FOLDER=$stage_dir"
		"ROCKET_ADDRESS=127.0.0.1"
		"ROCKET_PORT=$port"
		"DOMAIN=http://127.0.0.1:$port"
		"SIGNUPS_ALLOWED=false"
		"INVITATIONS_ALLOWED=false"
		"SHOW_PASSWORD_HINT=false"
		"EXTENDED_LOGGING=false"
		"LOG_LEVEL=warn"
	)
	if [[ -n $web_vault_dir ]]; then
		vw_env+=("WEB_VAULT_ENABLED=true" "WEB_VAULT_FOLDER=$web_vault_dir")
	else
		vw_env+=("WEB_VAULT_ENABLED=false")
	fi

	env "${vw_env[@]}" vaultwarden >"$tmp/vaultwarden.log" 2>&1 &
	vw_pid=$!

	local ready=0
	for _ in $(seq 1 60); do
		if ! kill -0 "$vw_pid" 2>/dev/null; then
			break
		fi
		if curl -fsS "http://127.0.0.1:$port/alive" >/dev/null 2>&1; then
			ready=1
			break
		fi
		sleep 0.5
	done

	if [[ $ready -ne 1 ]]; then
		echo "vaultwarden failed to become ready on 127.0.0.1:$port. Log output:" >&2
		cat "$tmp/vaultwarden.log" >&2 || true
		exit 1
	fi
}

start_vaultwarden

if [[ $cmd == "serve" ]]; then
	echo "Vaultwarden recovery server listening on http://127.0.0.1:$port"
	if [[ -n $web_vault_dir ]]; then
		echo "Web Vault: enabled ($web_vault_dir)"
	else
		echo "Web Vault: disabled (API-only; connect Bitwarden Desktop/extension/bw to http://127.0.0.1:$port)"
	fi
	echo "Press Ctrl-C to stop and wipe the temporary workspace."

	trap 'exit 0' INT TERM
	wait "$vw_pid"
	exit 0
fi

# export subcommand
if [[ -z $output_dir ]]; then
	output_dir="./vaultwarden-export-$(date +%Y%m%d-%H%M%S)"
fi
mkdir -p "$output_dir"
chmod 0700 "$output_dir"

export BITWARDENCLI_APPDATA_DIR="$tmp/bw"
mkdir -p "$BITWARDENCLI_APPDATA_DIR"
unset BW_SESSION

bw --nointeraction config server "http://127.0.0.1:$port" >/dev/null

echo "Log in with your Vaultwarden email and master password (against http://127.0.0.1:$port):" >&2
bw_session=$(bw login --raw)
if [[ -z $bw_session ]]; then
	die "bw login did not return a session key"
fi
bw_logged_in=1

case "$export_format" in
encrypted_json)
	ext="json"
	if [[ ! -r /dev/tty ]]; then
		die "encrypted_json requires an interactive TTY to read the export password"
	fi
	while true; do
		printf 'Enter password to encrypt the export file(s): ' >/dev/tty
		IFS= read -r -s export_pw </dev/tty
		printf '\n' >/dev/tty
		if [[ -z $export_pw ]]; then
			echo "Export password cannot be empty." >/dev/tty
			continue
		fi
		printf 'Confirm export password: ' >/dev/tty
		IFS= read -r -s export_pw_confirm </dev/tty
		printf '\n' >/dev/tty
		if [[ $export_pw != "$export_pw_confirm" ]]; then
			echo "Passwords do not match; try again." >/dev/tty
			continue
		fi
		unset export_pw_confirm
		break
	done
	;;
json)
	ext="json"
	echo "WARNING: Exporting UNENCRYPTED plaintext JSON to $output_dir" >&2
	;;
csv)
	ext="csv"
	echo "WARNING: Exporting UNENCRYPTED plaintext CSV to $output_dir" >&2
	;;
esac

run_bw_export() {
	local out_file="$1"
	local org_id="${2:-}"
	local args=(
		--nointeraction
		--session "$bw_session"
		export
		--format "$export_format"
		--output "$out_file"
	)
	if [[ $export_format == "encrypted_json" ]]; then
		args+=(--password "$export_pw")
	fi
	if [[ -n $org_id ]]; then
		args+=(--organizationid "$org_id")
	fi
	bw "${args[@]}" >/dev/null
	chmod 0600 "$out_file"
}

personal_file="$output_dir/personal.$ext"
run_bw_export "$personal_file"
echo "Exported personal vault: $personal_file"

orgs_json=$(bw --nointeraction --session "$bw_session" list organizations)
org_count=$(printf '%s' "$orgs_json" | jq 'length')
if [[ $org_count -gt 0 ]]; then
	while IFS=$'\t' read -r org_id org_name; do
		slug=$(printf '%s' "$org_name" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9._-' '-' | sed 's/^-*//;s/-*$//')
		short_id=${org_id:0:8}
		org_file="$output_dir/org-${slug:-org}-${short_id}.${ext}"
		run_bw_export "$org_file" "$org_id"
		echo "Exported organization '$org_name': $org_file"
	done < <(printf '%s' "$orgs_json" | jq -r '.[] | [.id, .name] | @tsv')
fi

if [[ $skip_attachments -eq 0 && -d "$stage_dir/attachments" ]]; then
	has_att=$(find "$stage_dir/attachments" -mindepth 1 -print -quit)
	if [[ -n $has_att ]]; then
		cp -a "$stage_dir/attachments" "$output_dir/attachments"
		chmod -R go-rwx "$output_dir/attachments"
		echo "Copied attachments directory: $output_dir/attachments"
	fi
fi

bw --nointeraction logout >/dev/null 2>&1 || true
bw_logged_in=0
echo "Done. Temporary workspace will now be wiped."
