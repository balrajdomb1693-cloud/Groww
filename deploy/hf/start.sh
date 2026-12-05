#!/usr/bin/env bash
# Runs inside the container: FastAPI on 127.0.0.1:8000, Next.js on $PORT.
set -euo pipefail

cd /app/backend
uvicorn api.main:app --host 127.0.0.1 --port 8000 --log-level warning &
API_PID=$!

cd /app/frontend
export PORT="${PORT:-7860}"
export HOSTNAME="0.0.0.0"
export BACKEND_URL="http://127.0.0.1:8000"
node server.js &
WEB_PID=$!

cleanup() {
  kill "$API_PID" "$WEB_PID" 2>/dev/null || true
}
trap cleanup TERM INT

# If either process exits, stop the other and let the platform restart us.
wait -n "$API_PID" "$WEB_PID"
cleanup
