#!/bin/bash
# Assign workspaces to monitors based on declarative layout configuration
# Wrapper script that calls the Python implementation

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Launchd/GUI apps omit the per-user Nix profile (Python 3.11+) and sometimes /usr/sbin (system_profiler).
export PATH="/etc/profiles/per-user/${USER}/bin:${HOME}/.nix-profile/bin:/run/current-system/sw/bin:/opt/homebrew/bin:${PATH:-/usr/bin:/bin}:/usr/sbin:/sbin"

exec python3 "$SCRIPT_DIR/assign_workspaces.py" "$@"
