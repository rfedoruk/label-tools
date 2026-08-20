#!/bin/bash
# Double-click this file to start the Mozaik PDF auto-formatter.
# The scripts live here in LabelTools; the auto-formatter processes the Mozaik
# PDF DATA folder (passed via --base), so that folder holds no code and can be
# synced to Google Drive. It watches <base>/job_print/ and writes a formatted
# copy of every PDF to the parent "Mozaik PDF" folder. Leave it running; it
# stops at logout/restart, so double-click this again after a reboot.

TOOLS="/Users/romanfedoruk/Documents/LabelTools"
BASE="/Users/romanfedoruk/Documents/Mozaik PDF"   # <- change to the Google Drive path once synced
LOG="$TOOLS/sync.log"

if pgrep -f "sync_jobs.py --watch" >/dev/null 2>&1; then
    echo "Auto-formatter is already running."
else
    # caffeinate -i keeps macOS from idle-sleeping/suspending the watcher, which
    # previously left it alive-but-frozen so new jobs were silently missed.
    nohup /usr/bin/caffeinate -i /usr/bin/python3 -u "$TOOLS/sync_jobs.py" --watch --base "$BASE" --interval 5 --settle 8 >> "$LOG" 2>&1 &
    disown
    echo "Auto-formatter started."
    echo "  Scripts  : $TOOLS"
    echo "  Watching : $BASE/job_print"
    echo "  Output   : $BASE"
    echo "  Log      : $LOG"
fi

echo ""
echo "You can close this window; the watcher keeps running in the background."
sleep 2
