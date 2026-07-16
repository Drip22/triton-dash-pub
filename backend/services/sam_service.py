"""SAM.gov opportunity fetch + classification.

Adapted from sam-scanner/sam_scanner.py (fetch logic, FAR 52.219-14 tier
detection, config loading). Adds: flag auto-detection (Davis-Bacon, bonding,
site visit, WD, CMMC) and instrument-type classification (RFQ/RFP/combined).

Quota note: every fetch_page call and every notice-description fetch burns one
API request against the SAM key's daily quota (10/day pre-Active).
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from urllib.parse import unquote_plus
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
import yaml

API_BASE = "https://api.sam.gov/opportunities/v2/search"
NOTICE_DESC_URL = "https://api.sam.gov/prod/opportunities/v1/noticedesc"

PTYPE_NAMES = {"o": "Solicitation", "k": "Combined Synopsis/Solicitation"}

# A multi-year award's published TOTAL can exceed the per-year target band while
# its base year is in-band. Give the scan-time max filter this much headroom so
# recurring opps aren't false-excluded; the grade applies a recurring penalty.
MAX_CONTRACT_YEARS = 5


# ---------- Config ----------

@dataclass
class ScanConfig:
    naics_codes: list[str]
    set_aside: str | None
    states: list[str]
    posted_days_back: int
    notice_types: list[str]
    min_response_days: int
    min_award: float | None
    max_award: float | None
    # Post-fetch filters (free — applied client-side, no extra API calls)
    include_keywords: list[str] = None
    exclude_keywords: list[str] = None
    agency_contains: str | None = None

    def __post_init__(self):
        self.include_keywords = self.include_keywords or []
        self.exclude_keywords = self.exclude_keywords or []

    @classmethod
    def from_dict(cls, data: dict) -> "ScanConfig":
        return cls(
            naics_codes=[str(n) for n in data.get("naics_codes", [])],
            set_aside=(data.get("set_aside") or None),
            states=[s.upper() for s in (data.get("states") or [])],
            posted_days_back=int(data.get("posted_days_back", 14)),
            notice_types=[t.lower() for t in (data.get("notice_types") or ["o", "k"])],
            min_response_days=int(data.get("min_response_days", 7)),
            min_award=(float(data["min_award"]) if data.get("min_award") else None),
            max_award=(float(data["max_award"]) if data.get("max_award") else None),
            include_keywords=[k.strip() for k in (data.get("include_keywords") or []) if k.strip()],
            exclude_keywords=[k.strip() for k in (data.get("exclude_keywords") or []) if k.strip()],
            agency_contains=(data.get("agency_contains") or "").strip() or None,
        )

    @classmethod
    def load(cls, path: Path) -> "ScanConfig":
        return cls.from_dict(yaml.safe_load(path.read_text()))

    def to_dict(self) -> dict:
        return {
            "naics_codes": self.naics_codes,
            "set_aside": self.set_aside or "",
            "states": self.states,
            "posted_days_back": self.posted_days_back,
            "notice_types": self.notice_types,
            "min_response_days": self.min_response_days,
            "min_award": self.min_award,
            "max_award": self.max_award,
            "include_keywords": self.include_keywords,
            "exclude_keywords": self.exclude_keywords,
            "agency_contains": self.agency_contains or "",
        }

    def estimated_calls(self) -> int:
        """Base API calls for one scan pass (excl. pagination + per-survivor
        description fetches): NAICS x notice types x states."""
        return len(self.naics_codes) * len(self.notice_types) * max(len(self.states), 1)


# ---------- API errors ----------

class SamApiError(Exception):
    pass


class RateLimitExceeded(SamApiError):
    pass


# ---------- Classification: tier ----------

# FAR 52.219-14 detection patterns: clause number or its title.
FAR_219_14_PATTERNS = [
    r"52\.219[-–—\s]*14",  # 52.219-14, 52.219–14, 52.219 14
    r"Limitations?\s+on\s+Subcontracting",
]


def detect_subcontracting_limit_tier(description: str) -> str:
    """tier1 = clause NOT detected; tier2 = detected; unknown = no usable text."""
    if not description or len(description) < 50:
        return "unknown"
    for pattern in FAR_219_14_PATTERNS:
        if re.search(pattern, description, re.IGNORECASE):
            return "tier2"
    return "tier1"


# ---------- Classification: flags ----------

FLAG_PATTERNS: dict[str, list[str]] = {
    "bonding_required": [
        r"\bbid\s+bond\b",
        r"\bperformance\s+bond\b",
        r"\bpayment\s+bond\b",
        r"\bbonding\s+(requirement|required|capacity)\b",
        r"52\.228[-–—\s]*1\b",   # Bid Guarantees
    ],
    "davis_bacon_suspect": [
        r"davis[-–—\s]*bacon",
        r"52\.222[-–—\s]*6\b",   # Construction Wage Rate Requirements
        r"construction\s+wage\s+rate",
        r"\bprevailing\s+wage\b",
    ],
    "site_visit": [
        r"site\s+visit",
        r"site[-–—]visit",
        r"\bwalk[-\s]?through\b",
        r"pre[-\s]?(bid|proposal|quote)\s+(conference|meeting|site)",
    ],
    "wd_present": [
        r"wage\s+determination",
        r"\bWD\s?\d{4}[-–—]\d+",
        r"service\s+contract\s+labor\s+standards",
        r"52\.222[-–—\s]*41\b",
    ],
    "cmmc": [
        r"\bCMMC\b",
        r"cybersecurity\s+maturity\s+model",
        r"facility\s+clearance",
        r"security\s+clearance",
        r"\bNIST\s+(SP\s+)?800[-–—]171\b",
    ],
    # Recurring / multi-year. High-precision: "option year/period", "base
    # year", IDIQ/BPA, "multi-year", explicit option-to-extend clauses — NOT a
    # bare "option" (which collides with "optional site visit").
    "recurring": [
        r"\boption\s+(year|period)s?\b",
        r"\bbase\s+(year|period)\b",
        r"\boption\s+to\s+extend\b",
        r"52\.217[-–—\s]*(8|9)\b",   # Option to Extend Services / the Term
        r"\bIDIQ\b",
        r"indefinite[-\s]delivery",
        r"\bBPA\b",
        r"blanket\s+purchase\s+agreement",
        r"\bmulti[-\s]?year\b",
    ],
}

# Mandatory-site-visit detection needs negation handling: a solicitation that
# says the visit is optional / not required / failure-to-inspect-isn't-grounds
# must NOT flag mandatory. So it's a dedicated detector, not a flat any-match.
_SITE_VISIT_MANDATORY_POS = [
    r"mandatory\s+(pre[-\s]?(bid|proposal|quote|award)\s+)?(site\s+visit|conference|meeting|walk)",
    r"site\s+visit\s+is\s+(mandatory|required)",
    r"attendance\s+(at\s+the\s+(site\s+visit|conference|meeting)\s+)?is\s+(mandatory|required)",
    r"(offerors?|contractors?|vendors?)\s+(are|is|shall\s+be)\s+required\s+to\s+attend",
    r"required\s+to\s+attend\s+(the\s+)?(site\s+visit|pre[-\s]?(bid|proposal))",
]
_SITE_VISIT_OPTIONAL = [
    r"site\s+visit\s+is\s+(not\s+mandatory|optional|voluntary|not\s+required)",
    r"\boptional\s+site\s+visit\b",
    r"site\s+visit.{0,40}\bnot\s+(mandatory|required)\b",
    r"failure\s+to\s+(attend|inspect|visit).{0,80}(not|shall\s+not).{0,20}(constitute|grounds)",
    r"\b(no|not)\s+mandatory\b.{0,30}site\s+visit",
]


def detect_site_visit_mandatory(text: str) -> bool:
    """True only when a site visit is explicitly mandatory AND no optional /
    negation language is present. Favors false-negatives — an undetected
    mandatory visit is caught at PWS review, whereas a false 'mandatory' would
    wrongly down-rank a clean opp."""
    if not text:
        return False
    if any(re.search(p, text, re.IGNORECASE) for p in _SITE_VISIT_OPTIONAL):
        return False
    return any(re.search(p, text, re.IGNORECASE) for p in _SITE_VISIT_MANDATORY_POS)


# Site-visit detail extraction (deterministic, no API). Notice bodies state the
# visit date + the RSVP/notify-by deadline in free text; we pull both plus the
# verbatim snippet so the pipeline card + Send-after line can show real info.
_SV_MONTHS = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
              r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
# "30 June 2026" | "June 30, 2026" | "6/30/2026", optional trailing " at 9:00 am".
_SV_DATE = (rf"(?:\d{{1,2}}\s+{_SV_MONTHS}\s+\d{{4}}|{_SV_MONTHS}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"
            rf"|\d{{1,2}}/\d{{1,2}}/\d{{2,4}})(?:\s*(?:at|@)?\s*\d{{1,2}}:\d{{2}}\s*(?:[ap]\.?m\.?)?)?")
_SV_DATE_RE = re.compile(_SV_DATE, re.IGNORECASE)
# A date sitting after an RSVP/notify verb — the deadline to register (what bit us).
_SV_RSVP_RE = re.compile(
    rf"(?:rsvp|no\s+later\s+than|\bnlt\b|register|respond|confirm|contact|notif\w*|sign[\s-]*up"
    rf"|provide[^.]{{0,40}}name|must[^.]{{0,25}}(?:contact|notify|attend|register))"
    rf".{{0,160}}?({_SV_DATE})", re.IGNORECASE)
_SV_VISIT_RE = re.compile(rf"(?:conduct\w*|held|scheduled|take[\s-]*place|will\s+be)"
                          rf".{{0,60}}?({_SV_DATE})", re.IGNORECASE)


def _strip_html(t: str) -> str:
    t = re.sub(r"<[^>]+>", " ", t or "")
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&#39;", "'"), ("&quot;", '"'), ("&rsquo;", "'")):
        t = t.replace(a, b)
    return re.sub(r"\s+", " ", t).strip()


def extract_site_visit(text: str) -> dict:
    """Structured site-visit record from a notice body (or any text). Deterministic,
    no API. Returns {status, source, date, rsvp_by, mandatory, text}. status is
    'found' when a visit is mentioned, else 'none'. source is 'notice' for a hit."""
    empty = {"status": "none", "source": None, "date": None,
             "rsvp_by": None, "mandatory": None, "text": None}
    clean = _strip_html(text)
    m0 = re.search(r"site[\s-]*visit|pre[\s-]?(?:bid|proposal|quote)\s+(?:conference|meeting|site)"
                   r"|walk[\s-]?through", clean, re.IGNORECASE)
    if not m0:
        return empty
    start = m0.start()
    # ctx (may reach back to a preceding "mandatory") drives detection; disp starts
    # at the mention so the shown snippet doesn't begin mid-word.
    ctx = clean[max(0, start - 60): start + 400]
    disp = clean[start: start + 380].strip()
    vm = _SV_VISIT_RE.search(ctx) or _SV_DATE_RE.search(ctx)
    date = (vm.group(1) if vm and vm.re is _SV_VISIT_RE else vm.group(0)).strip(" .,;") if vm else None
    rsvp = None
    rm = _SV_RSVP_RE.search(ctx)
    if rm and rm.group(1).strip(" .,;") != date:
        rsvp = rm.group(1).strip(" .,;")
    return {"status": "found", "source": "notice", "date": date, "rsvp_by": rsvp,
            "mandatory": detect_site_visit_mandatory(ctx), "text": disp[:600]}


def detect_flags(text: str) -> dict[str, bool]:
    """Run flag regexes over combined title + description text."""
    flags = {}
    text = text or ""
    for flag, patterns in FLAG_PATTERNS.items():
        flags[flag] = any(re.search(p, text, re.IGNORECASE) for p in patterns)
    # Mandatory site visit needs negation logic; only meaningful if a visit exists.
    flags["site_visit_mandatory"] = (
        flags.get("site_visit", False) and detect_site_visit_mandatory(text)
    )
    return flags


# ---------- Classification: instrument type ----------

def detect_instrument_type(notice_type: str | None, title: str | None, description: str = "") -> str:
    """rfq / rfp / combined / unknown from notice type + title/desc keywords."""
    text = f"{title or ''} {description or ''}"
    if re.search(r"\bRFQ\b|request\s+for\s+quot", text, re.IGNORECASE):
        return "rfq"
    if re.search(r"\bRFP\b|request\s+for\s+proposal", text, re.IGNORECASE):
        return "rfp"
    nt = (notice_type or "").lower()
    if "combined" in nt or nt == "k":
        return "combined"
    return "unknown"


# ---------- Parsing helpers ----------

def parse_pop(opp: dict) -> str:
    pop = opp.get("placeOfPerformance") or {}
    city = pop.get("city")
    state = pop.get("state")
    city_name = city.get("name") if isinstance(city, dict) else city
    state_code = state.get("code") if isinstance(state, dict) else state
    return ", ".join(v for v in (city_name, state_code) if v)


def parse_deadline(opp: dict) -> datetime | None:
    raw = opp.get("responseDeadLine")
    if not raw:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    return None


def parse_award_amount(opp: dict) -> float | None:
    award = opp.get("award") or {}
    amount = award.get("amount")
    if amount is None:
        return None
    try:
        return float(str(amount).replace(",", "").replace("$", ""))
    except (TypeError, ValueError):
        return None


def opp_to_row(opp: dict) -> dict:
    """Map a raw SAM API opportunity dict to our opportunities-table columns."""
    nid = opp.get("noticeId", "")
    return {
        "notice_id": nid,
        "title": opp.get("title"),
        "agency": opp.get("fullParentPathName"),
        "naics": opp.get("naicsCode"),
        "psc": opp.get("classificationCode"),
        "set_aside": opp.get("typeOfSetAside") or opp.get("setAside"),
        "notice_type": opp.get("type"),
        "posted_date": opp.get("postedDate"),
        "response_deadline": opp.get("responseDeadLine"),
        "place_of_performance": parse_pop(opp),
        "sam_url": opp.get("uiLink") or f"https://sam.gov/opp/{nid}/view",
        # Captured for Award Watch — SAM search returns this on the summary record.
        "solicitation_number": opp.get("solicitationNumber") or opp.get("solnum"),
        "raw_json": json.dumps(opp),
    }


def passes_filters(opp: dict, cfg: ScanConfig) -> bool:
    deadline = parse_deadline(opp)
    if deadline:
        days_left = (deadline - datetime.now(timezone.utc)).days
        if days_left < cfg.min_response_days:
            return False
    amount = parse_award_amount(opp)
    if amount is not None:
        if cfg.min_award is not None and amount < cfg.min_award:
            return False
        # Base-year band: give multi-year totals headroom so a recurring opp
        # whose base year is in-band isn't excluded on its multi-year total.
        if cfg.max_award is not None and amount > cfg.max_award * MAX_CONTRACT_YEARS:
            return False
    title = (opp.get("title") or "").lower()
    if cfg.include_keywords and not any(k.lower() in title for k in cfg.include_keywords):
        return False
    if any(k.lower() in title for k in cfg.exclude_keywords):
        return False
    if cfg.agency_contains:
        agency = (opp.get("fullParentPathName") or "").lower()
        if cfg.agency_contains.lower() not in agency:
            return False
    return True


# ---------- Fetch ----------

def fetch_notice_description(api_key: str, notice_id: str, timeout: int = 30) -> str:
    """Fetch full description text for a notice (burns 1 API call).
    A transient network error returns "" rather than raising, so a single blip
    can't crash a 200-notice backfill loop — only a real 429 stops the batch."""
    try:
        resp = requests.get(
            NOTICE_DESC_URL,
            params={"noticeid": notice_id, "api_key": api_key},
            timeout=timeout,
        )
    except requests.exceptions.RequestException:
        return ""
    if resp.status_code == 429:
        raise RateLimitExceeded("Daily quota exhausted (noticedesc).")
    if resp.status_code != 200:
        return ""
    try:
        desc = resp.json().get("description", "") or ""
    except ValueError:
        return ""
    clean = re.sub(r"<[^>]+>", " ", desc)
    return re.sub(r"\s+", " ", clean).strip()


