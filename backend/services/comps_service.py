"""Comparable-award lookup: USAspending (primary) + FPDS ATOM feed (best-effort).

Every fetch persists rows into the `comps` table — that table accretes into
the pricing benchmark DB (Master Plan, Intel module Phase 2).
"""
from __future__ import annotations

import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import requests

USASPENDING_URL = "https://api.usaspending.gov/api/v2/search/spending_by_award/"
FPDS_ATOM_URL = "https://www.fpds.gov/ezsearch/FEEDS/ATOM"

US_STATE_CODES = {
    "AL", "AK", "AZ", "IL", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
    "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC", "PR", "GU", "VI",
}


def parse_state_from_pop(pop: str | None) -> str | None:
    """Pull a 2-letter state code out of a free-text place of performance."""
    if not pop:
        return None
    for token in re.split(r"[,\s]+", pop.upper()):
        if token in US_STATE_CODES:
            return token
    return None


def last_three_fiscal_years() -> list[dict]:
    """Federal FY runs Oct 1 - Sep 30. Return the last 3 FYs incl. current."""
    now = datetime.now(timezone.utc)
    fy = now.year + (1 if now.month >= 10 else 0)
    periods = []
    for y in range(fy - 2, fy + 1):
        periods.append({"start_date": f"{y - 1}-10-01", "end_date": f"{y}-09-30"})
    return periods


def fetch_usaspending_comps(naics: str, state: str | None, limit: int = 50) -> list[dict]:
    """POST to USAspending spending_by_award (no auth). Returns normalized comp dicts.

    Amount band 5K-500K keeps the comp pool in broker-relevant territory —
    without it the top-N by amount is all $4M+ megaprime contracts.
    """
    filters: dict = {
        "naics_codes": [naics],
        "time_period": last_three_fiscal_years(),
        "award_type_codes": ["A", "B", "C", "D"],
        "award_amounts": [{"lower_bound": 5000, "upper_bound": 500000}],
    }
    if state:
        filters["place_of_performance_locations"] = [{"country": "USA", "state": state}]

    payload = {
        "filters": filters,
        "fields": [
            "Award ID", "Recipient Name", "Award Amount", "Start Date",
            "End Date", "Awarding Agency", "Awarding Sub Agency",
            "NAICS", "PSC", "Contract Award Type", "generated_internal_id",
        ],
        "sort": "Award Amount",
        "order": "desc",
        "limit": limit,
        "page": 1,
    }
    resp = requests.post(USASPENDING_URL, json=payload, timeout=30)
    resp.raise_for_status()
    results = resp.json().get("results", [])
    comps = []
    for r in results:
        agency = r.get("Awarding Agency") or ""
        sub = r.get("Awarding Sub Agency") or ""
        gen_id = r.get("generated_internal_id")
        psc = r.get("PSC") or {}
        comps.append({
            "naics": naics,
            "psc": (psc.get("code") if isinstance(psc, dict) else psc) or None,
            "agency": f"{agency} / {sub}".strip(" /"),
            "sub_agency": sub or None,
            "award_type": r.get("Contract Award Type"),
            "generated_internal_id": gen_id,
            "place": state,
            "recipient": r.get("Recipient Name"),
            "amount": r.get("Award Amount"),
            "period_start": r.get("Start Date"),
            "period_end": r.get("End Date"),
            "source": "usaspending",
            "award_id": r.get("Award ID"),
            "url": f"https://www.usaspending.gov/award/{gen_id}" if gen_id else None,
        })
    return comps


# FPDS ATOM namespaces
_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "ns1": "https://www.fpds.gov/FPDS",
}


