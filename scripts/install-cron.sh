#!/bin/bash
# Install a daily cron job for Linux servers (UCSB box, VPS, etc.).
# Runs the newsletter every day at 06:00 server-local time.
#
# Usage:
#   bash scripts/install-cron.sh           # adds 06:00 entry
#   HOUR=9 MINUTE=30 bash scripts/install-cron.sh   # custom time
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOUR="${HOUR:-6}"
MINUTE="${MINUTE:-0}"

# Marker so we can find + replace cleanly on re-runs.
MARKER="# exoplanet-newsletter daily run"
CRON_LINE="${MINUTE} ${HOUR} * * * cd ${REPO_ROOT} && ${REPO_ROOT}/scripts/run.sh >> ${REPO_ROOT}/archive/cron.log 2>&1 ${MARKER}"

# Take the existing crontab, drop any prior line we own, then add the new one.
( crontab -l 2>/dev/null | grep -v -F "$MARKER" ; echo "$CRON_LINE" ) | crontab -

echo "Installed daily cron at ${HOUR}:$(printf '%02d' "$MINUTE") server-local."
echo "  log: ${REPO_ROOT}/archive/cron.log"
echo "  inspect with:  crontab -l"
echo "  uninstall:     crontab -l | grep -v 'exoplanet-newsletter' | crontab -"