def fetch_page(
    api_key: str,
    naics: str,
    posted_from: str,
    posted_to: str,
    ptype: str,
    state: str | None,
    set_aside: str | None,
    offset: int = 0,
    limit: int = 1000,
    timeout: int = 30,
) -> dict:
    params: dict[str, Any] = {
        "api_key": api_key,
        "postedFrom": posted_from,
        "postedTo": posted_to,
        "ncode": naics,
        "ptype": ptype,
        "limit": limit,
        "offset": offset,
    }
    if state:
        params["state"] = state
    if set_aside:
        params["typeOfSetAside"] = set_aside

    try:
        resp = requests.get(API_BASE, params=params, timeout=timeout)
    except requests.exceptions.RequestException as e:
        raise SamApiError(f"network error for NAICS={naics} ptype={ptype}: {e}") from e
    if resp.status_code == 429:
        raise RateLimitExceeded(
            f"Daily quota exhausted. Retry-After: {resp.headers.get('Retry-After')}"
        )
    if resp.status_code == 404:
        # SAM returns 404 when no records match — treat as empty
        return {"totalRecords": 0, "opportunitiesData": []}
    if resp.status_code != 200:
        raise SamApiError(
            f"HTTP {resp.status_code} for NAICS={naics} state={state} ptype={ptype}: "
            f"{resp.text[:300]}"
        )
    return resp.json()