def fetch_fpds_comps(naics: str, max_entries: int = 10) -> list[dict]:
    """Best-effort parse of the FPDS public ATOM feed for recent awards by NAICS.

    FPDS feed structure shifts; failures return [] rather than raising.
    """
    try:
        resp = requests.get(
            FPDS_ATOM_URL,
            params={
                "FEEDNAME": "PUBLIC",
                # Field name verified against the live feed: bare NAICS_CODE
                # returns an empty feed; PRINCIPAL_NAICS_CODE (quoted) works.
                "q": f'PRINCIPAL_NAICS_CODE:"{naics}"',
                "sortBy": "SIGNED_DATE",
                "desc": "Y",
            },
            timeout=30,
        )
        if resp.status_code != 200:
            return []
        root = ET.fromstring(resp.content)
    except (requests.RequestException, ET.ParseError):
        return []

    comps = []
    for entry in root.findall("atom:entry", _NS)[:max_entries]:
        try:
            # Award data is nested under <content><ns1:award>...
            def find_text(path: str) -> str | None:
                el = entry.find(path, _NS)
                return el.text if el is not None else None

            def find_attr(path: str, attr: str) -> str | None:
                el = entry.find(path, _NS)
                return el.get(attr) if el is not None else None

            base = "atom:content/ns1:award/"
            amount = find_text(base + "ns1:dollarValues/ns1:obligatedAmount")
            recipient = find_text(
                base + "ns1:vendor/ns1:vendorHeader/ns1:vendorName"
            )
            agency = find_attr(
                base + "ns1:purchaserInformation/ns1:contractingOfficeAgencyID",
                "name",
            )
            piid = find_text(base + "ns1:awardID/ns1:awardContractID/ns1:PIID")
            start = find_text(base + "ns1:relevantContractDates/ns1:effectiveDate")
            end = find_text(
                base + "ns1:relevantContractDates/ns1:ultimateCompletionDate"
            )
            pop_state = find_text(
                base + "ns1:placeOfPerformance/ns1:principalPlaceOfPerformance/ns1:stateCode"
            )
            amt = float(amount) if amount else 0.0
            if not recipient or amt == 0.0:
                continue  # skip $0 contract mods — not usable price anchors
            # ATOM entry's own alternate link points to the FPDS record view
            link_el = entry.find("atom:link", _NS)
            entry_url = link_el.get("href") if link_el is not None else None
            comps.append({
                "naics": naics,
                "psc": None,
                "agency": agency,
                "place": pop_state,
                "recipient": recipient,
                "amount": amt,
                "period_start": (start or "")[:10] or None,
                "period_end": (end or "")[:10] or None,
                "source": "fpds",
                "award_id": piid,
                "url": entry_url,
            })
        except (ValueError, AttributeError):
            continue
    return comps


def persist_comps(conn: sqlite3.Connection, comps: list[dict]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    for c in comps:
        conn.execute(
            "INSERT INTO comps (naics, psc, agency, place, recipient, amount, "
            "period_start, period_end, source, award_id, url, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                c.get("naics"), c.get("psc"), c.get("agency"), c.get("place"),
                c.get("recipient"), c.get("amount"), c.get("period_start"),
                c.get("period_end"), c.get("source"), c.get("award_id"),
                c.get("url"), now,
            ),
        )
    conn.commit()


_AGENCY_STOP = {
    "department", "office", "agency", "bureau", "states", "united", "the",
    "and", "service", "services", "national", "federal", "general",
    "administration", "command", "center", "region", "regional",
}


def _agency_match(comp_agency: str | None, opp_agency: str | None) -> bool:
    """Loose match: any distinctive whole word from the opp agency path
    appears in the comp agency (generic govt words excluded)."""
    if not comp_agency or not opp_agency:
        return False
    comp_l = comp_agency.lower()
    words = {w for w in re.split(r"[.,/\s]+", opp_agency.lower()) if len(w) > 3}
    return any(
        re.search(rf"\b{re.escape(w)}\b", comp_l) for w in words - _AGENCY_STOP
    )


def rank_comps(comps: list[dict], opp_agency: str | None, target_amount: float = 57500.0) -> list[dict]:
    """Same-agency first, then amount proximity to the target band midpoint
    ($15K-$100K first-rep band => 57.5K default)."""
    def key(c: dict):
        same_agency = _agency_match(c.get("agency"), opp_agency)
        amt = c.get("amount") or 0
        return (0 if same_agency else 1, abs(amt - target_amount))

    ranked = sorted(comps, key=key)
    for c in ranked:
        c["same_agency"] = _agency_match(c.get("agency"), opp_agency)
    return ranked


def compute_anchor(ranked_comps: list[dict]) -> dict:
    """If a same-agency comp exists, anchor on it; suggested bid = 95% of anchor."""
    for c in ranked_comps:
        if c.get("same_agency") and c.get("amount"):
            return {
                "anchor": c["amount"],
                "anchor_source": c.get("award_id"),
                "anchor_recipient": c.get("recipient"),
                "suggested_bid": round(0.95 * c["amount"], 2),
                "basis": "same-agency comp",
            }
    return {"anchor": None, "suggested_bid": None, "basis": "no same-agency comp found"}


# ---------- Similarity-weighted anchor (avg of top-5 closest-fitting awards) ----------

