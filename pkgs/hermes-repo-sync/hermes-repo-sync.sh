# shellcheck shell=bash
# Usage: hermes-repo-sync DIR... Fast-forwards the main branch checked out in each DIR
# to origin/main. Exits 1 if any DIR is not at origin/main afterwards.

status=0
for dir in "$@"; do
	# No prompts: run from a terminal, git would wait for a username until the timeout.
	if ! ref=$(GIT_TERMINAL_PROMPT=0 timeout 30 git -C "$dir" ls-remote --exit-code origin refs/heads/main); then
		echo "hermes-repo-sync: cannot read origin/main for $dir" >&2
		status=1
		continue
	fi
	# ls-remote also lists refs that only end in refs/heads/main.
	rev=$(awk '$2 == "refs/heads/main" { print $1 }' <<<"$ref")
	dotfiles-sync "$dir" "$rev" || status=1
	[[ $(git -C "$dir" rev-parse HEAD) == "$rev" ]] || status=1
done
exit "$status"
