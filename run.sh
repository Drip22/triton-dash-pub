#!/bin/bash
# Triton Platform — start backend (8200) + frontend dev server (5173)
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

if [ ! -d venv ]; then
  echo "No venv found — run: python3 -m venv venv && venv/bin/pip install -r requirements.txt"
  exit 1
fi
if [ ! -d frontend/node_modules ]; then
  echo "Frontend deps missing — run: cd frontend && npm install"
  exit 1
fi

cleanup() { kill "$BACK_PID" "$FRONT_PID" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

echo "Starting backend on http://localhost:8200 ..."
venv/bin/uvicorn backend.main:app --port 8200 &
BACK_PID=$!

# Wait for the backend to be healthy BEFORE starting the frontend, so vite's
# /api proxy doesn't spew ECONNREFUSED while the backend is still booting. On a
# busy/iCloud-syncing disk the first import can take 20-40s, so allow up to 90s.
echo "Waiting for backend to be ready (first boot can be slow on a busy disk)…"
for i in $(seq 1 90); do
  if curl -s -o /dev/null http://localhost:8200/api/dashboard; then
    echo "Backend ready after ${i}s."
    break
  fi
  if ! kill -0 "$BACK_PID" 2>/dev/null; then
    echo "Backend process exited during startup — check the error above." >&2
    exit 1
  fi
  sleep 1
done

echo "Starting frontend dev server on http://localhost:5173 ..."
cd frontend && npm run dev &
FRONT_PID=$!

echo ""
echo "Triton Platform running:"
echo "  UI:  http://localhost:5173"
echo "  API: http://localhost:8200/api/dashboard"
echo "Ctrl+C to stop both."
wait
