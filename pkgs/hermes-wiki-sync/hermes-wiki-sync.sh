# shellcheck shell=bash
# Usage: hermes-wiki-sync <repo-url> <target-dir> [exclude-patterns...]
# Maintains a shallow, sparse-checkout read-only copy of a wiki repository
# with the specified paths excluded from disk.

if [[ $# -lt 2 ]]; then
	echo "usage: hermes-wiki-sync <repo-url> <target-dir> [exclude-patterns...]" >&2
	exit 2
fi

repo_url=$1
target_dir=$2
shift 2

sparse_rules=('/*')
check_paths=()
for raw in "$@"; do
	pat=${raw#!}
	pat=${pat#/}
	[[ -n $pat ]] || continue
	if [[ $pat == *..* ]]; then
		echo "hermes-wiki-sync: refusing exclude pattern with '..': $raw" >&2
		exit 2
	fi
	sparse_rules+=("!/$pat")
	check_paths+=("${pat%/}")
done

if [[ ! -d "$target_dir/.git" ]]; then
	mkdir -p "$(dirname "$target_dir")"
	GIT_TERMINAL_PROMPT=0 timeout 45 git clone --filter=blob:none --no-checkout --depth=1 "$repo_url" "$target_dir"
else
	git -C "$target_dir" remote set-url origin "$repo_url"
fi

git -C "$target_dir" sparse-checkout set --no-cone "${sparse_rules[@]}"
GIT_TERMINAL_PROMPT=0 timeout 45 git -C "$target_dir" fetch --prune --depth=1 origin main
GIT_TERMINAL_PROMPT=0 timeout 45 git -C "$target_dir" checkout -B main FETCH_HEAD
GIT_TERMINAL_PROMPT=0 timeout 45 git -C "$target_dir" reset --hard FETCH_HEAD
git -C "$target_dir" clean -fd

leaked=0
if [[ ${#check_paths[@]} -gt 0 ]]; then
	for rel in "${check_paths[@]}"; do
		if [[ $rel != *[*?\[]* && -d "$target_dir/$rel" && ! -L "$target_dir/$rel" ]]; then
			# git clean -fd leaves empty skip-worktree directories behind; prune only empty dirs.
			find "$target_dir/$rel" -depth -type d -empty -delete
		fi
		if [[ $rel == *[*?\[]* ]]; then
			if compgen -G "$target_dir/$rel" >/dev/null; then
				echo "hermes-wiki-sync: excluded pattern leaked into $target_dir: $rel" >&2
				leaked=1
			fi
		elif [[ -e "$target_dir/$rel" || -L "$target_dir/$rel" ]]; then
			echo "hermes-wiki-sync: excluded path leaked into $target_dir: $rel" >&2
			leaked=1
		fi
	done
fi

if [[ $leaked -ne 0 ]]; then
	exit 1
fi
