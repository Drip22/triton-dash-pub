"""Expiry timers for submitted bids — pure date math, no I/O, fully testable.

Three clocks run on every submitted bid:
  - sub price-hold expiry  (pricing.sub_price_hold_until)  — after this, the
    sub's quoted cost is no longer guaranteed; re-confirm before re-affirming price
  - offer validity         (pricing.offer_valid_until)     — after this, our offer
    to the government lapses
  - days outstanding       (now - submitted_at)            — "N days, no decision"

Each timer reports a status: 'expired' (past), 'warn' (within WARN_DAYS), or 'ok'.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

WARN_DAYS = 7          # warn when a hold/validity date is this close
STALE_DAYS = 30        # flag a submitted bid with no decision after this many days


def _to_date(s: str | None) -> date | None:
    if not s:
        return None
    s = str(s).strip()
    # Accept bare 'YYYY-MM-DD' or full ISO datetimes.
    for parse in (
        lambda x: date.fromisoformat(x[:10]),
    ):
        try:
            return parse(s)
        except (ValueError, TypeError):
            continue
    return None


def _timer(label: str, target: str | None, today: date, warn_days: int = WARN_DAYS) -> dict | None:
    d = _to_date(target)
    if d is None:
        return None
    days = (d - today).days
    if days < 0:
        status = "expired"
    elif days <= warn_days:
        status = "warn"
    else:
        status = "ok"
    return {"key": label, "date": d.isoformat(), "days_left": days, "status": status}


def compute_timers(pricing: dict | None, submitted_at: str | None,
                   now: datetime | None = None) -> dict:
    """Build all timers + a days-outstanding counter for one bid.

    Returns:
      {
        timers: [ {key, date, days_left, status}, ... ],   # hold + validity
        days_outstanding: int | None,
        outstanding_status: 'ok'|'stale'|None,
        worst_status: 'expired'|'warn'|'stale'|'ok',       # for badge color
        any_warning: bool,
      }
    """
    pricing = pricing or {}
    now = now or datetime.now(timezone.utc)
    today = now.date()

    timers: list[dict] = []
    sph = _timer("sub_price_hold", pricing.get("sub_price_hold_until"), today)
    if sph:
        timers.append(sph)
    ov = _timer("offer_valid", pricing.get("offer_valid_until"), today)
    if ov:
        timers.append(ov)

    sub_d = _to_date(submitted_at)
    days_out = (today - sub_d).days if sub_d else None
    outstanding_status = None
    if days_out is not None:
        outstanding_status = "stale" if days_out >= STALE_DAYS else "ok"

    # worst_status priority for a single summary badge
    rank = {"expired": 3, "warn": 2, "stale": 2, "ok": 0}
    worst = "ok"
    for t in timers:
        if rank[t["status"]] > rank[worst]:
            worst = t["status"]
    if outstanding_status == "stale" and rank["stale"] > rank[worst]:
        worst = "stale"

    any_warning = worst in ("expired", "warn", "stale")
    return {
        "timers": timers,
        "days_outstanding": days_out,
        "outstanding_status": outstanding_status,
        "worst_status": worst,
        "any_warning": any_warning,
    }
