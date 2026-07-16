#!/bin/bash
# Triton Ops Dash — daily autonomous run (launchd-scheduled, no server needed).
#
# Order:  scan(+backfill)  ->  amendment (SF30) watch  ->  award poll
# Each job is independent and self-contained; a failure in one does not stop the
# others. All three notify to Discord on noteworthy events (new-amendment,
# award posted, bid-timer expiring) when a channel is configured.
#
# Scheduled by ~/Library/LaunchAgents/com.triton.opsdash.daily.plist. launchd
# re-runs a missed calendar job on the next wake, so on an Apple-Silicon Mac that
# slept overnight this runs the moment you open the laptop.
set -uo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1
PY="$DIR/venv/bin/python"
LOG="$DIR/logs/daily.log"
mkdir -p "$DIR/logs"

ts() { date '+%Y-%m-%d %H:%M:%S %z'; }

{
  echo "===== $(ts) — daily run start ====="
  echo "--- scan (+backfill) ---";        "$PY" -m backend.scan_job
  echo "--- amendment (SF30) watch ---";  "$PY" -m backend.amendment_job
  echo "--- award poll ---";              "$PY" -m backend.award_job
  echo "--- DQ retention cleanup ---";    "$PY" -m backend.dq_cleanup_job
  echo "===== $(ts) — daily run end ====="
  echo ""
} >> "$LOG" 2>&1
