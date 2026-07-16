"""Standalone, cron-able morning scan.

Runs ONE scan pass against the saved scan config, persists results to triton.db,
and records the outcome in settings (last_auto_scan_at / last_auto_scan_result).
Reuses backend.main.perform_scan, so it behaves exactly like the dashboard's
"Run Scan" button — no server needs to be running.

⚠️  DO NOT enable this in cron until SAM registration is Active and the 1,000/day
    entity key is in .env. On the 10/day personal key an unattended daily scan
    will exhaust the quota and leave nothing for descriptions/enrichment.

Enable after the key swap with a crontab line like (7am daily):
    0 7 * * * cd "/path/to/triton-platform" && \
      venv/bin/python -m backend.scan_job >> backend/scan_job.log 2>&1

Manual test (uses one quota budget): venv/bin/python -m backend.scan_job
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

from dotenv import load_dotenv

from backend.db import APP_DIR, init_db, set_setting
from backend.main import (_load_scan_config, backfill_descriptions_core,
                          perform_scan, sow_enrich_core)
from backend.services import sam_service, task_service


def main() -> int:
    load_dotenv(APP_DIR / ".env")
    api_key = os.environ.get("SAM_API_KEY")
    stamp = datetime.now(timezone.utc).isoformat()
    if not api_key or api_key == "your_api_key_here":
        print(f"[{stamp}] SCAN ABORTED — SAM_API_KEY not configured in .env")
        return 1

    db = init_db()
    try:
        cfg = _load_scan_config(db)
        task_id = task_service.start(db, "scan", "Daily contract scan", "/pipeline")
        try:
            result = perform_scan(db, cfg, api_key)
        except (sam_service.RateLimitExceeded, sam_service.SamApiError) as e:
            print(f"[{stamp}] SCAN FAILED — {type(e).__name__}: {e}")
            set_setting(db, "last_auto_scan_at", stamp)
            set_setting(db, "last_auto_scan_result", json.dumps({"error": str(e)}))
            task_service.error(db, task_id, f"scan failed: {e}")
            return 2
        set_setting(db, "last_auto_scan_at", stamp)
        set_setting(db, "last_auto_scan_result", json.dumps(result))
        print(f"[{stamp}] SCAN OK — fetched={result['fetched']} new={result['new']} "
              f"classified={result['classified']} api_calls={result['api_calls_used']} "
              f"warnings={len(result['warnings'])}")
        # Chain a backfill pass so any new opps the scan didn't classify inline
        # (e.g. quota ran out mid-scan) get their tier/flags filled.
        try:
            bf = backfill_descriptions_core(db, api_key, limit=200)
            print(f"[{stamp}] BACKFILL — classified={bf['classified']} "
                  f"remaining={bf['remaining']} api_calls={bf['api_calls_used']} "
                  f"quota_hit={bf['quota_hit']}")
            set_setting(db, "last_auto_backfill_result", json.dumps(bf))
        except Exception as e:  # noqa: BLE001 — backfill is a bonus, never fail the scan
            print(f"[{stamp}] BACKFILL skipped — {type(e).__name__}: {e}")
        # SOW-enrich: download + Claude-parse the PWS for a capped batch of the
        # freshest in-scope opps, merging authoritative DQ/downgrade flags.
        # Fail-safe + quota-capped; only sets flags, never moves a stage.
        try:
            se = sow_enrich_core(db, api_key)
            print(f"[{stamp}] SOW-ENRICH — enriched={se['enriched']} "
                  f"flagged_dq={se['flagged_dq']} targeted={se['targeted']} "
                  f"sam_calls={se['sam_calls']} errors={se['errors']}"
                  + (f" skipped={se['skipped']}" if se.get("skipped") else ""))
            set_setting(db, "last_auto_sow_enrich_result", json.dumps(se))
        except Exception as e:  # noqa: BLE001 — enrich is a bonus, never fail the scan
            print(f"[{stamp}] SOW-ENRICH skipped — {type(e).__name__}: {e}")
        task_service.done(db, task_id, f"{result['new']} new contract(s) found", "/pipeline")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
