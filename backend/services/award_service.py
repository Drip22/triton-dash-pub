"""Award Watch — detect when a solicitation we submitted on has been awarded.

The detection logic is a PURE function (`detect_award`) so it's unit-testable
offline against cached/synthetic SAM records; the metered SAM re-fetch that feeds
it lives in sam_service.fetch_awards_by_solnum. Mirrors amendment_service.

SAM's v2 search returns an Award Notice as an opportunity record with:
  - type == "Award Notice"  (ptype 'a')
  - an `award` object: {date, number, amount, awardee: {name, ueiSAM, ...}}
  - uiLink pointing at the public notice view

We capture awardee name, award amount, award date, and the notice link. We do
NOT decide won/lost — the operator confirms the outcome manually.
"""
from __future__ import annotations

import re
from typing import Any


def _is_award_notice(rec: dict) -> bool:
    """True if a SAM record is an Award Notice (by type string or presence of an
    award object with awardee/amount)."""
    if not isinstance(rec, dict):
        return False
    t = (rec.get("type") or rec.get("baseType") or "").lower()
    if "award" in t:
        return True
    award = rec.get("award")
    if isinstance(award, dict) and (award.get("awardee") or award.get("amount") or award.get("number")):
        return True
    return False


def _parse_amount(award: dict) -> float | None:
    raw = award.get("amount")
    if raw is None:
        return None
    try:
        return float(str(raw).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


def _awardee_name(award: dict) -> str | None:
    awardee = award.get("awardee")
    if isinstance(awardee, dict):
        return awardee.get("name") or None
    if isinstance(awardee, str):
        return awardee or None
    return None


def _link(rec: dict) -> str | None:
    nid = rec.get("noticeId") or ""
    return rec.get("uiLink") or (f"https://sam.gov/opp/{nid}/view" if nid else None)


def detect_award(records: list[dict]) -> dict[str, Any]:
    """Scan SAM records (returned for one solicitation number) for an Award Notice.

    Returns:
      {award_found, awardee_name, award_amount, award_date, award_number,
       award_notice_link, award_notice_id, source: 'sam'|None}

    Pure — no I/O. When no award record is present, award_found is False and the
    captured fields are None (the clean "no award yet" path).
    """
    empty = {
        "award_found": False,
        "awardee_name": None,
        "award_amount": None,
        "award_date": None,
        "award_number": None,
        "award_notice_link": None,
        "award_notice_id": None,
        "source": None,
    }
    awards = [r for r in (records or []) if _is_award_notice(r)]
    if not awards:
        return empty

    # If several award records, take the most recently posted one.
    awards.sort(key=lambda r: str(r.get("postedDate") or ""), reverse=True)
    rec = awards[0]
    award = rec.get("award") if isinstance(rec.get("award"), dict) else {}

    return {
        "award_found": True,
        "awardee_name": _awardee_name(award),
        "award_amount": _parse_amount(award),
        "award_date": award.get("date") or rec.get("postedDate") or None,
        "award_number": award.get("number") or None,
        "award_notice_link": _link(rec),
        "award_notice_id": rec.get("noticeId") or None,
        "source": "sam",
    }


# ---------- FPDS backstop matching ----------

def match_fpds_backstop(fpds_comps: list[dict], awarding_office: str | None,
                        naics: str | None) -> list[dict]:
    """Best-effort secondary signal: among FPDS ATOM comps (already fetched by
    NAICS), surface candidates whose contracting office / agency text references
    the awarding office (e.g. 'FA9999'). Pure — no I/O.

    This is a backstop only: FPDS doesn't key on solicitation number in the public
    feed, so matches are *candidates* for the operator to eyeball, not confirmations.
    """
    if not fpds_comps:
        return []
    office = (awarding_office or "").strip().lower()
    out: list[dict] = []
    for c in fpds_comps:
        hay = " ".join(str(c.get(k) or "") for k in ("agency", "sub_agency", "award_id", "recipient")).lower()
        office_hit = bool(office) and (office in hay or re.search(re.escape(office), hay) is not None)
        naics_hit = naics is not None and str(c.get("naics") or "") == str(naics)
        if office_hit or (naics_hit and office == ""):
            out.append({**c, "_match": "office" if office_hit else "naics"})
    return out
