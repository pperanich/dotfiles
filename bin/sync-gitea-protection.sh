#!/usr/bin/env bash
# Idempotently verify or apply Gitea collaborator, branch protection, and tag protection
# rules for the hermes-bot service account across active homelab repositories.
#
# Dry-run by default; pass --apply to mutate Gitea.
#
# Environment:
#   GITEA_URL               Base URL (default: https://gitea.prestonperanich.com)
#   GITEA_ADMIN_TOKEN       Admin PAT with write:repository + read:user scopes
#   GITEA_ADMIN_TOKEN_FILE  Optional file containing the admin PAT
set -euo pipefail

APPLY=0
for arg in "$@"; do
	case "$arg" in
	--apply) APPLY=1 ;;
	-h | --help)
		sed -n '2,10p' "$0"
		exit 0
		;;
	*)
		echo "Unknown argument: $arg" >&2
		exit 2
		;;
	esac
done

GITEA_URL="${GITEA_URL:-https://gitea.prestonperanich.com}"
GITEA_URL="${GITEA_URL%/}"
OWNER="${GITEA_OWNER:-pperanich}"
BOT_USER="${GITEA_BOT_USER:-hermes-bot}"
CRITIC_USER="${GITEA_CRITIC_USER:-hermes-critic}"
FEEDME_REQUIRED_APPROVALS="${GITEA_FEEDME_REQUIRED_APPROVALS:-0}"
ADMIN_USER="${GITEA_ADMIN_USER:-pperanich}"

if [ -n "${GITEA_ADMIN_TOKEN_FILE:-}" ]; then
	GITEA_ADMIN_TOKEN="$(tr -d '\r\n' <"$GITEA_ADMIN_TOKEN_FILE")"
fi
if [ -z "${GITEA_ADMIN_TOKEN:-}" ]; then
	echo "error: set GITEA_ADMIN_TOKEN or GITEA_ADMIN_TOKEN_FILE" >&2
	exit 1
fi

REPOS=(
	"feed-me"
	"dotfiles"
	"ferro"
	"fuji-recipe-lab"
	"pages"
	"passage"
	"hermes-wiki"
	"hermes-rex-cockpit"
)

api() {
	local method="$1"
	local path="$2"
	local data="${3:-}"
	local args=(-fsS -X "$method" -H "Authorization: token ${GITEA_ADMIN_TOKEN}" -H "Accept: application/json")
	if [ -n "$data" ]; then
		args+=(-H "Content-Type: application/json" -d "$data")
	fi
	curl "${args[@]}" "${GITEA_URL}/api/v1${path}"
}

api_status() {
	local path="$1"
	curl -sS -o /dev/null -w '%{http_code}' \
		-H "Authorization: token ${GITEA_ADMIN_TOKEN}" \
		-H "Accept: application/json" \
		"${GITEA_URL}/api/v1${path}"
}

mode_label="DRY-RUN"
if [ "$APPLY" -eq 1 ]; then
	mode_label="APPLY"
fi
echo "=== Gitea protection sync (${mode_label}) against ${GITEA_URL} ==="

if [ "$(api_status "/users/${BOT_USER}")" != "200" ]; then
	echo "error: Gitea user '${BOT_USER}' does not exist yet; create it in Gitea Site Admin first." >&2
	exit 1
fi

ensure_branch_protection() {
	local repo="$1"
	local branch="$2"
	local payload="$3"
	local existing_status
	existing_status="$(api_status "/repos/${OWNER}/${repo}/branch_protections/${branch}")"

	if [ "$APPLY" -eq 0 ]; then
		if [ "$existing_status" = "200" ]; then
			echo "  [plan] PATCH branch protection ${OWNER}/${repo}:${branch}"
		else
			echo "  [plan] POST  branch protection ${OWNER}/${repo}:${branch}"
		fi
		return 0
	fi

	if [ "$existing_status" = "200" ]; then
		api PATCH "/repos/${OWNER}/${repo}/branch_protections/${branch}" "$payload" >/dev/null
		echo "  [ok] updated branch protection ${OWNER}/${repo}:${branch}"
	else
		api POST "/repos/${OWNER}/${repo}/branch_protections" "$payload" >/dev/null
		echo "  [ok] created branch protection ${OWNER}/${repo}:${branch}"
	fi
}

remove_branch_protection() {
	local repo="$1"
	local branch="$2"
	local existing_status
	existing_status="$(api_status "/repos/${OWNER}/${repo}/branch_protections/${branch}")"

	if [ "$existing_status" != "200" ]; then
		return 0
	fi
	if [ "$APPLY" -eq 0 ]; then
		echo "  [plan] DELETE obsolete branch protection ${OWNER}/${repo}:${branch}"
		return 0
	fi
	api DELETE "/repos/${OWNER}/${repo}/branch_protections/${branch}" >/dev/null
	echo "  [ok] deleted obsolete branch protection ${OWNER}/${repo}:${branch}"
}

ensure_tag_protection() {
	local repo="$1"
	local existing_json existing_id payload
	existing_json="$(api GET "/repos/${OWNER}/${repo}/tag_protections")"
	existing_id="$(jq -r '.[] | select(.name_pattern == "*") | .id' <<<"$existing_json" | head -n 1)"
	payload="$(jq -nc --arg admin "$ADMIN_USER" '{name_pattern: "*", whitelist_usernames: [$admin]}')"

	if [ "$APPLY" -eq 0 ]; then
		if [ -n "$existing_id" ]; then
			echo "  [plan] PATCH tag protection ${OWNER}/${repo}:* (id=${existing_id})"
		else
			echo "  [plan] POST  tag protection ${OWNER}/${repo}:*"
		fi
		return 0
	fi

	if [ -n "$existing_id" ]; then
		api PATCH "/repos/${OWNER}/${repo}/tag_protections/${existing_id}" "$payload" >/dev/null
		echo "  [ok] updated tag protection ${OWNER}/${repo}:*"
	else
		api POST "/repos/${OWNER}/${repo}/tag_protections" "$payload" >/dev/null
		echo "  [ok] created tag protection ${OWNER}/${repo}:*"
	fi
}

