#!/bin/bash
# Double-click this file to stop the Mozaik PDF auto-formatter.
if pkill -f "sync_jobs.py --watch" 2>/dev/null; then
    echo "Auto-formatter stopped."
else
    echo "Auto-formatter was not running."
fi
sleep 2
