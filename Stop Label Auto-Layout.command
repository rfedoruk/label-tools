#!/bin/bash
# Double-click this file to stop the Prints label auto-layout watcher.
if pkill -f "watch_prints.py --watch" 2>/dev/null; then
    echo "Label auto-layout stopped."
else
    echo "Label auto-layout was not running."
fi
sleep 2
