#!/bin/bash
# Wrapper invoked by launchd (macOS) or cron (Linux).
# Cron in particular runs with a stripped environment, so set PATH explicitly.
set -euo pipefail

# Make claude (and node/npm if needed) findable under cron.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

cd "$(dirname "$0")/.."

# Prefer the repo's .venv if it exists.
if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
else
  PY="$(command -v python3)"
fi

echo "----- $(date '+%Y-%m-%d %H:%M:%S %Z') -----"
exec "$PY" -m newsletter