# SAM publishes set-aside as a long human string; USAspending uses short codes.
# Normalize both to a code so the dimension can actually match.
def normalize_set_aside(s: str | None) -> str | None:
    if not s:
        return None
    t = s.upper()
    if "8(A)" in t or "8A" in t:
        return "8A"
    if "SERVICE-DISABLED" in t or "SDVOSB" in t:
        return "SDVOSBC"
    if "WOMEN" in t or "WOSB" in t:
        return "WOSB"
    if "HUBZONE" in t or "HZ" in t:
        return "HZC"
    if "TOTAL SMALL BUSINESS" in t or t in ("SBA", "SBP") or "SMALL BUSINESS SET" in t:
        return "SBA"
    return t.strip() or None

AWARD_DETAIL_URL = "https://api.usaspending.gov/api/v2/awards/{}/"
DETAIL_FETCH_CAP = 12  # how many top first-pass candidates to enrich with detail


def enrich_comp_detail(comp: dict) -> None:
    """Best-effort: pull city/county/set-aside from the award detail endpoint
    (free, no key). Mutates comp in place; failures leave fields absent."""
    gid = comp.get("generated_internal_id")
    if not gid:
        return
    try:
        resp = requests.get(AWARD_DETAIL_URL.format(gid), timeout=20)
        if resp.status_code != 200:
            return
        d = resp.json()
        pop = d.get("place_of_performance") or {}
        ltc = d.get("latest_transaction_contract_data") or {}
        comp["pop_city"] = pop.get("city_name")
        comp["pop_county"] = pop.get("county_name")
        comp["set_aside"] = ltc.get("type_set_aside")
    except (requests.RequestException, ValueError):
        return


def _months(period_start: str | None, period_end: str | None) -> float | None:
    a, b = (period_start or "")[:10], (period_end or "")[:10]
    try:
        from datetime import date
        sa = date.fromisoformat(a)
        sb = date.fromisoformat(b)
        return max((sb - sa).days / 30.44, 0)
    except ValueError:
        return None


# ======================================================================
# Comps sizing v2 — per-year normalization, duration fit, anchor trimming.
#
# An empirical probe of 200 real USAspending award descriptions in NAICS
# 561730/561720 found ZERO (0/200) carried a unit quantity (sq ft, acres,
# linear ft, etc.) in free text — quantity-based size matching is therefore
# a dead end and is NOT implemented here. What the descriptions DO carry
# reliably: Start/End dates (100%) and, often, an option-year/base-year
# marker ("OPTION YR #1", "OY 3", "BASE YEAR"). That marker means the award
# AMOUNT is one year of a multi-year vehicle, not the vehicle total — mixing
# those with true multi-year totals inflates/deflates the anchor. B1/B2/B3
# below annualize amounts, score duration fit, and trim size outliers so the
# anchor compares apples to apples without ever inventing quantities.
# ======================================================================

# Case-insensitive: OPTION YR/OPTION YEAR/OY #n/BASE YEAR/BASE PERIOD, plus
# common short forms seen in USAspending descriptions (OY1, OY 2, OY#3).
_OPTION_YEAR_RE = re.compile(
    r"\bOPTION\s*(?:YR|YEAR)\b|\bOY\s*#?\s*\d+\b|\bBASE\s*(?:YEAR|PERIOD)\b",
    re.IGNORECASE,
)

# "90-day", "within 75 days", "120 day" style one-time windows.
_ONE_TIME_DAYS_RE = re.compile(r"\b(\d{1,3})\s*-?\s*day", re.IGNORECASE)
# "base + N option year(s)", "base year plus 4 option years", "multi-year",
# "multiyear", explicit IDIQ/BPA vehicle language.
_MULTI_YEAR_TEXT_RE = re.compile(
    r"\bbase\s*(?:\+|\band\b|\bplus\b)?\s*\d+\s*option\s*year|"
    r"\bmulti-?year\b|\bIDIQ\b|\bBPA\b|\boption\s*year",
    re.IGNORECASE,
)
_ONE_TIME_TEXT_RE = re.compile(
    r"\bone[- ]time\b|\bsingle\s*(?:period|job|task)\b", re.IGNORECASE
)


def _has_option_year_marker(text: str | None) -> bool:
    return bool(text and _OPTION_YEAR_RE.search(text))


