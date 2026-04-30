#!/bin/bash
# Install (or reinstall) the macOS launchd agent that runs the daily newsletter.
# Schedule (Hour/Minute) lives in scripts/exoplanet-newsletter.plist.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="local.exoplanet-newsletter"
PLIST_SRC="$REPO_ROOT/scripts/exoplanet-newsletter.plist"
PLIST_DST="$HOME/Library/LaunchAgents/$LABEL.plist"

chmod +x "$REPO_ROOT/scripts/run.sh"

mkdir -p "$HOME/Library/LaunchAgents"
sed "s|__REPO_ROOT__|$REPO_ROOT|g" "$PLIST_SRC" > "$PLIST_DST"

# Reload (ignore unload error if not currently loaded).
launchctl unload "$PLIST_DST" 2>/dev/null || true
launchctl load "$PLIST_DST"

echo "Installed $LABEL"
echo "  plist: $PLIST_DST"
echo "  log:   $REPO_ROOT/archive/launchd.log"
echo
echo "Trigger immediately:   launchctl start $LABEL"
echo "Uninstall:             launchctl unload $PLIST_DST && rm $PLIST_DST"
