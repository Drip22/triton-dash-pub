"""Auto-fill the 8-item Stage-1 triage checklist from cheap, certain facts.

The triage checklist (TRIAGE_ITEMS in BidWorkspace.jsx) is the operator's go/no-go gate.
Most items are mechanical reads of the opportunity row or the SOW parse's boolean
determinations — this module derives ONLY those, so a human never has to click
through the obvious ones.

HARD RULE: never overwrite a manual answer. Any key already present as True/False
in the bid's triage_json is the operator's call and stays untouched. We only fill
keys that are currently unset (missing or null), and we record which keys we set
so the UI can badge them "auto".

Pure and offline-testable: `autofill_triage` takes plain dicts (the opp row as a
dict, the parse dict or None, the current bid triage dict) and returns the newly
derivable answers. No DB, no network.
"""
from __future__ import annotations

from datetime import datetime, timezone

# The triage keys, mirrored from frontend/src/pages/BidWorkspace.jsx TRIAGE_ITEMS.
# NOTE: pop_ca ("Place of performance in CA") was removed 2026-07: the operator bids
# nationwide (AR/WI/NJ/...) and sources subs per-metro, so out-of-CA is not a
# disqualifier. Old triage_json rows may still carry a stale pop_ca key — it is
# ignored everywhere (UI, autofill, workup gate).
TRIAGE_KEYS = [
    "notice_type",
    "set_aside",
    "naics_registered",
    "dollar_tier",
    "deadline_10d",
    "no_bonding",
    "no_cmmc",
]

# Notice types that satisfy the "Solicitation or Combined Synopsis/Solicitation" item.
_GOOD_NOTICE_TYPES = ("solicitation", "combined")

# Substrings that mark a red flag as a disqualifying-for-the-prime clearance/CMMC/ISO
# requirement (the kind that fails the no_cmmc item).
_CMMC_MARKERS = ("cmmc", "facility clearance", "security clearance", "clearance",
                 "iso 9001", "iso9001", " iso ", "as9100")


def _parse_iso(dt_str) -> datetime | None:
    if not dt_str:
        return None
    try:
        dt = datetime.fromisoformat(str(dt_str))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _is_set(bid_triage: dict, key: str) -> bool:
    """A triage item is 'answered' when its value is explicitly True or False.
    Missing keys and null values are unset (auto-fillable)."""
    return bid_triage.get(key) in (True, False)


def _bond_required(parse: dict) -> bool | None:
    """Whether a bond is required at/near submission, per the parse. New-shape
    parses carry the explicit boolean; older shapes may only carry red_flags."""
    if "bond_required_at_submission" in parse:
        return bool(parse.get("bond_required_at_submission"))
    # Old-shape fallback: infer from a bonding red flag.
    for f in parse.get("red_flags") or []:
        blob = f"{f.get('issue', '') or f.get('category', '')} {f.get('why', '') or f.get('detail', '')}".lower()
        if "bond" in blob:
            return True
    return None  # can't tell


def _has_cmmc_disqualifier(parse: dict) -> bool:
    """True if any red flag names a CMMC / clearance / ISO requirement — the kind
    of thing that fails the no_cmmc item."""
    for f in parse.get("red_flags") or []:
        blob = f"{f.get('issue', '') or f.get('category', '')} {f.get('why', '') or f.get('detail', '')}".lower()
        if any(m in blob for m in _CMMC_MARKERS):
            return True
    return False


def autofill_triage(
    opp_row: dict,
    parse: dict | None,
    bid_triage: dict,
    naics_basket: list[str] | None = None,
    now: datetime | None = None,
) -> dict:
    """Derive triage answers that can be read straight off the opp row + parse.

    Returns {"set": {key: bool, ...}, "skipped_existing": [keys...]}.
      - `set` holds ONLY newly-derived keys that were previously unset.
      - `skipped_existing` lists keys we could have derived but left alone because
        the operator already answered them (never overwrite a manual answer).

    `naics_basket` is the scan config's naics_codes (the "registered list"); when
    None, the naics_registered item is skipped (can't be determined). `parse` is
    the SowParse dict (sow_parses.result_json) or None when no parse exists yet.
    """
    opp_row = dict(opp_row or {})
    bid_triage = dict(bid_triage or {})
    now = now or datetime.now(timezone.utc)

    # candidates: key -> derived bool (only keys we could actually determine)
    candidates: dict[str, bool] = {}

    # --- From the opportunity row alone ---
    nt = (opp_row.get("notice_type") or "").strip().lower()
    if nt:
        candidates["notice_type"] = any(g in nt for g in _GOOD_NOTICE_TYPES)

    sa = (opp_row.get("set_aside") or "").strip().lower()
    if sa:
        # "Total Small Business" (or a plain small-business set-aside) passes.
        candidates["set_aside"] = ("total small business" in sa
                                   or "sba" in sa
                                   or ("small business" in sa and "8(a)" not in sa
                                       and "hubzone" not in sa and "sdvosb" not in sa
                                       and "wosb" not in sa and "service-disabled" not in sa))

    if naics_basket is not None:
        naics = (opp_row.get("naics") or "").strip()
        if naics:
            candidates["naics_registered"] = naics in set(naics_basket)

    dl = _parse_iso(opp_row.get("response_deadline"))
    if dl:
        candidates["deadline_10d"] = (dl - now).days >= 10

    # --- From the parse determinations ---
    if parse:
        bond = _bond_required(parse)
        if bond is not None:
            # no_bonding item: no bond required -> pass True; bond required -> fail.
            candidates["no_bonding"] = not bond

        # no_cmmc item: pass unless a disqualifying CMMC/clearance/ISO flag is present.
        candidates["no_cmmc"] = not _has_cmmc_disqualifier(parse)

        # dollar_tier only when confidently derivable. The parse rarely states a
        # firm contract dollar value, so we leave it unset unless a numeric award
        # ceiling is explicitly present on the opp row (below).

    # dollar_tier from the opp row's award band, only when confidently in-band.
    tier = _dollar_tier_from_opp(opp_row)
    if tier is not None:
        candidates["dollar_tier"] = tier

    # --- Apply the never-overwrite rule ---
    to_set: dict[str, bool] = {}
    skipped: list[str] = []
    for key, val in candidates.items():
        if _is_set(bid_triage, key):
            skipped.append(key)
        else:
            to_set[key] = val

    return {"set": to_set, "skipped_existing": skipped}




def _dollar_tier_from_opp(opp_row: dict) -> bool | None:
    """dollar_tier item = "$15K–$100K (first-rep band)". Only decide it when a
    numeric award value is explicitly on the opp row (min_award/max_award or an
    'award' amount in raw_json). Otherwise unset — the parse can't reliably
    price a contract, so we favor leaving it to the operator."""
    for key in ("award_amount", "estimated_value", "award_ceiling"):
        v = _num(opp_row.get(key))
        if v is not None:
            return 15_000 <= v <= 100_000
    return None


def _num(v) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None
