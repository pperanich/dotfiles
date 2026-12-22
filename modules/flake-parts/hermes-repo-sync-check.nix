# Hermetic test for hermes-repo-sync: worktrees start at origin/main, local work stays put.
_: {
  perSystem =
    { pkgs, ... }:
    {
      checks.hermes-repo-sync-test =
        pkgs.runCommand "hermes-repo-sync-test"
          {
            nativeBuildInputs = [
              pkgs.git
              pkgs.hermes-repo-sync
            ];
          }
          ''
            set -euo pipefail
            fail() { echo "FAIL: $*" >&2; exit 1; }
            cd "$(mktemp -d)"

            export GIT_CONFIG_GLOBAL="$PWD/gitconfig"
            git config --global user.name test
            git config --global user.email test@example.test
            git config --global init.defaultBranch main

            git init -q --bare origin.git
            git clone -q origin.git author
            publish() {
              echo "$1" > "author/$1"
              git -C author add "$1"
              git -C author commit -qm "$1"
              git -C author push -q origin main
            }
            publish one
            git -C author push -q origin HEAD:refs/heads/a/refs/heads/main
            for dir in behind after-missing edited after-edited in-the-way ahead other-branch; do
              git clone -q origin.git "$dir"
            done
            publish two
            hermes-repo-sync behind || fail "the first update exited $?"
            git -C behind worktree add -q -b card ../card HEAD
            publish three
            latest=$(git -C author rev-parse HEAD)

            # Worktrees share refs, so an agent's fetch brings the commit in before the job runs.
            git -C card fetch -q
            hermes-repo-sync behind || fail "the second update exited $?"
            git -C behind worktree add -q -b next-card ../next-card HEAD
            [ "$(git -C next-card rev-parse HEAD)" = "$latest" ] || fail "a new worktree does not start at origin/main"
            hermes-repo-sync behind || fail "a current checkout exited $?"

            if hermes-repo-sync missing after-missing; then fail "a missing checkout exited 0"; fi
            [ "$(git -C after-missing rev-parse HEAD)" = "$latest" ] || fail "a missing checkout stopped the next one"

            left_alone() {
              before=$(git -C "$1" rev-parse HEAD)
              if hermes-repo-sync "$1" > out; then fail "$1 exited 0"; fi
              [ "$(git -C "$1" rev-parse HEAD)" = "$before" ] || fail "$1 was moved"
              grep -qF "$2" out || fail "$1 gave no reason: $(cat out)"
            }
            echo local > edited/one
            left_alone edited "tracked files have local changes"
            [ "$(cat edited/one)" = local ] || fail "a local edit was lost"
            if hermes-repo-sync edited after-edited; then fail "an edited checkout exited 0"; fi
            [ "$(git -C after-edited rev-parse HEAD)" = "$latest" ] || fail "an edited checkout stopped the next one"

            echo mine > in-the-way/two
            left_alone in-the-way "fast-forward to"
            [ "$(cat in-the-way/two)" = mine ] || fail "an untracked file was overwritten"

            git -C ahead commit -q --allow-empty -m local
            left_alone ahead "main has commits"

            git -C other-branch switch -q -c feature
            left_alone other-branch "checked out feature, not main"

            touch "$out"
          '';
    };
}