for repo in "${REPOS[@]}"; do
	echo "Repo: ${OWNER}/${repo}"
	if [ "$(api_status "/repos/${OWNER}/${repo}")" != "200" ]; then
		echo "  [skip] repository not found"
		continue
	fi

	if [ "$APPLY" -eq 0 ]; then
		echo "  [plan] PUT collaborator ${BOT_USER} (permission=write)"
	else
		api PUT "/repos/${OWNER}/${repo}/collaborators/${BOT_USER}" '{"permission":"write"}' >/dev/null
		echo "  [ok] ensured collaborator ${BOT_USER} (write)"
	fi

	main_status_contexts=()
	block_outdated="false"
	case "$repo" in
	ferro) main_status_contexts=("Spec & Rust Conformance / conformance (pull_request)") ;;
	feed-me)
		main_status_contexts=("CI / Presubmit (pull_request)")
		block_outdated="true"
		;;
	fuji-recipe-lab) main_status_contexts=("CI / Rust Workspace, Lint & Codegen (pull_request)") ;;
	pages) main_status_contexts=("CI / check (pull_request)") ;;
	passage)
		main_status_contexts=(
			"CI / Static checks, web tests, privacy, and spike (pull_request)"
			"CI / Tests (domain, integrations, evals, scripts, spikes) (pull_request)"
			"CI / Tests (runtime) (pull_request)"
			"CI / Tests (server) (pull_request)"
		)
		;;
	esac

	if [ "${#main_status_contexts[@]}" -gt 0 ]; then
		if [ "$CRITIC_USER" != "" ] && [ "$(api_status "/users/${CRITIC_USER}")" = "200" ]; then
			if [ "$APPLY" -eq 0 ]; then
				echo "  [plan] PUT collaborator ${CRITIC_USER} (permission=read)"
			else
				api PUT "/repos/${OWNER}/${repo}/collaborators/${CRITIC_USER}" '{"permission":"read"}' >/dev/null
				echo "  [ok] ensured collaborator ${CRITIC_USER} (read)"
			fi
		fi

		req_approvals=0
		enable_approvals_wl="false"
		approvals_wl_json="[]"
		if [ "$repo" = "feed-me" ] && [ "$FEEDME_REQUIRED_APPROVALS" -gt 0 ]; then
			req_approvals="$FEEDME_REQUIRED_APPROVALS"
			enable_approvals_wl="true"
			approvals_wl_json="$(jq -nc --arg admin "$ADMIN_USER" --arg critic "$CRITIC_USER" '[$admin, $critic]')"
		fi

		main_payload="$(jq -nc \
			--arg branch "main" \
			--arg admin "$ADMIN_USER" \
			--arg bot "$BOT_USER" \
			--argjson block_outdated "$block_outdated" \
			--argjson req_approvals "$req_approvals" \
			--argjson enable_approvals_wl "$enable_approvals_wl" \
			--argjson approvals_wl "$approvals_wl_json" \
			'{
        branch_name: $branch,
        rule_name: $branch,
        enable_push: true,
        enable_push_whitelist: true,
        push_whitelist_usernames: [$admin],
        enable_force_push: false,
        enable_merge_whitelist: true,
        merge_whitelist_usernames: [$admin, $bot],
        enable_status_check: true,
        status_check_contexts: $ARGS.positional,
        block_on_outdated_branch: $block_outdated,
        block_on_rejected_reviews: true,
        dismiss_stale_approvals: true,
        required_approvals: $req_approvals,
        enable_approvals_whitelist: $enable_approvals_wl,
        approvals_whitelist_username: $approvals_wl
      }' --args "${main_status_contexts[@]}")"
		ensure_branch_protection "$repo" "main" "$main_payload"
		remove_branch_protection "$repo" "dev"
	else
		main_payload="$(jq -nc \
			--arg branch "main" \
			--arg admin "$ADMIN_USER" \
			'{
        branch_name: $branch,
        rule_name: $branch,
        enable_push: true,
        enable_push_whitelist: true,
        push_whitelist_usernames: [$admin],
        enable_force_push: false,
        enable_merge_whitelist: true,
        merge_whitelist_usernames: [$admin],
        block_on_rejected_reviews: true,
        dismiss_stale_approvals: true
      }')"
		ensure_branch_protection "$repo" "main" "$main_payload"
	fi

	if [ "$(api_status "/repos/${OWNER}/${repo}/branches/master")" = "200" ]; then
		master_payload="$(jq -nc \
			--arg branch "master" \
			--arg admin "$ADMIN_USER" \
			'{
        branch_name: $branch,
        rule_name: $branch,
        enable_push: true,
        enable_push_whitelist: true,
        push_whitelist_usernames: [$admin],
        enable_force_push: false,
        enable_merge_whitelist: true,
        merge_whitelist_usernames: [$admin],
        block_on_rejected_reviews: true,
        dismiss_stale_approvals: true
      }')"
		ensure_branch_protection "$repo" "master" "$master_payload"
	fi

	ensure_tag_protection "$repo"
done

if [ "$APPLY" -eq 0 ]; then
	echo "Dry-run complete. Re-run with --apply to apply these rules."
fi
