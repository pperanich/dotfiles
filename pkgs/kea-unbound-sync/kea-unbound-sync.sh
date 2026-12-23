# shellcheck shell=bash

# Publishes active Kea leases as Unbound records. Lists in the environment are space-separated;
# STATIC_HOSTS holds host=address and SUBNET_ZONES holds prefix=zone for each published /24.

NOW=$(date +%s)

declare -A IS_PROTECTED=()
declare -A RESERVED_IPS=()
declare -A ZONES=()
read -ra entries <<<"$PROTECTED_HOSTS"
for host in "${entries[@]}"; do IS_PROTECTED["$host"]=1; done
read -ra entries <<<"$STATIC_HOSTS"
for entry in "${entries[@]}"; do RESERVED_IPS["${entry%%=*}"]="${entry#*=}"; done
read -ra entries <<<"$SUBNET_ZONES"
for entry in "${entries[@]}"; do ZONES["${entry%%=*}"]="${entry#*=}"; done

# Pre-flight: skip if Unbound isn't ready
if ! unbound-control status >/dev/null 2>&1; then
	echo "[ddns] unbound not ready, skipping sync"
	exit 0
fi

# --- Parse active leases from Kea CSV ---
# Kea's cleanup job consolidates leases into .csv.2, and .csv journals later changes, so it wins.
row=0
declare -A LAST_ROW=() # address -> number of its latest row
declare -a NAMED=()    # row number -> "fqdn address"

for lf in "${LEASE_FILE}.2" "$LEASE_FILE"; do
	[[ -f "$lf" ]] || continue
	while IFS=',' read -r address _ _ _ expire _ _ _ hostname state _; do
		# Skip header, comments and blank lines
		[[ "$address" =~ ^(#.*|address)?$ ]] && continue

		# Kea appends a row for every rename, release and reassignment, so each row
		# drops the name an earlier row gave its address, even if it adds none.
		row=$((row + 1))
		unset "NAMED[${LAST_ROW[$address]:-0}]"
		LAST_ROW["$address"]=$row

		# Must have a hostname and be active (state 0)
		[[ -z "$hostname" || "$state" != "0" ]] && continue

		# Must not be expired (validate numeric first)
		if [[ "$expire" =~ ^[0-9]+$ ]] && [[ "$expire" -le "$NOW" ]]; then
			continue
		fi

		# Sanitize hostname: lowercase, alphanumeric + hyphens, strip invalid edges (RFC 952)
		hostname="${hostname,,}"
		hostname="${hostname//[^a-z0-9-]/}"
		hostname="${hostname#"${hostname%%[!-]*}"}"
		hostname="${hostname%"${hostname##*[!-]}"}"
		[[ -z "$hostname" ]] && continue

		# Reject protected/static hostnames so dynamic leases cannot hijack them
		if [[ -n "${IS_PROTECTED[$hostname]:-}" ]]; then
			if [[ "${RESERVED_IPS[$hostname]:-}" == "$address" ]]; then
				# Legitimate Kea lease for a static reservation (already in static local-data)
				continue
			fi
			echo "[ddns] REJECTED protected hostname '$hostname' claimed by lease $address" >&2
			continue
		fi

		# Scope zone by lease subnet / segment isolation
		target_zone="${ZONES[${address%.*}]:-}"
		[[ -z "$target_zone" ]] && continue

		NAMED[row]="${hostname}.${target_zone}. $address"
	done <"$lf"
done

# Last lease for a given FQDN within its authorized zone wins
declare -A CURRENT_LEASES=()
for entry in "${NAMED[@]}"; do
	CURRENT_LEASES["${entry% *}"]="${entry#* }"
done

# --- Load previously synced records ---
declare -A OLD_RECORDS=()
if [[ -f "$TRACKING_FILE" ]]; then
	while IFS='=' read -r name addr; do
		[[ -z "$name" ]] && continue
		# Migrate legacy bare-hostname tracking entries if present
		if [[ "$name" != *"." ]]; then
			name="${name}.${DOMAIN}."
		fi
		OLD_RECORDS["$name"]="$addr"
	done <"$TRACKING_FILE"
fi

# --- Add new / update changed records ---
# Always call local_data for every lease (idempotent): self-heals after
# Unbound restarts even if the tracking file wasn't properly cleared.
for fqdn in "${!CURRENT_LEASES[@]}"; do
	addr="${CURRENT_LEASES[$fqdn]}"

	# Remove stale entry if IP changed
	if [[ -n "${OLD_RECORDS[$fqdn]:-}" && "${OLD_RECORDS[$fqdn]}" != "$addr" ]]; then
		unbound-control local_data_remove "$fqdn" 2>/dev/null || true
		echo "[ddns] $fqdn -> $addr (updated)"
	elif [[ -z "${OLD_RECORDS[$fqdn]:-}" ]]; then
		echo "[ddns] $fqdn -> $addr"
	fi

	# Ensure record exists (idempotent: handles stale tracking file)
	if ! unbound-control local_data "$fqdn IN A $addr" >/dev/null 2>&1; then
		echo "[ddns] WARN: failed to add $fqdn -> $addr" >&2
	fi

	# Mark as processed
	unset "OLD_RECORDS[$fqdn]" 2>/dev/null || true
done

# --- Remove records for expired/released leases ---
for fqdn in "${!OLD_RECORDS[@]}"; do
	base_host="${fqdn%%.*}"
	if [[ -n "${IS_PROTECTED[$base_host]:-}" && "$fqdn" == "${base_host}.${DOMAIN}." ]]; then
		# Never remove static local-data records migrated from an older tracking file
		continue
	fi
	unbound-control local_data_remove "$fqdn" 2>/dev/null || true
	echo "[ddns] removed $fqdn"
done

# --- Persist current state (atomic write) ---
TMPFILE="${TRACKING_FILE}.tmp"
for fqdn in "${!CURRENT_LEASES[@]}"; do
	echo "${fqdn}=${CURRENT_LEASES[$fqdn]}"
done >"$TMPFILE"
mv "$TMPFILE" "$TRACKING_FILE"

echo "[ddns] synced ${#CURRENT_LEASES[@]} lease(s)"