# ---------- Resource files (SOW + attachments) ----------

def extract_resource_links(opp_raw: dict) -> list[str]:
    """Pull the de-duplicated attachment download URLs out of a stored raw_json
    opportunity. SAM puts these in `resourceLinks` (a list of download URLs).
    Pure — no API call. Each URL needs `?api_key=` appended to actually fetch."""
    links = opp_raw.get("resourceLinks") or []
    out: list[str] = []
    seen: set[str] = set()
    for url in links:
        if isinstance(url, str) and url.startswith("http") and url not in seen:
            seen.add(url)
            out.append(url)
    return out


_CD_FILENAME = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', re.IGNORECASE)


def filename_from_response(resp, url: str) -> str:
    """Derive a filename for a downloaded resource: prefer Content-Disposition,
    fall back to the file id in the URL. Pure given (headers, url)."""
    cd = resp.headers.get("Content-Disposition", "") if hasattr(resp, "headers") else ""
    m = _CD_FILENAME.search(cd or "")
    if m:
        # SAM URL-encodes the filename (+ for space, %28 for "(", etc.) — decode it.
        name = unquote_plus(m.group(1).strip()).split("/")[-1]
        if name:
            return name
    # URL shape: .../resources/files/<id>/download -> use the id
    parts = [p for p in url.split("/") if p]
    fid = parts[-2] if len(parts) >= 2 and parts[-1] == "download" else (parts[-1] or "attachment")
    return f"sam-{fid[:12]}"


