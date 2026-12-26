#!/usr/bin/env bash
# Safe deploy wrapper for pp-ms1: drains Hermes Kanban dispatch before switching so
# ai.hermes.gateway restarts do not interrupt in-flight Kanban runs while Rex workers survive.
set -euo pipefail

HOST="pp-ms1.pp-ts"
WAIT_SECS=900
MODE="wait"
DEPLOY_ARGS=()

usage() {
	cat <<'EOF'
Usage: bin/deploy-pp-ms1.sh [--wait [seconds] | --now] [-- <deploy args...>]

Options:
  --wait [seconds]  Pause new Kanban spawns and wait for running Kanban cards to finish
                    before running `deploy .#pp-ms1` (default, 900s timeout).
  --now             Deploy immediately (pauses new spawns during switch; skips waiting for
                    currently running Kanban turns). Live Rex sessions still survive.
  -h, --help        Show this help.
EOF
}

while [ "$#" -gt 0 ]; do
	case "$1" in
	--wait)
		MODE="wait"
		if [ "${2:-}" != "" ] && [[ $2 =~ ^[0-9]+$ ]]; then
			WAIT_SECS="$2"
			shift
		fi
		;;
	--now | --no-wait)
		MODE="now"
		;;
	-h | --help)
		usage
		exit 0
		;;
	--)
		shift
		DEPLOY_ARGS+=("$@")
		break
		;;
	*)
		DEPLOY_ARGS+=("$1")
		;;
	esac
	shift
done

drained=0
cleanup() {
	if [ "$drained" -eq 1 ]; then
		echo "==> Restoring Hermes Kanban max_spawn on $HOST"
		ssh -o ConnectTimeout=10 "$HOST" "hermes-ctl resume-kanban" || true
	fi
}
trap cleanup EXIT

has_upgrade_status=1
echo "==> Checking Hermes/Rex upgrade status on $HOST"
if ! status_out=$(ssh -o ConnectTimeout=10 "$HOST" "hermes-ctl upgrade-status" 2>&1); then
	rc=$?
	if [ "$rc" -eq 10 ]; then
		printf '%s\n' "$status_out"
	else
		has_upgrade_status=0
		echo "note: remote hermes-ctl predates upgrade-status; proceeding directly to deploy"
	fi
else
	printf '%s\n' "$status_out"
fi

if [ "$has_upgrade_status" -eq 1 ]; then
	echo "==> Pausing new Hermes Kanban spawns on $HOST"
	ssh -o ConnectTimeout=10 "$HOST" "hermes-ctl drain-kanban"
	drained=1

	if [ "$MODE" = "wait" ]; then
		deadline=$(($(date +%s) + WAIT_SECS))
		while true; do
			cur=$(ssh -o ConnectTimeout=10 "$HOST" "hermes-ctl upgrade-status" 2>&1 || true)
			running=$(printf '%s\n' "$cur" | awk -F= '/^running_kanban_tasks=/{print $2; exit}')
			if [ "${running:-0}" = "0" ]; then
				echo "==> Zero running Kanban turns; safe to switch $HOST"
				break
			fi
			now=$(date +%s)
			if [ "$now" -ge "$deadline" ]; then
				echo "ERROR: timed out after ${WAIT_SECS}s with $running Kanban task(s) still running." >&2
				printf '%s\n' "$cur" >&2
				echo "Re-run with --now to switch anyway (live Rex workers stay up)." >&2
				exit 1
			fi
			echo "Waiting for $running running Kanban task(s) to finish ($((deadline - now))s left)..."
			sleep 15
		done
	fi
fi

echo "==> Running deploy .#pp-ms1 ${DEPLOY_ARGS[*]:-}"
deploy .#pp-ms1 "${DEPLOY_ARGS[@]}"

cleanup
drained=0

echo "==> Post-deploy status on $HOST"
ssh -o ConnectTimeout=10 "$HOST" "hermes-ctl gui-status && (hermes-ctl upgrade-status || true)"
