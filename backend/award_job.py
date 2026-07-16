"""Daily Award Watch poll — reusable job body.

Called two ways:
  - in-process by the APScheduler daily job wired in backend.main
  - standalone / cron:  venv/bin/python -m backend.award_job

Does TWO things per run, both quota-light:
  1. Award poll — one SAM call per submitted bid, detect + flag awards
     (delegates to backend.main._check_one_award, which also notifies).
  2. Expiry notify — for each submitted bid, fire a notification when a
     sub-price-hold / offer-validity timer newly enters warn/expired, de-duped
     per (timer, date) via bids.expiry_notified_json so it never re-spams.

Never changes a bid's stage — the operator confirms won/lost manually.

⚠️  Quota: 1 SAM call per submitted bid per run. Trivial on an entity-registered
    (Active SAM) 1,000/day key; still safe on a 10/day personal key for a handful
    of submitted bids, but the morning scan also competes for that budget.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

from dotenv import load_dotenv

from backend.db import APP_DIR, get_setting, init_db, set_setting
from backend.services import bid_timer_service, notify_service, sam_service, task_service


def _expiry_notify(db, notify_cfg: dict) -> int:
    """Notify on newly-warning/expired timers for submitted bids. Returns count
    of notifications actually sent."""
    if not notify_cfg.get("any_enabled"):
        return 0
    now = datetime.now(timezone.utc)
    sent = 0
    rows = db.execute(
        "SELECT o.notice_id, o.title, o.agency, b.pricing_json, b.submitted_at, "
        "b.expiry_notified_json FROM opportunities o "
        "JOIN bids b ON b.notice_id = o.notice_id WHERE o.stage = 'submitted'"
    ).fetchall()
    for r in rows:
        pricing = json.loads(r["pricing_json"] or "{}")
        notified = json.loads(r["expiry_notified_json"] or "{}")
        timers = bid_timer_service.compute_timers(pricing, r["submitted_at"], now)
        changed = False
        for t in timers["timers"]:
            if t["status"] not in ("warn", "expired"):
                continue
            # De-dupe: one alert per (timer, target-date). If the date changes
            # (re-quote), it re-notifies.
            stamp = f"{t['status']}:{t['date']}"
            if notified.get(t["key"]) == stamp:
                continue
            label = "Sub price-hold" if t["key"] == "sub_price_hold" else "Offer validity"
            when = "EXPIRED" if t["status"] == "expired" else f"expires in {t['days_left']}d"
            body = (f"{r['title']}\n{label} {when} (on {t['date']}).\n"
                    f"→ Re-confirm pricing / extend the offer in Triton.")
            res = notify_service.send_notification(notify_cfg, "⏰ Bid timer warning", body)
            if res["sent"]:
                notified[t["key"]] = stamp
                changed = True
                sent += 1
        if changed:
            db.execute("UPDATE bids SET expiry_notified_json = ? WHERE notice_id = ?",
                       (json.dumps(notified), r["notice_id"]))
    db.commit()
    return sent


def run_award_poll(db=None) -> dict:
    """Run the award poll + expiry notify against an open DB conn (opens its own
    if not given). Returns a summary dict. Safe to call from a scheduler."""
    # Imported here to avoid a circular import at module load (main imports services).
    from backend.main import _check_one_award, _notify_cfg, _submitted_opps

    own = db is None
    db = db or init_db()
    stamp = datetime.now(timezone.utc).isoformat()
    api_key = os.environ.get("SAM_API_KEY")
    try:
        if not api_key or api_key == "your_api_key_here":
            return {"ok": False, "error": "SAM_API_KEY not configured", "at": stamp}
        notify_cfg = _notify_cfg(db)
        rows = _submitted_opps(db)
        checked = awards = new_awards = api_calls = 0
        quota_hit = False
        for r in rows:
            try:
                res = _check_one_award(db, api_key, r, notify_cfg)
            except sam_service.RateLimitExceeded:
                quota_hit = True
                break
            except sam_service.SamApiError:
                continue
            checked += 1
            api_calls += res.get("api_calls_used", 0)
            awards += 1 if res.get("award_found") else 0
            new_awards += 1 if res.get("newly_detected") else 0
        db.commit()
        expiry_sent = _expiry_notify(db, notify_cfg)
        result = {"ok": True, "at": stamp, "submitted_bids": len(rows), "checked": checked,
                  "awards_detected": awards, "newly_detected": new_awards,
                  "api_calls_used": api_calls, "quota_hit": quota_hit,
                  "expiry_notifications_sent": expiry_sent}
        set_setting(db, "last_award_check_at", stamp)
        set_setting(db, "last_award_job_result", json.dumps(result))
        if new_awards:  # in-app bell notice on a newly-posted award (Discord still fires too)
            task_service.record(db, "award",
                                f"{new_awards} award notice(s) posted on submitted bid(s)",
                                "Confirm won/lost in Triton.", "/bids")
        return result
    finally:
        if own:
            db.close()


def main() -> int:
    load_dotenv(APP_DIR / ".env")
    res = run_award_poll()
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
