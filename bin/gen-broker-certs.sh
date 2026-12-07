#!/usr/bin/env bash
# Generate or issue ECDSA P-256 mTLS certificates for git-token-broker directly into SOPS.
set -euo pipefail

usage() {
	cat >&2 <<'EOF'
usage:
  bin/gen-broker-certs.sh bootstrap \
    --ca-sops sops/git-broker-ca.yaml \
    --server-sops sops/machines/pp-nas1.yaml \
    --server-cn pp-nas1.pp-ts \
    --server-san "DNS:pp-nas1.pp-ts,IP:100.64.0.3,IP:fd7a:115c:a1e0::3" \
    --client "pp-ms1/hermes:sops/machines/pp-ms1.yaml" \
    --client "pp-wsl1/hermes:sops/machines/pp-wsl1.yaml"

  bin/gen-broker-certs.sh issue-client \
    --ca-sops sops/git-broker-ca.yaml \
    --cn "host/user" \
    --sops-file sops/machines/host.yaml
EOF
	exit 2
}

require_cmd() {
	command -v "$1" >/dev/null 2>&1 || {
		echo "missing required command: $1" >&2
		exit 1
	}
}

ensure_git_broker_map() {
	local sops_file="$1"
	if ! grep -q '^git-broker:' "$sops_file"; then
		sops --config "$sops_config" set "$sops_file" '["git-broker"]' '{}' >/dev/null
	fi
}

sops_set_file() {
	local sops_file="$1"
	local key_path="$2"
	local src_file="$3"
	local json_val
	ensure_git_broker_map "$sops_file"
	json_val="$(jq -Rs . <"$src_file")"
	sops --config "$sops_config" set "$sops_file" "$key_path" "$json_val" >/dev/null
}

issue_client_cert() {
	local workdir="$1"
	local cn="$2"
	local target_sops="$3"
	local slug="${cn//\//-}"
	local key="$workdir/client-${slug}.key"
	local csr="$workdir/client-${slug}.csr"
	local crt="$workdir/client-${slug}.crt"
	local cnf="$workdir/client-${slug}.cnf"
	local ext="$workdir/client-${slug}.ext"

	cat >"$cnf" <<EOF
[req]
distinguished_name=dn
prompt=no
[dn]
CN=${cn}
EOF
	openssl ecparam -name prime256v1 -genkey -noout -out "$key"
	openssl req -new -key "$key" -config "$cnf" -out "$csr"
	cat >"$ext" <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
EOF
	openssl x509 -req -in "$csr" -CA "$workdir/ca.crt" -CAkey "$workdir/ca.key" \
		-CAcreateserial -out "$crt" -days 730 -sha256 -extfile "$ext" 2>/dev/null

	sops_set_file "$target_sops" '["git-broker"]["ca-cert"]' "$workdir/ca.crt"
	sops_set_file "$target_sops" '["git-broker"]["client-cert"]' "$crt"
	sops_set_file "$target_sops" '["git-broker"]["client-key"]' "$key"

	local fp
	fp="$(openssl x509 -in "$crt" -noout -fingerprint -sha256 | sed 's/.*=//;s/://g' | tr '[:upper:]' '[:lower:]')"
	printf 'enrolled client cn=%s sops=%s sha256=%s\n' "$cn" "$target_sops" "$fp"
}