def download_resource(api_key: str, url: str, dest_dir: Path, timeout: int = 60) -> tuple[Path, int]:
    """Download one SAM resource file into dest_dir. Burns 1 API call.
    Returns (path_written, size_bytes). Raises RateLimitExceeded on 429,
    SamApiError on network error or non-200 (caller skips that link)."""
    try:
        resp = requests.get(url, params={"api_key": api_key}, timeout=timeout, allow_redirects=True)
    except requests.exceptions.RequestException as e:
        raise SamApiError(f"network error downloading {url}: {e}") from e
    if resp.status_code == 429:
        raise RateLimitExceeded("Daily quota exhausted (resource download).")
    if resp.status_code != 200:
        raise SamApiError(f"HTTP {resp.status_code} downloading {url}: {resp.text[:200]}")
    name = filename_from_response(resp, url)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name
    i = 1
    stem, suffix = Path(name).stem, Path(name).suffix
    while dest.exists():
        dest = dest_dir / f"{stem}-{i}{suffix}"
        i += 1
    dest.write_bytes(resp.content)
    return dest, len(resp.content)


def fetch_by_solnum(api_key: str, solnum: str, days_back: int = 120, timeout: int = 30) -> list[dict]:
    """Re-fetch all notices sharing a solicitation number (base + any amendments).
    Burns 1 API call. Used by the amendment (SF30) watcher. Returns the raw
    opportunity dicts (possibly several: the base plus amendment records)."""
    today = datetime.now(timezone.utc)
    params: dict[str, Any] = {
        "api_key": api_key,
        "postedFrom": (today - timedelta(days=days_back)).strftime("%m/%d/%Y"),
        "postedTo": today.strftime("%m/%d/%Y"),
        "solnum": solnum,
        "limit": 100,
        "offset": 0,
    }
    try:
        resp = requests.get(API_BASE, params=params, timeout=timeout)
    except requests.exceptions.RequestException as e:
        raise SamApiError(f"network error for solnum={solnum}: {e}") from e
    if resp.status_code == 429:
        raise RateLimitExceeded("Daily quota exhausted (amendment poll).")
    if resp.status_code == 404:
        return []
    if resp.status_code != 200:
        raise SamApiError(f"HTTP {resp.status_code} for solnum={solnum}: {resp.text[:200]}")
    return resp.json().get("opportunitiesData") or []


