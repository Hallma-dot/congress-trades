#!/bin/bash
# Stop serving and updating the dashboard in the background. Your data stays in site/data.
for job in update server; do
  launchctl bootout "gui/$(id -u)/com.investortracker.$job" 2>/dev/null || true
  rm -f "$HOME/Library/LaunchAgents/com.investortracker.$job.plist"
done
echo "Removed. You can still run ./mac/start.sh by hand."
