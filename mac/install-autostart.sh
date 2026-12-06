#!/bin/bash
# Keep the dashboard running on this Mac: serve it whenever you are logged in, and check
# for new filings twice each weekday (12:23 pm and 6:23 pm Eastern, in your local time).
#   ./mac/install-autostart.sh          only this Mac can open it
#   ./mac/install-autostart.sh --lan    devices on your Wi-Fi can open it too
# Undo with ./mac/uninstall-autostart.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${PORT:-8765}"
BIND=127.0.0.1
[ "${1:-}" = "--lan" ] && BIND=0.0.0.0
case "$ROOT" in
  "$HOME/Desktop"*|"$HOME/Documents"*|"$HOME/Downloads"*|"$HOME/Library/Mobile Documents"*)
    echo "macOS stops background jobs from reading Desktop, Documents, Downloads and iCloud Drive."
    echo "Move this folder into your home folder first, then run this again:"
    echo "  mv \"$ROOT\" ~/investor-tracker && cd ~/investor-tracker && ./mac/install-autostart.sh"
    exit 1;;
esac
[ -x "$ROOT/.venv/bin/python" ] || "$ROOT/mac/setup.sh"
PY="$ROOT/.venv/bin/python"
HOURS="${HOURS:-$("$PY" - <<'PYEOF'
from datetime import datetime
from zoneinfo import ZoneInfo
et = ZoneInfo("America/New_York")
d = datetime.now(et).date()
print(" ".join(str(datetime(d.year, d.month, d.day, h, 23, tzinfo=et).astimezone().hour) for h in (12, 18)))
PYEOF
)}"
xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
R=$(xml "$ROOT"); P=$(xml "$PY")
AGENTS="$HOME/Library/LaunchAgents"
LOGS="$HOME/Library/Logs/investor-tracker"
mkdir -p "$AGENTS" "$LOGS"
L=$(xml "$LOGS")
cal=""
for day in 1 2 3 4 5; do for h in $HOURS; do
  cal="$cal<dict><key>Weekday</key><integer>$day</integer><key>Hour</key><integer>$h</integer><key>Minute</key><integer>23</integer></dict>"
done; done
cat > "$AGENTS/com.investortracker.update.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.investortracker.update</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$R/mac/update.sh</string></array>
  <key>StartCalendarInterval</key><array>$cal</array>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$L/update.log</string>
  <key>StandardErrorPath</key><string>$L/update.log</string>
</dict></plist>
PLIST
cat > "$AGENTS/com.investortracker.server.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.investortracker.server</string>
  <key>ProgramArguments</key><array><string>$P</string><string>-m</string><string>http.server</string><string>$PORT</string><string>--bind</string><string>$BIND</string><string>--directory</string><string>$R/site</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$L/server.log</string>
  <key>StandardErrorPath</key><string>$L/server.log</string>
</dict></plist>
PLIST
for job in update server; do
  launchctl bootout "gui/$(id -u)/com.investortracker.$job" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$AGENTS/com.investortracker.$job.plist"
done
echo "Installed. The dashboard is at http://localhost:$PORT/"
[ "$BIND" = 0.0.0.0 ] && echo "On your Wi-Fi: http://$(scutil --get LocalHostName 2>/dev/null || hostname -s).local:$PORT/"
echo "New filings are checked on weekdays at $(echo $HOURS | sed 's/ /:23, /g'):23 (your local time). Logs: $LOGS"
sleep 1; open "http://localhost:$PORT/"
