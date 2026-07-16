"""Composite best-fit scoring for opportunities.

Turns the Stage-1 triage checklist + broker-readiness signals into a single
0-100 score so the "New" column can surface the opportunities worth looking at
first. Pure function (no I/O) so it's unit-testable; the caller supplies the
sub roster and scan context.

Score is intentionally transparent: every point comes with a reason string.
"""
from __future__ import annotations

from datetime import datetime, timezone

# NAICS weighting is FLAT (equal weight) within a tier — every core code is a
# first-rep focus and must score the same, so a 561790 (other services to
# buildings) opp is worth exactly as much as a 561720 (janitorial) one.
CORE_NAICS = {"561720", "561730", "561740", "561790", "238320"}  # 5 light-services codes
# Provisional core — included for ranking now; scanner-config TBD (these aren't
# yet in the scan NAICS list, so they only show up via manual / cross-NAICS adds).
INCLUDED_NAICS = {"811310", "562991", "238990"}
SECONDARY_NAICS = {"561210", "561499", "561990", "541611", "562112"}

# Hard auto-DQ flags. If any is truthy, the opp is killed outright (score 0):
# these are the four traps a new, thinly-capitalized broker cannot clear at
# submission/award — a bond, a past-performance minimum, a license the prime
# itself must hold, or a clearance/CMMC requirement. (flag -> DQ reason)
DQ_FLAGS = {
    "bonding_required": "AUTO-DQ: bond at submission/award",
    "past_perf_min": "AUTO-DQ: past-performance minimum",
    "prime_license": "AUTO-DQ: prime must hold license/cert",
    "cmmc": "AUTO-DQ: clearance/CMMC",
}

# Penalty flags (NOT kills). (penalty, label). Monthly prime-led on-site QC is
# the validated travel trap (the prime, not the sub, has to be physically
# present every month); recurring/multi-year just adds option-period risk.
# Davis-Bacon is deliberately NOT a penalty: it's prevailing wage (a sub pricing
# input, like SCA), and the basket now includes construction trades (238320
# painting, 238990 fence) where it's normal — penalizing it would wrongly
# downgrade exactly those opps. It's surfaced as an informational reason in
# score_fit (0 pts). Site-visit is handled separately (geo-aware) in score_fit.
FLAG_INFO = {
    "monthly_prime_qc": (-25, "⚠ monthly prime on-site QC"),
    "recurring": (-10, "recurring/multi-year"),
}

# SoCal places within ~4 driving hours of San Diego. A *mandatory* site visit
# inside this radius is repable by a local sub (no penalty); outside it, the
# opp is flagged for per-opp review (penalty), never auto-DQ'd. Matched as a
# case-insensitive substring against the place-of-performance text.
_SOCAL_WITHIN_4HR_SD = (
    "SAN DIEGO", "CORONADO", "MIRAMAR", "CAMP PENDLETON", "OCEANSIDE", "CARLSBAD",
    "CHULA VISTA", "EL CENTRO", "IMPERIAL", "YUMA", "LOS ANGELES", "LONG BEACH",
    "EL SEGUNDO", "RIVERSIDE", "SAN BERNARDINO", "BARSTOW", "YERMO",
    "TWENTYNINE PALMS", "EDWARDS", "FORT IRWIN", "CHINA LAKE", "RIDGECREST",
    "VICTORVILLE", "PALMDALE", "LANCASTER", "VENTURA", "PORT HUENEME", "ANAHEIM",
    "IRVINE", "SANTA ANA", "ORANGE, CA", "ESCONDIDO", "VISTA, CA",
)

SUB_STATUS_POINTS = {"active": 22, "engaged": 14, "contacted": 8, "identified": 5}


def _days_to_deadline(deadline: str | None) -> int | None:
    if not deadline:
        return None
    try:
        dt = datetime.fromisoformat(deadline)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (dt - datetime.now(timezone.utc)).days
    except ValueError:
        return None


def _within_4hr_sd(pop: str | None) -> bool:
    """True if the place-of-performance text names a SoCal location within ~4
    driving hours of San Diego (i.e. a local sub can attend a mandatory site
    visit). Case-insensitive substring match; False when pop is falsy."""
    if not pop:
        return False
    up = pop.upper()
    return any(place in up for place in _SOCAL_WITHIN_4HR_SD)


def _norm_set_aside(s: str | None) -> str | None:
    if not s:
        return None
    t = s.upper()
    if "8(A)" in t or t == "8A":
        return "8A"
    if "SERVICE-DISABLED" in t or "SDVOSB" in t:
        return "SDVOSBC"
    if "WOMEN" in t or "WOSB" in t:
        return "WOSB"
    if "HUBZONE" in t:
        return "HZC"
    if "TOTAL SMALL BUSINESS" in t or "SMALL BUSINESS SET" in t or t == "SBA":
        return "SBA"
    return t.strip() or None


