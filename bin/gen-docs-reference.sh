#!/usr/bin/env bash
# Regenerate Nix-derived reference Markdown under docs/src/content/docs/reference/generated/.
set -euo pipefail

repo=$(git rev-parse --show-toplevel)
cd "$repo"

out=$(nix build --no-link --print-out-paths .#docs-reference)
dest="docs/src/content/docs/reference/generated"

mkdir -p "$dest"
rm -f "$dest"/*.md
cp "$out"/*.md "$dest/"
chmod 0644 "$dest"/*.md

echo "Updated generated reference docs in $dest"
