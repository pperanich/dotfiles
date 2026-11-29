#!/bin/bash
# Assign workspaces to monitors based on declarative layout configuration
# Wrapper script that calls the Python implementation

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Launchd/GUI apps omit the per-user Nix profile where Python 3.11+ (tomllib) lives.
export PATH="/etc/profiles/per-user/${USER}/bin:${HOME}/.nix-profile/bin:/run/current-system/sw/bin:/opt/homebrew/bin:${PATH:-/usr/bin:/bin}"

exec python3 "$SCRIPT_DIR/assign_workspaces.py" "$@"