def fetch_by_notice_id(api_key: str, notice_id: str, posted_date: str | None = None,
                       timeout: int = 30) -> dict | None:
    """Re-fetch the full SAM record for a single notice by its noticeId. Recovers
    resourceLinks + solicitationNumber when the stored raw_json was stripped to a
    stub. Burns 1 API call. Returns the record dict, or None if not found.

    The v2 search needs a postedFrom/postedTo window; the `noticeid` filter pins
    the single record, so the window just has to contain the posted date."""
    today = datetime.now(timezone.utc)
    base = None
    if posted_date:
        try:
            base = datetime.strptime(posted_date[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            base = None
    if base:
        posted_from = (base - timedelta(days=15)).strftime("%m/%d/%Y")
        posted_to = (base + timedelta(days=15)).strftime("%m/%d/%Y")
    else:  # unknown posted date: widest window under SAM's ~350-day cap
        posted_from = (today - timedelta(days=340)).strftime("%m/%d/%Y")
        posted_to = today.strftime("%m/%d/%Y")
    params: dict[str, Any] = {
        "api_key": api_key, "noticeid": notice_id,
        "postedFrom": posted_from, "postedTo": posted_to, "limit": 10,
    }
    try:
        resp = requests.get(API_BASE, params=params, timeout=timeout)
    except requests.exceptions.RequestException as e:
        raise SamApiError(f"network error for noticeid={notice_id}: {e}") from e
    if resp.status_code == 429:
        raise RateLimitExceeded("Daily quota exhausted (notice fetch).")
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise SamApiError(f"HTTP {resp.status_code} for noticeid={notice_id}: {resp.text[:200]}")
    records = resp.json().get("opportunitiesData") or []
    for x in records:  # prefer the exact-id match
        if x.get("noticeId") == notice_id:
            return x
    return records[0] if records else None


def fetch_awards_by_solnum(api_key: str, solnum: str, days_back: int = 350,
                           timeout: int = 30) -> list[dict]:
    """Re-fetch notices for a solicitation number filtered to Award Notices
    (ptype='a'). Burns 1 API call. Used by the daily Award Watch poll.

    Returns the raw opportunity dicts SAM classes as award notices. SAM returns
    404 (mapped to []) when nothing matches — i.e. not awarded yet, the common
    case the poll must handle cleanly.

    days_back must keep postedFrom..postedTo under SAM's 1-year max (365 trips a
    400 "Date range must be ... year(s) apart"). Awards post after submission, so
    a sub-year lookback comfortably covers any open bid.
    """
    today = datetime.now(timezone.utc)
    params: dict[str, Any] = {
        "api_key": api_key,
        "postedFrom": (today - timedelta(days=days_back)).strftime("%m/%d/%Y"),
        "postedTo": today.strftime("%m/%d/%Y"),
        "solnum": solnum,
        "ptype": "a",          # Award Notice
        "limit": 100,
        "offset": 0,
    }
    try:
        resp = requests.get(API_BASE, params=params, timeout=timeout)
    except requests.exceptions.RequestException as e:
        raise SamApiError(f"network error for award solnum={solnum}: {e}") from e
    if resp.status_code == 429:
        raise RateLimitExceeded("Daily quota exhausted (award poll).")
    if resp.status_code == 404:
        return []
    if resp.status_code != 200:
        raise SamApiError(f"HTTP {resp.status_code} for award solnum={solnum}: {resp.text[:200]}")
    return resp.json().get("opportunitiesData") or []


def fetch_all(api_key: str, cfg: ScanConfig) -> tuple[list[dict], int, list[str]]:
    """CONUS pass: NAICS x notice type x state, with pagination + dedupe.

    Returns (opportunities, api_calls_used, warnings). Stops gracefully on 429
    and returns whatever was collected so far.
    """
    today = datetime.now(timezone.utc)
    posted_from = (today - timedelta(days=cfg.posted_days_back)).strftime("%m/%d/%Y")
    posted_to = today.strftime("%m/%d/%Y")

    states: list[str | None] = list(cfg.states) if cfg.states else [None]
    seen: set[str] = set()
    all_opps: list[dict] = []
    api_calls = 0
    warnings: list[str] = []

    for naics in cfg.naics_codes:
        for ptype in cfg.notice_types:
            for state in states:
                offset = 0
                while True:
                    try:
                        page = fetch_page(
                            api_key=api_key,
                            naics=naics,
                            posted_from=posted_from,
                            posted_to=posted_to,
                            ptype=ptype,
                            state=state,
                            set_aside=cfg.set_aside,
                            offset=offset,
                        )
                    except RateLimitExceeded as e:
                        warnings.append(f"Rate limited mid-scan: {e}")
                        return all_opps, api_calls, warnings
                    api_calls += 1
                    records = page.get("opportunitiesData") or []
                    for opp in records:
                        nid = opp.get("noticeId")
                        if nid and nid not in seen:
                            seen.add(nid)
                            all_opps.append(opp)
                    total = int(page.get("totalRecords", 0))
                    if not records or offset + len(records) >= total:
                        break
                    offset += 1000
                    time.sleep(0.5)

    return all_opps, api_calls, warnings


def classify_opportunity(opp: dict, description: str = "") -> dict:
    """Full classification bundle for a raw SAM opportunity dict.

    Returns {tier, instrument_type, flags} — pure function, no API calls,
    so it's unit-testable offline against cached raw_json.
    """
    title = opp.get("title") or ""
    text = f"{title} {description or ''}"
    return {
        "tier": detect_subcontracting_limit_tier(description),
        "instrument_type": detect_instrument_type(opp.get("type"), title, description),
        "flags": detect_flags(text),
    }