def annualize_comp(comp: dict) -> dict:
    """PURE-ish: returns comp with `annualized_amount` + `annualize_basis`
    added (does not mutate the input; caller decides whether to keep both).

    Basis precedence:
      1. option_year_marker — description flags this amount as ONE YEAR of a
         multi-year vehicle (OPTION YR/OY #n/BASE YEAR/etc). Already per-year:
         annualized_amount = amount.
      2. span_divided — no OY marker, but period_start/end span > ~1.2 years:
         annualized_amount = amount / years (years floored at 1.0 so a
         12-13 month job isn't divided by ~1.02 and barely moved, but a
         multi-year span is divided down to a per-year rate).
      3. single_period — span <= ~1.2 years (or unmeasurable but a marker
         wasn't found): annualized_amount = amount, unchanged.
      4. unknown — amount missing, or dates missing/unparseable: amount is
         passed through unchanged (or None) so downstream math degrades
         gracefully instead of raising.
    """
    out = dict(comp)
    amount = comp.get("amount")
    if amount is None:
        out["annualized_amount"] = None
        out["annualize_basis"] = "unknown"
        return out

    desc = comp.get("description") or ""
    if _has_option_year_marker(desc):
        out["annualized_amount"] = amount
        out["annualize_basis"] = "option_year_marker"
        return out

    years = _months(comp.get("period_start"), comp.get("period_end"))
    years = (years / 12.0) if years is not None else None
    if years is None:
        out["annualized_amount"] = amount
        out["annualize_basis"] = "unknown"
        return out

    if years > 1.2:
        years = max(years, 1.0)
        out["annualized_amount"] = round(amount / years, 2)
        out["annualize_basis"] = "span_divided"
    else:
        out["annualized_amount"] = amount
        out["annualize_basis"] = "single_period"
    return out


# ---------- B2: duration-class fit ----------

def duration_class_from_parse(parse: dict | None, opp_flags: dict | None = None) -> str | None:
    """PURE: infer the SUBJECT contract's expected duration class.

    Checks, in order: (1) new-shape explicit boolean `recurring_multiyear`
    (authoritative when present), (2) free text across key_dates/what_it_is/
    scope_summary/key_tasks for multi-year vehicle language (base + N option
    years, IDIQ, BPA, "multi-year") vs a one-time N-day window, (3) the
    opportunity's `flags_json` "recurring" flag as a last-resort fallback.
    Returns 'one_time', 'multi_year', or None when nothing is discernible."""
    if parse:
        if parse.get("recurring_multiyear") is True:
            return "multi_year"
        if parse.get("recurring_multiyear") is False:
            # Explicit false is still a strong signal UNLESS the text clearly
            # says otherwise (older/inconsistent parses) — check text next
            # before trusting it, since only the new shape sets this field.
            pass

        blob_parts: list[str] = []
        for key in ("key_dates", "what_it_is", "scope_summary", "key_tasks"):
            v = parse.get(key)
            if isinstance(v, str):
                blob_parts.append(v)
            elif isinstance(v, list):
                blob_parts.extend(x for x in v if isinstance(x, str))
        blob = " ".join(blob_parts)
        if blob:
            if _MULTI_YEAR_TEXT_RE.search(blob):
                return "multi_year"
            if _ONE_TIME_TEXT_RE.search(blob) or _ONE_TIME_DAYS_RE.search(blob):
                return "one_time"

        if parse.get("recurring_multiyear") is False:
            return "one_time"

    if opp_flags and opp_flags.get("recurring") is True:
        return "multi_year"
    return None


def comp_duration_class(comp: dict) -> str | None:
    """PURE: infer a COMP's duration class from its description marker and/or
    its period span. An OY/BASE-YEAR marked comp is definitionally multi_year
    (the amount is one slice of a longer vehicle) even if its own start/end
    dates only span one year. Otherwise fall back to period span."""
    if _has_option_year_marker(comp.get("description")):
        return "multi_year"
    months = _months(comp.get("period_start"), comp.get("period_end"))
    if months is None:
        return None
    years = months / 12.0
    if years > 1.2:
        return "multi_year"
    return "one_time"


