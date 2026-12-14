#!/bin/bash
# finra-report — one-time install on macOS.
# Creates the app venv, installs duckdb + requests, registers a launchd
# agent (Tue-Sat 05:00 local). RunAtLoad=true, so the first run starts
# right away and gap-fills missing weekdays before settling into schedule.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$APP_DIR")"
LABEL="com.example.finra-ingest"
PLIST_DST="$HOME/Library/LaunchAgents/$LABEL.plist"

cd "$APP_DIR"
if [ ! -x ".venv/bin/python" ]; then
  echo "Creating venv..."
  python3 -m venv .venv
fi
echo "Installing dependencies (duckdb, requests)..."
.venv/bin/pip install -q -r requirements.txt

mkdir -p "$HOME/Library/LaunchAgents" "$PROJECT_DIR/logs" "$PROJECT_DIR/db" "$PROJECT_DIR/exports"
sed -e "s|__APP_DIR__|$APP_DIR|g" -e "s|__PROJECT_DIR__|$PROJECT_DIR|g" \
  "$APP_DIR/$LABEL.plist.template" > "$PLIST_DST"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_DST"

echo ""
echo "Installed. The first run starts now and gap-fills missing weekdays."
echo "Watch it:   tail -f $PROJECT_DIR/logs/launchd.log"
echo "Status:     launchctl print gui/$(id -u)/$LABEL | head -20"
