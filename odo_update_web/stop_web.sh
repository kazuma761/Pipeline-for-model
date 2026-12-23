#!/usr/bin/env bash
# Stop the update page. A training run it started keeps going; the API is not touched.
DIR="$(cd "$(dirname "$0")" && pwd)"
PIDFILE="$DIR/web.pid"
if [ -f "$PIDFILE" ] && kill "$(cat "$PIDFILE")" 2>/dev/null; then echo "Update page stopped."; else echo "The update page wasn't running."; fi
rm -f "$PIDFILE"