main() {
	require_cmd openssl
	require_cmd sops
	require_cmd jq

	local repo_root
	repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
	sops_config="${SOPS_CONFIG:-$repo_root/sops/.sops.yaml}"

	[[ $# -ge 1 ]] || usage
	local mode="$1"
	shift

	local workdir
	workdir="$(mktemp -d)"
	chmod 0700 "$workdir"
	trap 'rm -rf -- "'"$workdir"'"' EXIT

	case "$mode" in
	bootstrap)
		local ca_sops="" server_sops="" server_cn="" server_san=""
		local -a clients=()
		while [[ $# -gt 0 ]]; do
			case "$1" in
			--ca-sops)
				ca_sops="$2"
				shift 2
				;;
			--server-sops)
				server_sops="$2"
				shift 2
				;;
			--server-cn)
				server_cn="$2"
				shift 2
				;;
			--server-san)
				server_san="$2"
				shift 2
				;;
			--client)
				clients+=("$2")
				shift 2
				;;
			*) usage ;;
			esac
		done
		[[ -n "$ca_sops" && -n "$server_sops" && -n "$server_cn" && -n "$server_san" ]] || usage

		openssl ecparam -name prime256v1 -genkey -noout -out "$workdir/ca.key"
		cat >"$workdir/ca.ext" <<'EOF'
[req]
distinguished_name=dn
x509_extensions=v3_ca
prompt=no
[dn]
CN=git-token-broker-ca
[v3_ca]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
EOF
		openssl req -x509 -new -key "$workdir/ca.key" -sha256 -days 3650 \
			-config "$workdir/ca.ext" -out "$workdir/ca.crt"

		# Create encrypted admin-only CA vault file.
		jq -n --rawfile cert "$workdir/ca.crt" --rawfile key "$workdir/ca.key" \
			'{ca: {cert: $cert, key: $key}}' >"$workdir/ca-plain.json"
		sops --config "$sops_config" --input-type json --output-type yaml \
			--filename-override "$ca_sops" -e "$workdir/ca-plain.json" >"$workdir/ca-enc.yaml"
		install -m 0644 "$workdir/ca-enc.yaml" "$ca_sops"
		printf 'wrote admin-only CA vault: %s\n' "$ca_sops"

		# Issue server certificate for the central broker host.
		cat >"$workdir/server.cnf" <<EOF
[req]
distinguished_name=dn
prompt=no
[dn]
CN=${server_cn}
EOF
		openssl ecparam -name prime256v1 -genkey -noout -out "$workdir/server.key"
		openssl req -new -key "$workdir/server.key" -config "$workdir/server.cnf" -out "$workdir/server.csr"
		cat >"$workdir/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=${server_san}
EOF
		openssl x509 -req -in "$workdir/server.csr" -CA "$workdir/ca.crt" -CAkey "$workdir/ca.key" \
			-CAcreateserial -out "$workdir/server.crt" -days 730 -sha256 -extfile "$workdir/server.ext" 2>/dev/null

		sops_set_file "$server_sops" '["git-broker"]["ca-cert"]' "$workdir/ca.crt"
		sops_set_file "$server_sops" '["git-broker"]["tls-cert"]' "$workdir/server.crt"
		sops_set_file "$server_sops" '["git-broker"]["tls-key"]' "$workdir/server.key"
		printf 'enrolled server cn=%s sops=%s\n' "$server_cn" "$server_sops"

		local spec cn target
		for spec in "${clients[@]}"; do
			cn="${spec%%:*}"
			target="${spec#*:}"
			[[ -n "$cn" && -n "$target" && "$cn" != "$spec" ]] || usage
			issue_client_cert "$workdir" "$cn" "$target"
		done
		;;
	issue-client)
		local ca_sops="" cn="" target_sops=""
		while [[ $# -gt 0 ]]; do
			case "$1" in
			--ca-sops)
				ca_sops="$2"
				shift 2
				;;
			--cn)
				cn="$2"
				shift 2
				;;
			--sops-file)
				target_sops="$2"
				shift 2
				;;
			*) usage ;;
			esac
		done
		[[ -n "$ca_sops" && -n "$cn" && -n "$target_sops" ]] || usage

		sops --config "$sops_config" -d --extract '["ca"]["cert"]' "$ca_sops" >"$workdir/ca.crt"
		sops --config "$sops_config" -d --extract '["ca"]["key"]' "$ca_sops" >"$workdir/ca.key"
		issue_client_cert "$workdir" "$cn" "$target_sops"
		;;
	*) usage ;;
	esac
}

main "$@"
