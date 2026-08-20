#!/bin/bash
# Double-click this file to start the Prints label auto-layout watcher.
# The scripts live here in LabelTools; the watcher processes the Prints DATA
# folder (passed via --base), so the Prints folder itself holds no code and can
# be synced to Google Drive. It lays out each new label PDF onto the 4020 format
# (<name>_4020.pdf in the same job folder). Leave it running; it stops at
# logout/restart, so double-click this again after a reboot.

TOOLS="/Users/romanfedoruk/Documents/LabelTools"
BASE="/Users/romanfedoruk/Documents/Prints"      # <- change to the Google Drive path once synced
LOG="$TOOLS/watch.log"

if pgrep -f "watch_prints.py --watch" >/dev/null 2>&1; then
    echo "Label auto-layout is already running."
else
    # caffeinate -i keeps macOS from idle-sleeping/suspending the watcher, which
    # previously left it alive-but-frozen so new prints were silently missed.
    nohup /usr/bin/caffeinate -i /usr/bin/python3 -u "$TOOLS/watch_prints.py" --watch --base "$BASE" --interval 5 --settle 8 >> "$LOG" 2>&1 &
    disown
    echo "Label auto-layout started."
    echo "  Scripts  : $TOOLS"
    echo "  Watching : $BASE (all subfolders)"
    echo "  Output   : <job folder>/<name>_4020.pdf"
    echo "  Log      : $LOG"
fi

echo ""
echo "You can close this window; the watcher keeps running in the background."
sleep 2