def score_similarity(comp: dict, ctx: dict) -> tuple[float, list[str]]:
    """Score how closely a comp matches the opportunity in triage.

    Deliberately excludes award amount (that's what we're estimating — using it
    would be circular). NAICS and state are already enforced by the fetch, so
    they're a baseline, not a discriminator. Returns (score, reasons)."""
    score, reasons = 0.0, []
    # Scope-term overlap — the parse-driven signal. How many of the SOW's
    # scope keywords show up in this award's description (or PSC text)? This is
    # what makes a same-scope award beat a bigger-but-unrelated one. Weighted
    # heavily: up to +60 (12 per matched term, capped) so scope fit dominates.
    terms = ctx.get("scope_terms") or []
    if terms:
        hay = " ".join(filter(None, [
            (comp.get("description") or ""), (comp.get("recipient") or ""),
        ])).lower()
        hit = [t for t in terms if t and t.lower() in hay]
        if hit:
            score += min(len(hit) * 12, 60)
            reasons.append("scope: " + ", ".join(hit[:4]))
    # PSC = "type of work" — the strongest discriminator beyond NAICS
    if ctx.get("psc") and comp.get("psc"):
        if comp["psc"] == ctx["psc"]:
            score += 50; reasons.append("same PSC")
        elif comp["psc"][:2] == ctx["psc"][:2]:
            score += 20; reasons.append("related PSC")
    # Same buyer
    if _agency_match(comp.get("agency"), ctx.get("agency")):
        score += 25; reasons.append("same agency")
    # Location precision (county/city need the detail pass)
    if ctx.get("county") and comp.get("pop_county") and \
            comp["pop_county"].upper() == ctx["county"].upper():
        score += 15; reasons.append("same county")
    elif ctx.get("city") and comp.get("pop_city") and \
            comp["pop_city"].upper() == ctx["city"].upper():
        score += 12; reasons.append("same city")
    # Set-aside (detail pass) — normalize both sides to a code
    if ctx.get("set_aside") and comp.get("set_aside") and \
            normalize_set_aside(comp["set_aside"]) == normalize_set_aside(ctx["set_aside"]):
        score += 10; reasons.append("same set-aside")
    # Duration fit (B2) — a one-time job comped against multi-year vehicle
    # totals (or vice versa) is a size mismatch even when scope matches well.
    subject_class = ctx.get("duration_class")
    comp_class = comp_duration_class(comp)
    if subject_class and comp_class:
        if subject_class == comp_class:
            score += 12; reasons.append("same duration class")
        else:
            score -= 8; reasons.append("duration mismatch")
    return score, reasons


# ======================================================================
# Parse-driven comps: keyword-matched, fit-ranked (not amount-ranked).
#
# The legacy fetch_usaspending_comps sorts by "Award Amount" desc and takes
# the top-N inside a $5K-$500K band — it is engineered to surface the BIGGEST
# awards in the band regardless of scope. A one-visitor-center janitorial job
# ends up "comped" against half-million-dollar multi-site contracts.
#
# When an AI-parsed SOW exists we instead: (1) derive 3-6 scope keywords from
# the parse, (2) query USAspending with those keywords + PSC + NAICS + place +
# a recent window sorted by DATE (wide sample, limit ~100), (3) score every
# result locally for scope/geography/agency fit, and (4) anchor on the top-fit
# awards. Keywords use USAspending's OR semantics so they broaden recall; the
# local scorer supplies the precision.
# ======================================================================

# Words that carry no scope signal — stripped from keyword extraction.
_TERM_STOP = {
    "the", "and", "for", "all", "with", "plus", "per", "two", "one", "along",
    "across", "near", "provides", "provide", "required", "require", "requires",
    "including", "include", "includes", "sub", "subcontractor", "must", "each",
    "area", "areas", "region", "regional", "site", "sites", "work", "works",
    "service", "services", "federal", "government", "contract", "contractor",
    "year", "years", "annual", "annually", "round", "rounds", "spring", "fall",
    "summer", "winter", "new", "old", "total", "small", "business", "aside",
    "set", "there", "this", "that", "these", "those", "from", "into", "onto",
    "chems", "chem", "equipment", "vehicles", "ppe", "will", "shall", "may",
    "big", "picture", "job", "out", "bid", "put", "eyes", "actual", "scope",
    "right", "over", "email", "send", "sound", "like", "want", "take", "look",
    "lane", "since", "land", "some", "few", "plan", "plans",
    # Administrative / compliance terms — never scope discriminators. Leaving
    # them in produces junk keyword queries (e.g. "davis-bacon", "wage").
    "naics", "psc", "davis", "bacon", "davis-bacon", "wage", "determination",
    "prevailing", "far", "set-aside", "setaside", "solicitation", "award",
    "quote", "pricing", "price", "number", "numbers", "registered",
    "comfortable", "coordinate", "coordinating", "mobilize", "self",
    "drawings", "specs", "specification", "specifications", "heads",
}

