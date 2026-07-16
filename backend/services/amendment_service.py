"""Amendment (SF30) watch — detect when a solicitation we're actively bidding
has changed since we last stored it.

The detection logic is a PURE function (`detect_amendment`) so it's unit-testable
offline against cached raw_json; the SAM re-fetch that feeds it lives in
sam_service.fetch_by_solnum (the metered part). An unacknowledged SF30 makes a
quote nonconforming, so catching a changed deadline / new amendment record before
submission is the whole point.
"""
from __future__ import annotations

from typing import Any


# Records come in two shapes: SAM-native (postedDate / responseDeadLine / noticeId)
# and action_pull (posted / deadline / notice_id). Normalize across both.

def _posted(rec: dict) -> str:
    return str(rec.get("postedDate") or rec.get("posted") or "")


def _deadline(rec: dict) -> str:
    return str(rec.get("responseDeadLine") or rec.get("deadline") or "")


def _notice_id(rec: dict) -> str:
    return str(rec.get("noticeId") or rec.get("notice_id") or "")


def _date_part(s: str) -> str:
    """Reduce a timestamp to its YYYY-MM-DD prefix so that
    '2026-07-06T14:00:00-04:00' and '2026-07-06' compare equal (the two shapes
    store deadlines in different precisions/timezones)."""
    return s[:10] if s else ""


def _newest(records: list[dict]) -> dict | None:
    """The most recently posted record in the set (SAM returns base + amendments)."""
    recs = [r for r in records if isinstance(r, dict)]
    if not recs:
        return None
    return max(recs, key=_posted)


def detect_amendment(stored_raw: dict, latest_records: list[dict]) -> dict[str, Any]:
    """Compare what we have stored against the live SAM records for the same
    solicitation number. Returns:
      {changed: bool, changes: [str], latest_deadline, latest_posted, latest_notice_id}

    Reliable signals only (any one trips `changed`):
      - the response deadline moved (compared on the date part),
      - the notice was re-posted on SAM more recently than we recorded it,
      - a record carries an explicit "amendment"/"modification" type marker.

    Deliberately does NOT flag on differing notice ids alone: action_pull-imported
    records carry a different id than SAM's canonical noticeId, so "another record
    exists" is not evidence of an amendment. Pure — no I/O.
    """
    newest = _newest(latest_records)
    if newest is None:
        # Nothing came back — can't confirm a change (treat as unchanged).
        return {"changed": False, "changes": [], "latest_deadline": _deadline(stored_raw),
                "latest_posted": _posted(stored_raw), "latest_notice_id": _notice_id(stored_raw)}

    stored_posted = _date_part(_posted(stored_raw))
    stored_deadline = _date_part(_deadline(stored_raw))
    latest_posted_full = _posted(newest)
    latest_deadline_full = _deadline(newest)
    latest_posted = _date_part(latest_posted_full)
    latest_deadline = _date_part(latest_deadline_full)

    changes: list[str] = []
    if stored_deadline and latest_deadline and latest_deadline != stored_deadline:
        changes.append(f"response deadline changed: {stored_deadline} → {latest_deadline}")
    if stored_posted and latest_posted and latest_posted > stored_posted:
        changes.append(f"re-posted on SAM: {stored_posted} → {latest_posted} (check for amendment)")
    type_markers = [str(r.get("type") or "") for r in latest_records if isinstance(r, dict)]
    if any("amendment" in t.lower() or "modification" in t.lower() for t in type_markers):
        changes.append("an amendment/modification-type record is present")

    return {
        "changed": bool(changes),
        "changes": changes,
        "latest_deadline": latest_deadline_full or _deadline(stored_raw),
        "latest_posted": latest_posted_full or _posted(stored_raw),
        "latest_notice_id": _notice_id(newest),
    }
