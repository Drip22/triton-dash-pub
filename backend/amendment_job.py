"""Daily amendment (SF30) watch — standalone / cron runner.

Sweeps every actively-pursued notice (triage/bid/drafting/submitted) that has a
solicitation number and re-fetches it from SAM to detect changes since we stored
it: a moved response deadline, a re-post, or an explicit amendment record. On a
NEW change it fires a (de-duped) Discord/email notification — an unacknowledged
SF30 makes a quote nonconforming, so this is the thing you want to catch.

  standalone / cron:  venv/bin/python -m backend.amendment_job

⚠️  Quota: 1 SAM call per actively-pursued notice that has a solicitation number.
    Trivial on the entity-registered 1,000/day key.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

from dotenv import load_dotenv

from backend.db import APP_DIR, init_db, set_setting
from backend.services import sam_service, task_service


def run_amendment_poll(db=None) -> dict:
    """Run the amendment sweep against an open db conn (opens its own if not
    given). Returns a summary dict. Safe to call from a scheduler."""
    from backend.main import WATCH_STAGES, _check_one_amendment, _notify_cfg

    own = db is None
    db = db or init_db()
    stamp = datetime.now(timezone.utc).isoformat()
    api_key = os.environ.get("SAM_API_KEY")
    try:
        if not api_key or api_key == "your_api_key_here":
            return {"ok": False, "error": "SAM_API_KEY not configured", "at": stamp}
        notify_cfg = _notify_cfg(db)
        rows = db.execute(
            f"SELECT notice_id, raw_json FROM opportunities "
            f"WHERE stage IN ({','.join('?' * len(WATCH_STAGES))})",
            WATCH_STAGES,
        ).fetchall()
        checked = changed = notified = api_calls = 0
        quota_hit = False
        for r in rows:
            raw = json.loads(r["raw_json"]) if r["raw_json"] else {}
            try:
                res = _check_one_amendment(db, api_key, r["notice_id"], raw, notify_cfg)
            except sam_service.RateLimitExceeded:
                quota_hit = True
                break
            except sam_service.SamApiError:
                continue
            checked += 1
            api_calls += res.get("api_calls_used", 0)
            changed += 1 if res.get("changed") else 0
            notified += 1 if res.get("notified") else 0
        db.commit()
        result = {"ok": True, "at": stamp, "candidates": len(rows), "checked": checked,
                  "changed": changed, "notifications_sent": notified,
                  "api_calls_used": api_calls, "quota_hit": quota_hit}
        set_setting(db, "last_amendment_poll_at", stamp)
        set_setting(db, "last_amendment_poll_result", json.dumps(result))
        if changed:  # only surface when something actually moved (no daily 0-noise)
            task_service.record(db, "amendment",
                                f"{changed} solicitation(s) amended (SF30 watch)",
                                "Review active bids before the deadline.", "/bids")
        return result
    finally:
        if own:
            db.close()


def main() -> int:
    load_dotenv(APP_DIR / ".env")
    res = run_amendment_poll()
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