# High-value trade nouns/verbs — if present in the scope text they are always
# kept, and ranked ahead of generic tokens. These are the terms that make a
# USAspending keyword query actually discriminate scope.
_TRADE_TERMS = {
    "herbicide", "pesticide", "spraying", "spray", "fire", "ant", "aquatic",
    "vegetation", "mowing", "mow", "tree", "trees", "removal", "felling",
    "fell", "stump", "chipping", "brush", "clearing", "landscaping",
    "grounds", "groundskeeping", "janitorial", "custodial", "cleaning",
    "fence", "fencing", "chain-link", "chainlink", "guardrail", "gate",
    "paving", "asphalt", "concrete", "roofing", "roof", "hvac", "plumbing",
    "electrical", "painting", "paint", "demolition", "excavation", "grading",
    "snow", "plowing", "striping", "sealcoating", "dredging", "riprap",
    "rip-rap", "trail", "boardwalk", "culvert", "erosion", "wetland",
    "riverway", "riparian", "shoreline", "signage", "guard", "security",
    "pest", "termite", "mosquito", "weed", "spillway", "dam", "levee",
}

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z\-]{2,}")


def _parse_scope_text(parse: dict) -> str:
    """Flatten the scope-bearing fields of a parse (either shape) into one
    lowercase blob for keyword mining. Handles the new shape
    (what_it_is/key_numbers) and the older shape
    (scope_summary/size_metrics/key_tasks)."""
    if not parse:
        return ""
    parts: list[str] = []

    def _add(v) -> None:
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, list):
            for item in v:
                _add(item)

    # New shape (contract-style parse)
    _add(parse.get("what_it_is"))
    _add(parse.get("key_numbers"))
    # New shape (sub-outreach-style parse — scope lives in the pitch/questions)
    _add(parse.get("phone_pitch"))
    _add(parse.get("capability_questions"))
    _add(parse.get("sub_requirements"))
    # Older shape
    _add(parse.get("scope_summary"))
    _add(parse.get("size_metrics"))
    _add(parse.get("key_tasks"))
    _add(parse.get("sub_outreach_packet"))
    return " ".join(parts).lower()


def extract_scope_terms(parse: dict, max_terms: int = 6) -> list[str]:
    """PURE: parse dict -> ordered list of 3-6 scope keywords for a USAspending
    `keywords` (OR) query. Prefers known trade nouns/verbs, then distinctive
    remaining tokens; strips filler and generic govt words. Deterministic.

    Handles both parse shapes. Returns [] only when no scope text is present."""
    blob = _parse_scope_text(parse)
    if not blob:
        return []

    seen: set[str] = set()
    trade: list[str] = []
    other: list[str] = []
    for m in _WORD_RE.finditer(blob):
        w = m.group(0).lower().strip("-")
        if not w or w in _TERM_STOP or w in seen:
            continue
        seen.add(w)
        if w in _TRADE_TERMS:
            trade.append(w)
        elif len(w) >= 4:
            other.append(w)

    ordered = trade + other
    return ordered[:max_terms]


def derive_place_from_parse(parse: dict, fallback_state: str | None = None,
                            fallback_city: str | None = None) -> dict:
    """PURE: pull a (state, city) place-of-performance hint out of a parse.

    Reads the new-shape `location` string or the old-shape
    `place_of_performance`, scanning for a 2-letter state code and a leading
    city token. Falls back to the SAM-derived state/city when the parse yields
    nothing. Returns {"state": .., "city": ..} (values may be None)."""
    loc = ""
    if parse:
        loc = parse.get("location") or parse.get("place_of_performance") or ""
    # Normalize punctuation that would otherwise fuse onto a state code
    # (e.g. "North TX:" -> token "TX:" never matches the state-code set).
    loc_norm = re.sub(r"[^A-Za-z0-9,\s\-—\(:]", " ", loc)
    loc_norm = re.sub(r"[:;]", " ", loc_norm)
    state = parse_state_from_pop(loc_norm) or fallback_state
    city = None
    # "St. Croix Falls, WI — ..." / "Bishop, CA (USACE ...)" -> leading token
    if loc:
        head = re.split(r"[—\-\(:]", loc)[0]
        if "," in head:
            cand = head.split(",")[0].strip()
            # keep short place-like phrases, drop long sentences
            if 0 < len(cand) <= 40 and cand.count(" ") <= 4:
                city = cand
    return {"state": state, "city": city or fallback_city}


# USAspending requires the sort field to be present in `fields`, so keep the
# Description + Start Date columns in every parse-driven query.
_PD_FIELDS = [
    "Award ID", "Recipient Name", "Award Amount", "Start Date", "End Date",
    "Awarding Agency", "Awarding Sub Agency", "NAICS", "PSC", "Description",
    "Contract Award Type", "generated_internal_id",
]


