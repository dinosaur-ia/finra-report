#!/bin/bash
# Remove the launchd agent. Your database and exports are kept.
set -euo pipefail
LABEL="com.example.finra-ingest"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "Launch agent removed. Data kept in the project folder."
