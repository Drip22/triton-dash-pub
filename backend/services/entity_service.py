"""SAM.gov Entity Management API — sub enrichment.

Looks up a subcontractor's public SAM registration by legal business name
(or UEI when we have one) and returns the fields we track: UEI, CAGE,
location, government-business POC, registered NAICS, registration status,
and the exclusion flag. The exclusion flag doubles as a real exclusions
check (it is SAM's own debarment screen), so a successful enrichment
timestamps `exclusions_checked_date`.

Quota note: the Entity API is metered per key like the rest of SAM's APIs.
Bulk enrichment sleeps between calls and stops cleanly on 429 so a partial
run can be resumed later (already-enriched subs are skipped on resume).
"""
from __future__ import annotations

import re
import time

import requests

ENTITY_API = "https://api.sam.gov/entity-information/v3/entities"
SUFFIX_RE = re.compile(r"\s+(inc|llc|corp|corporation|co|ltd)\.?$", re.IGNORECASE)


class QuotaExhausted(Exception):
    pass


def _get(params: dict, api_key: str) -> dict:
    resp = requests.get(ENTITY_API, params={**params, "api_key": api_key}, timeout=30)
    if resp.status_code == 429:
        raise QuotaExhausted("SAM Entity API rate limit hit")
    resp.raise_for_status()
    return resp.json()


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _name_key(name: str) -> str:
    """Punctuation-proof comparison key: lowercase, strip punctuation,
    then drop a trailing corporate suffix ('VAL-COAST, INC.' == 'Val-Coast Inc'
    == 'valcoast')."""
    n = re.sub(r"[^a-z0-9 ]", "", (name or "").lower()).strip()
    n = re.sub(r"\s+(inc|llc|corp|corporation|co|ltd)$", "", n)
    return n.replace(" ", "")


def _parse_entity(e: dict) -> dict:
    reg = e.get("entityRegistration") or {}
    core = e.get("coreData") or {}
    addr = core.get("physicalAddress") or {}
    pocs = e.get("pointsOfContact") or {}
    gb = pocs.get("governmentBusinessPOC") or {}
    naics = [
        n.get("naicsCode")
        for n in ((e.get("assertions") or {}).get("goodsAndServices") or {}).get("naicsList") or []
        if n.get("naicsCode")
    ]
    poc_name = " ".join(p for p in (gb.get("firstName"), gb.get("lastName")) if p) or None
    city, state = addr.get("city"), addr.get("stateOrProvinceCode")
    return {
        "matched_name": reg.get("legalBusinessName"),
        "uei": reg.get("ueiSAM"),
        "cage": reg.get("cageCode"),
        "location": ", ".join(p for p in (city, state) if p) or None,
        "state": (state or "").upper()[:2] or None,
        "poc_name": poc_name,
        "email": gb.get("email") or None,
        "phone": gb.get("usPhone") or gb.get("phone") or None,
        "registration_status": reg.get("registrationStatus"),
        "registration_expires": reg.get("registrationExpirationDate"),
        "excluded": (reg.get("exclusionStatusFlag") or "").upper() == "Y",
        "registered_naics": naics,
    }


def lookup(company: str, uei: str | None, api_key: str) -> tuple[str, dict | None]:
    """Returns (result, parsed_entity). result is one of:
    found / not_found / ambiguous. Raises QuotaExhausted on 429."""
    if uei:
        data = _get({"ueiSAM": uei}, api_key)
        ents = data.get("entityData") or []
        return ("found", _parse_entity(ents[0])) if ents else ("not_found", None)

    data = _get({"legalBusinessName": company}, api_key)
    ents = data.get("entityData") or []
    if not ents:
        # retry without a trailing Inc/LLC/Corp — SAM names often differ there
        stripped = SUFFIX_RE.sub("", company).strip()
        if stripped and stripped.lower() != company.lower():
            data = _get({"legalBusinessName": stripped}, api_key)
            ents = data.get("entityData") or []
    if not ents:
        return "not_found", None
    if len(ents) == 1:
        return "found", _parse_entity(ents[0])
    # multiple hits: accept only an exact normalized name match
    target = _norm(company)
    exact = [
        e for e in ents
        if _norm((e.get("entityRegistration") or {}).get("legalBusinessName")) == target
    ]
    if len(exact) == 1:
        return "found", _parse_entity(exact[0])
    return "ambiguous", None


USASPENDING_RECIPIENT_API = "https://api.usaspending.gov/api/v2/recipient/"


def prefill_uei(company: str) -> str | None:
    """Look up a company's UEI via USAspending's recipient search — free,
    no API key, no quota.

    USAspending's keyword search is literal: a corporate suffix or apostrophe
    in the query can return zero hits even when the recipient exists, and
    their data styles names differently ('SMOKEYS HELPING HAND, LLC.'). So we
    query progressively looser variants, then compare on a punctuation-proof
    key. If one name maps to several UEIs (re-registrations), take the
    highest-dollar one — the SAM enrichment pass validates it next."""
    stripped = SUFFIX_RE.sub("", company).strip()
    queries = [company, stripped, re.sub(r"[^a-zA-Z0-9 ]", "", stripped)]
    target = _name_key(company)
    seen_queries = set()
    for q in queries:
        q = q.strip()
        if not q or q.lower() in seen_queries:
            continue
        seen_queries.add(q.lower())
        resp = requests.post(
            USASPENDING_RECIPIENT_API,
            json={"keyword": q, "limit": 10, "page": 1,
                  "order": "desc", "sort": "amount", "award_type": "all"},
            timeout=30,
        )
        resp.raise_for_status()
        # results are sorted by amount desc; first key-match wins
        for r in resp.json().get("results", []):
            if r.get("uei") and _name_key(r.get("name")) == target:
                return r["uei"]
    return None


def enrich_many(subs: list[dict], api_key: str, sleep_s: float = 1.0):
    """Generator: yields (sub, result, parsed|None) per sub; stops on quota."""
    for i, sub in enumerate(subs):
        if i:
            time.sleep(sleep_s)
        try:
            result, parsed = lookup(sub["company"], sub.get("uei"), api_key)
        except QuotaExhausted:
            yield sub, "quota", None
            return
        except requests.RequestException as exc:
            yield sub, f"error: {exc}", None
            continue
        yield sub, result, parsed