def fetch_usaspending_query(naics: str, *, keywords: list[str] | None = None,
                            psc: str | None = None, state: str | None = None,
                            city: str | None = None, limit: int = 100,
                            years: int = 4) -> list[dict]:
    """Execute ONE USAspending spending_by_award query for the parse-driven
    path. Sorted by Start Date desc (recent, NOT amount) so the local scorer —
    not the API — decides fit. No amount band: scope keywords keep the pool
    relevant, and clamping by amount would bias the very number we estimate."""
    now = datetime.now(timezone.utc)
    fy = now.year + (1 if now.month >= 10 else 0)
    time_period = [{"start_date": f"{fy - years}-10-01", "end_date": f"{fy}-09-30"}]
    filters: dict = {
        "naics_codes": [naics],
        "time_period": time_period,
        "award_type_codes": ["A", "B", "C", "D"],
    }
    if keywords:
        filters["keywords"] = keywords
    if psc:
        filters["psc_codes"] = [psc]
    if state or city:
        loc: dict = {"country": "USA"}
        if state:
            loc["state"] = state
        if city:
            loc["city"] = city.upper()
        filters["place_of_performance_locations"] = [loc]

    payload = {
        "filters": filters, "fields": _PD_FIELDS,
        "sort": "Start Date", "order": "desc", "limit": limit, "page": 1,
    }
    resp = requests.post(USASPENDING_URL, json=payload, timeout=30)
    resp.raise_for_status()
    results = resp.json().get("results", [])
    comps = []
    for r in results:
        agency = r.get("Awarding Agency") or ""
        sub = r.get("Awarding Sub Agency") or ""
        gen_id = r.get("generated_internal_id")
        psc_v = r.get("PSC") or {}
        comps.append({
            "naics": naics,
            "psc": (psc_v.get("code") if isinstance(psc_v, dict) else psc_v) or None,
            "agency": f"{agency} / {sub}".strip(" /"),
            "sub_agency": sub or None,
            "award_type": r.get("Contract Award Type"),
            "generated_internal_id": gen_id,
            "place": state,
            "recipient": r.get("Recipient Name"),
            "amount": r.get("Award Amount"),
            "description": r.get("Description"),
            "period_start": r.get("Start Date"),
            "period_end": r.get("End Date"),
            "source": "usaspending",
            "award_id": r.get("Award ID"),
            "url": f"https://www.usaspending.gov/award/{gen_id}" if gen_id else None,
        })
    return comps


def build_relaxation_ladder(naics: str, terms: list[str], *,
                            psc: str | None, state: str | None,
                            city: str | None) -> list[dict]:
    """PURE: build the ordered list of query rungs, most-specific first.

    Each rung is a kwargs dict for fetch_usaspending_query plus a `level`
    label. Rungs are only added when they'd actually differ from the previous
    one, so the ladder never repeats an identical query.

      1. keywords + PSC + city + state   (tightest)
      2. keywords + PSC + state
      3. keywords + state                (drop PSC)
      4. keywords                        (drop geography)
      5. NAICS + state                   (last resort: no keywords)
    """
    ladder: list[dict] = []
    seen: set[tuple] = set()

    def add(level: str, **kw) -> None:
        sig = (tuple(kw.get("keywords") or ()), kw.get("psc"),
               kw.get("state"), kw.get("city"))
        if sig in seen:
            return
        seen.add(sig)
        ladder.append({"level": level, "naics": naics, **kw})

    if terms:
        if city:
            add("keywords+psc+city+state", keywords=terms, psc=psc,
                state=state, city=city)
        add("keywords+psc+state", keywords=terms, psc=psc, state=state)
        add("keywords+state", keywords=terms, state=state)
        add("keywords", keywords=terms)
    add("naics+state", state=state)
    return ladder


# Minimum results a rung must return before we stop relaxing.
MIN_COMPS_FOR_RUNG = 5


def fetch_parse_driven_comps(naics: str, terms: list[str], *,
                             psc: str | None, state: str | None,
                             city: str | None) -> dict:
    """Walk the relaxation ladder, stopping at the first rung that returns
    >= MIN_COMPS_FOR_RUNG results (or the last rung either way). Returns
    {"comps": [...], "level_used": str, "terms": terms, "rungs_tried": [...]}"""
    ladder = build_relaxation_ladder(naics, terms, psc=psc, state=state, city=city)
    rungs_tried: list[str] = []
    last: list[dict] = []
    level_used = None
    for rung in ladder:
        kw = {k: v for k, v in rung.items() if k not in ("level", "naics")}
        rungs_tried.append(rung["level"])
        try:
            comps = fetch_usaspending_query(naics, **kw)
        except Exception:  # noqa: BLE001 — a rung erroring shouldn't abort the ladder
            comps = []
        last = comps
        level_used = rung["level"]
        if len(comps) >= MIN_COMPS_FOR_RUNG:
            break
    return {"comps": last, "level_used": level_used, "terms": terms,
            "rungs_tried": rungs_tried}