def score_fit(opp: dict, subs_for_naics: list[dict], opp_state: str | None,
              config_set_aside: str | None, market_supply: int | None = None) -> dict:
    """Return {score, grade, reasons}. opp is an opportunities-table row dict;
    subs_for_naics is the roster filtered to this opp's NAICS; market_supply is
    the cached count of small-biz suppliers for this NAICS+state (USAspending),
    used as an automatic readiness fallback when the roster has no match."""
    flags = opp.get("flags") or {}

    # Hard auto-DQ — kill before any scoring. Any of these traps (bond,
    # past-perf minimum, prime-held license, clearance/CMMC) makes the opp
    # unbiddable for a new broker. Grade "DQ" is safe: the only consumers are
    # main.py (passes grade straight to JSON) and the frontend FitBadge, which
    # falls back to the neutral "D" style for any unknown grade and sorts by
    # the numeric score (0 -> bottom). Collect every matching reason.
    dq_reasons = [msg for flag, msg in DQ_FLAGS.items() if flags.get(flag)]
    if dq_reasons:
        return {"score": 0, "grade": "DQ", "reasons": dq_reasons}

    score = 0.0
    reasons: list[str] = []

    # Compliance tier (the "Tier" preference)
    tier = opp.get("tier")
    if tier == "tier1":
        score += 25; reasons.append("Tier 1 (no 50% clause)")
    elif tier == "tier2":
        score += 8; reasons.append("Tier 2 (52.219-14)")
    else:
        score += 5

    # Instrument: RFQ lets us walk if a sub falls through
    instr = opp.get("instrument_type")
    score += {"rfq": 10, "combined": 6, "rfp": 2}.get(instr, 4)
    if instr in ("rfq", "combined"):
        reasons.append(instr.upper())

    # Lead time
    days = _days_to_deadline(opp.get("response_deadline"))
    if days is None:
        score += 5
    elif days >= 21:
        score += 15; reasons.append(f"{days}d lead")
    elif days >= 10:
        score += 10; reasons.append(f"{days}d lead")
    elif days >= 5:
        score += 5; reasons.append(f"{days}d lead (tight)")
    else:
        reasons.append(f"{days}d lead (very tight)")

    # NAICS focus — flat weight: every core / provisional-core code is +15.
    naics = (opp.get("naics") or "").strip()
    if naics in CORE_NAICS:
        score += 15; reasons.append("core NAICS")
    elif naics in INCLUDED_NAICS:
        score += 15; reasons.append("core NAICS (provisional)")
    elif naics in SECONDARY_NAICS:
        score += 8; reasons.append("secondary NAICS")
    else:
        score += 2

    # Set-aside match
    if config_set_aside and _norm_set_aside(opp.get("set_aside")) == _norm_set_aside(config_set_aside):
        score += 8; reasons.append("set-aside match")

    # Caution flags (penalties, not kills). `flags` was loaded at the top.
    for flag, (penalty, label) in FLAG_INFO.items():
        if flags.get(flag):
            score += penalty
            reasons.append(label)

    # Davis-Bacon: informational only (0 pts). Prevailing wage is a sub pricing
    # input, not a barrier — and construction trades (fence/paint) are in-basket.
    if flags.get("davis_bacon_suspect"):
        reasons.append("Davis-Bacon (prevailing wage — sub prices it)")

    # Site visit — geo-aware, flagged for per-opp review (never a kill). A
    # mandatory visit inside our SoCal radius costs nothing (a local sub reps
    # it); one outside it is a review item (can a sub stand in?), not a DQ.
    if flags.get("site_visit"):
        if not flags.get("site_visit_mandatory"):
            score += -2; reasons.append("site visit (optional)")
        elif _within_4hr_sd(opp.get("place_of_performance")):
            reasons.append("mandatory site visit — within SoCal")  # 0 penalty
        else:
            score += -8
            reasons.append("mandatory site visit >4hr SD — confirm sub can rep (REVIEW)")

    # Sub readiness — strongest "can we actually staff this?" signal
    if subs_for_naics:
        best_status = max(
            (s.get("status") for s in subs_for_naics),
            key=lambda st: SUB_STATUS_POINTS.get(st, 0),
        )
        pts = SUB_STATUS_POINTS.get(best_status, 0)
        sub_pts = pts
        label = f"{best_status} sub" if pts else None
        # same-state bonus (prefer the standardized state column, fall back to location text)
        if opp_state:
            st = opp_state.upper()
            same_state = any(
                (s.get("state") or "").upper() == st
                or (s.get("location") or "").upper().rstrip().endswith(f", {st}")
                for s in subs_for_naics
            )
            if same_state:
                sub_pts = min(sub_pts + 5, 25)
                label = (label or "sub") + " in state"
        score += min(sub_pts, 25)
        if label:
            reasons.append(label + " ready")
    elif market_supply:
        # No roster sub, but USAspending shows suppliers exist here = recruitable
        if market_supply >= 20:
            score += 10; reasons.append(f"{market_supply}+ market suppliers")
        elif market_supply >= 5:
            score += 7; reasons.append(f"{market_supply} market suppliers")
        elif market_supply >= 1:
            score += 4; reasons.append(f"{market_supply} market supplier(s)")
    else:
        reasons.append("no roster sub / thin market")

    score = max(0, min(100, round(score)))
    grade = "A" if score >= 70 else "B" if score >= 50 else "C" if score >= 30 else "D"
    return {"score": score, "grade": grade, "reasons": reasons}
