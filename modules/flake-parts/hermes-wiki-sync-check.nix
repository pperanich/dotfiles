# Hermetic test for hermes-wiki-sync: filtered sparse-checkout excludes private paths cleanly.
_: {
  perSystem =
    { pkgs, ... }:
    {
      checks.hermes-wiki-sync-test =
        pkgs.runCommand "hermes-wiki-sync-test"
          {
            nativeBuildInputs = [
              pkgs.git
              pkgs.hermes-wiki-sync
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
            mkdir -p author/overview author/projects author/personal author/sources author/market/ferro
            echo "public profile" > author/overview/profile.md
            echo "private topology" > author/overview/homelab-topology.md
            echo "ferro notes" > author/projects/ferro.md
            echo "market notes" > author/market/ferro/landscape.md
            echo "private diary" > author/personal/life.md
            echo "raw clip" > author/sources/clip.md
            git -C author add -A
            git -C author commit -qm "initial wiki"
            git -C author push -q origin main

            hermes-wiki-sync "$PWD/origin.git" "$PWD/wiki" \
              "personal/" "sources/" "overview/homelab-topology.md"

            [ -f "$PWD/wiki/overview/profile.md" ] || fail "allowed overview/profile.md missing"
            [ -f "$PWD/wiki/projects/ferro.md" ] || fail "allowed projects/ferro.md missing"
            [ -f "$PWD/wiki/market/ferro/landscape.md" ] || fail "allowed market page missing"
            [ ! -e "$PWD/wiki/personal" ] || fail "excluded personal/ leaked"
            [ ! -e "$PWD/wiki/sources" ] || fail "excluded sources/ leaked"
            [ ! -e "$PWD/wiki/overview/homelab-topology.md" ] || fail "excluded homelab-topology.md leaked"

            # Push updates to both allowed and excluded paths, plus stray untracked file.
            echo "updated profile" > author/overview/profile.md
            echo "second secret" > author/personal/secret2.md
            git -C author add -A
            git -C author commit -qm "second commit"
            git -C author push -q origin main

            mkdir -p "$PWD/wiki/personal"
            echo "stray" > "$PWD/wiki/personal/stray.md"

            hermes-wiki-sync "$PWD/origin.git" "$PWD/wiki" \
              "personal/" "sources/" "overview/homelab-topology.md"

            grep -qx "updated profile" "$PWD/wiki/overview/profile.md" || fail "wiki did not fast-forward"
            [ ! -e "$PWD/wiki/personal" ] || fail "stray personal/ was not cleaned"
            [ ! -e "$PWD/wiki/sources" ] || fail "sources/ leaked on update"
            [ ! -e "$PWD/wiki/overview/homelab-topology.md" ] || fail "homelab-topology.md leaked on update"

            # Tightening excludes on an existing checkout removes newly excluded files.
            hermes-wiki-sync "$PWD/origin.git" "$PWD/wiki" \
              "personal/" "sources/" "overview/homelab-topology.md" "projects/ferro.md"
            [ ! -e "$PWD/wiki/projects/ferro.md" ] || fail "newly excluded projects/ferro.md remained on disk"

            # Reject path traversal patterns loudly.
            if hermes-wiki-sync "$PWD/origin.git" "$PWD/wiki" "../escape"; then
              fail "traversal exclude pattern exited 0"
            fi

            touch "$out"
          '';
    };
}
