#!/bin/bash
# Wrapper that launchd invokes once per day.
set -euo pipefail
cd "$(dirname "$0")/.."

# Prefer the repo's .venv if it exists.
if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
else
  PY="$(command -v python3)"
fi

echo "----- $(date '+%Y-%m-%d %H:%M:%S %Z') -----"
exec "$PY" -m newsletter
