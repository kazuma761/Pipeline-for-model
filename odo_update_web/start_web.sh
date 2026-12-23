#!/usr/bin/env bash
# Web page for updating the odometer models (runs odo_detector_update.py / odo_update.py for you).
#   bash start_web.sh          -> http://127.0.0.1:8770 on the server
# Keeps running after you close VS Code / SSH. Stop it with: bash stop_web.sh
set -u
PROJECT="${ODO_PROJECT:-/home/ahana/Desktop/project/hero}"
PY="${ODO_PYTHON:-$PROJECT/miniconda3/envs/internal/bin/python}"
PORT="${1:-8770}"
DIR="$(cd "$(dirname "$0")" && pwd)"
LOG="$DIR/web.log"
PIDFILE="$DIR/web.pid"

fail() { printf '\nPROBLEM: %s\n' "$*"; exit 1; }
[ -x "$PY" ] || fail "Python not found at $PY"
"$PY" -c "import fastapi, uvicorn" 2>/dev/null || fail "fastapi/uvicorn missing in $PY"
"$PY" -c "import python_multipart" 2>/dev/null || "$PY" -c "import multipart" 2>/dev/null || \
  fail "python-multipart is missing (needed for uploads):  $PY -m pip install python-multipart"
for f in odo_detector_update.py odo_update.py; do [ -f "$PROJECT/$f" ] || fail "$PROJECT/$f not found"; done

if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "Already running (pid $(cat "$PIDFILE")): http://127.0.0.1:$PORT"; exit 0
fi
cd "$DIR"
ODO_PROJECT="$PROJECT" ODO_PYTHON="$PY" ODO_WEB_PORT="$PORT" nohup "$PY" app.py > "$LOG" 2>&1 &
echo $! > "$PIDFILE"
for _ in $(seq 1 20); do
  curl -s --max-time 2 "http://127.0.0.1:$PORT/api/state" >/dev/null && break
  kill -0 "$(cat "$PIDFILE")" 2>/dev/null || { tail -n 20 "$LOG"; fail "The page stopped while starting (log above)."; }
  sleep 1
done
echo "Update page running: http://127.0.0.1:$PORT  (only reachable on the server itself)"
echo "From your laptop:  VS Code -> Ports tab -> Forward a Port -> $PORT, then open http://localhost:$PORT"
echo "       or (PowerShell):  ssh -N -L $PORT:localhost:$PORT ahana@$(hostname -I 2>/dev/null | awk '{print $1}')   and open http://localhost:$PORT"
echo "Stop it:  bash $DIR/stop_web.sh"