def compute_anchor_avg(comps: list[dict], ctx: dict, top_n: int = 5,
                       detail: bool = True) -> dict:
    """Anchor = average award amount of the top-N most-similar awards.

    Two passes: (1) score everything on the cheap list fields (PSC, agency),
    (2) enrich only the strongest candidates with a detail call for
    county/set-aside, then re-score and average the best N. The suggested bid
    undercuts the average by 5%."""
    priced = [c for c in comps if c.get("amount")]
    if not priced:
        return {"anchor": None, "suggested_bid": None, "n": 0,
                "basis": "no priced comps", "contributors": []}

    # Pass 1 — cheap scoring, then enrich top candidates
    for c in priced:
        c["sim_score"], c["sim_reasons"] = score_similarity(c, ctx)
    if detail:
        for c in sorted(priced, key=lambda x: x["sim_score"], reverse=True)[:DETAIL_FETCH_CAP]:
            enrich_comp_detail(c)
            c["sim_score"], c["sim_reasons"] = score_similarity(c, ctx)

    ranked = sorted(priced, key=lambda c: (c["sim_score"], -abs((c.get("amount") or 0))), reverse=True)
    top = ranked[:top_n]
    amounts = [c["amount"] for c in top]
    avg = round(sum(amounts) / len(amounts), 2)
    # confidence reflects how discriminating the matches were
    avg_score = sum(c["sim_score"] for c in top) / len(top)
    confidence = "high" if avg_score >= 60 else "medium" if avg_score >= 30 else "low"

    # B3: trim size outliers out of the anchor math using ANNUALIZED amounts
    # of this same top-fit set (fit ranking above is untouched/non-circular —
    # trimming only decides which of the already-best-fit comps get averaged).
    trim = _trim_anchor_outliers(top)

    return {
        "anchor": avg,
        "suggested_bid": round(0.95 * avg, 2),
        "n": len(top),
        "basis": f"avg of {len(top)} closest-fit awards",
        "confidence": confidence,
        "low": min(amounts),
        "high": max(amounts),
        "contributors": [
            {"award_id": c.get("award_id"), "recipient": c.get("recipient"),
             "amount": c.get("amount"), "score": round(c["sim_score"]),
             "reasons": c.get("sim_reasons", [])}
            for c in top
        ],
        **trim,
    }


def _trim_anchor_outliers(top: list[dict]) -> dict:
    """B3: additive anchor fields computed on ANNUALIZED amounts of the
    top-fit comps (does not touch anchor/suggested_bid/contributors above —
    those stay backward-compatible). Excludes comps whose annualized_amount
    falls outside [median/5, median*5] before reporting the trim; the caller
    keeps the full `top` list either way (this only reports what a size-aware
    anchor would look like). Falls back with `trimmed_fallback: true` when
    fewer than 3 comps survive trimming (too aggressive to trust)."""
    annualized = [annualize_comp(c) for c in top]
    values = [a["annualized_amount"] for a in annualized if a.get("annualized_amount")]
    if not values:
        return {"anchor_basis": "annualized", "trimmed_count": 0,
                "trimmed_examples": [], "kept_count": 0, "trimmed_fallback": True}

    svals = sorted(values)
    mid = len(svals) // 2
    median = svals[mid] if len(svals) % 2 else (svals[mid - 1] + svals[mid]) / 2
    lo, hi = median / 5, median * 5

    kept = [a for a in annualized if a.get("annualized_amount") and lo <= a["annualized_amount"] <= hi]
    trimmed = [a for a in annualized if a.get("annualized_amount") and not (lo <= a["annualized_amount"] <= hi)]

    if len(kept) < 3:
        return {"anchor_basis": "annualized", "trimmed_count": 0,
                "trimmed_examples": [], "kept_count": len(annualized),
                "trimmed_fallback": True}

    return {
        "anchor_basis": "annualized",
        "trimmed_count": len(trimmed),
        "trimmed_examples": [
            f"{a.get('recipient') or 'unknown'}: ${a['annualized_amount']:,.0f}/yr"
            for a in trimmed[:3]
        ],
        "kept_count": len(kept),
    }
