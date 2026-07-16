"""AI subcontractor finder for the Bid Workspace "Find subs" box.

Pipeline:
  1. Derive a trade + location search query from the opportunity.
  2. Google Places Text Search -> local candidate businesses (phone/website).
  3. Claude ranks the 5-10 best fits for THIS contract and writes a one-line
     why_fit. Claude selects by INDEX only — it never supplies or alters contact
     details (phone/website are authoritative from Places). Falls back to Places'
     own order if Claude is unavailable, so the feature still works.
  4. SAM exclusions/registration check on each pick (the "same pull" vet) — never
     used to SOURCE (federal incumbents won't sub for margin), only to flag a
     debarred party and note whether the firm is already federally registered.
"""
from __future__ import annotations

import os

from backend.services import entity_service, places_service

# Inlined (not imported from sow_service) to avoid a hard coupling to a file
# another session edits — an import break there shouldn't take down this feature.
MODEL = "claude-opus-4-8"
CLAUDE_CODE_IDENTITY = "You are Claude Code, Anthropic's official CLI for Claude."


def oauth_token() -> str | None:
    """Claude-subscription OAuth token, if configured (same env as sow_service)."""
    t = (os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
         or os.environ.get("ANTHROPIC_OAUTH_TOKEN") or "").strip()
    return t or None

# NAICS -> a clean trade phrase for the Places query.
NAICS_TRADE = {
    "561720": "commercial janitorial and cleaning company",
    "561730": "landscaping and grounds maintenance company",
    "561740": "carpet and upholstery cleaning company",
    "561790": "building cleaning services company (pressure washing, window cleaning)",
    "238320": "commercial painting contractor",
    "238990": "fencing contractor",
    "561210": "facilities support services company",
    "562910": "environmental remediation company",
    "561612": "security guard services company",
    "488210": "railroad maintenance contractor",
}

# Fallback when NAICS isn't mapped: keyword in the title -> trade phrase.
TITLE_HINTS = [
    (("tree", "stump", "vegetation", "brush", "forestry"), "tree service and removal company"),
    (("fenc",), "fencing contractor"),
    (("janitor", "custodial", "cleaning"), "commercial janitorial company"),
    (("landscap", "grounds", "mowing", "lawn", "turf"), "landscaping company"),
    (("paint",), "commercial painting contractor"),
    (("pressure wash", "power wash"), "pressure washing company"),
    (("hvac", "mechanical"), "HVAC contractor"),
    (("electric",), "electrical contractor"),
    (("plumb",), "plumbing contractor"),
    (("roof",), "roofing contractor"),
    (("pav", "asphalt", "seal coat"), "paving and asphalt contractor"),
    (("snow",), "snow removal company"),
    (("pest",), "pest control company"),
    (("hood", "duct", "exhaust"), "kitchen exhaust cleaning company"),
]


# Values that look like a place but aren't — treat as no-location so we never
# search "near —" (which makes Places fall back to the *caller's* IP location).
_PLACEHOLDER_PLACES = {"", "-", "—", "–", "n/a", "na", "tbd", "none", "null",
                       "unknown", "various", "various locations", "see attachment"}


def clean_place(s: str | None) -> str | None:
    """Normalize a place string; placeholders/dashes -> None. Pure."""
    s = (s or "").strip()
    return None if s.lower() in _PLACEHOLDER_PLACES else (s or None)


def _trade(opp: dict) -> str:
    naics = (opp.get("naics") or "")[:6]
    trade = NAICS_TRADE.get(naics)
    if not trade:
        title = (opp.get("title") or "").lower()
        for keys, phrase in TITLE_HINTS:
            if any(k in title for k in keys):
                trade = phrase
                break
    return trade or "commercial services contractor"


# Trade-word hints mined from a SOW parse's free-text fields (key_numbers,
# phone_pitch, sub_requirements) when NAICS/title don't map to anything useful.
# Same shape as TITLE_HINTS — checked in order, first match wins, so more
# SPECIFIC phrases must come before the generic TITLE_HINTS fallbacks (e.g.
# "chain-link" before the bare "fenc" hint, or it'd never be reached).
PARSE_TRADE_HINTS = [
    (("chain-link", "chain link"), "chain-link fence contractor"),
    (("gate", "automated gate", "keypad"), "gate installation contractor"),
    (("concrete", "bin-block", "bin block"), "concrete contractor"),
    (("grading", "fill", "excavat"), "grading and excavation contractor"),
] + TITLE_HINTS


def _trade_from_parse(parse_ctx: dict) -> str | None:
    """Best-effort trade phrase mined from a SOW parse's free text. Pure.
    Looks at sub_requirements, key_numbers, and phone_pitch (in that order —
    sub_requirements is the most deliberately on-topic field for "what the sub
    needs to be able to do"). Returns None if nothing matches."""
    blobs: list[str] = []
    sr = parse_ctx.get("sub_requirements")
    if sr:
        blobs.append(str(sr))
    kn = parse_ctx.get("key_numbers")
    if isinstance(kn, list):
        blobs.append(" ".join(str(x) for x in kn))
    pitch = parse_ctx.get("phone_pitch") or parse_ctx.get("what_it_is")
    if pitch:
        blobs.append(str(pitch))
    text = " ".join(blobs).lower()
    if not text:
        return None
    for keys, phrase in PARSE_TRADE_HINTS:
        if any(k in text for k in keys):
            return phrase
    return None


def derive_query(opp: dict, location: str | None = None, parse_ctx: dict | None = None) -> str:
    """Build the Places text query: trade phrase + a real place. Pure.
    `location` (an explicit override / resolved location) wins over the opp's
    place_of_performance; placeholders are ignored.

    `parse_ctx` is the optional SOW-parse result dict (new-shape keys like
    what_it_is/location/sub_requirements/key_numbers/phone_pitch). When given:
      - a trade mined from the parse's free text wins over the generic
        NAICS/title-derived trade (e.g. "chain-link fence contractor" instead
        of just "fencing contractor"),
      - the parse's own `location` wins over the opp's place_of_performance
        when it's more specific (i.e. when no location/override was already
        resolved by the caller) — same clean_place() placeholder handling.
    Falls back to plain opp-derived behavior when parse_ctx is None/empty."""
    loc = clean_place(location) or clean_place(opp.get("place_of_performance"))
    if parse_ctx and not clean_place(location):
        parse_loc = clean_place(parse_ctx.get("location"))
        if parse_loc:
            loc = parse_loc
    trade = (parse_ctx and _trade_from_parse(parse_ctx)) or _trade(opp)
    return f"{trade} near {loc}" if loc else trade


RANK_SYSTEM = (
    "You help a federal-contract broker find LOCAL subcontractors to cold-call for a specific job. "
    "From a numbered list of candidate businesses, select the ones genuinely capable of THIS "
    "contract's trade and near the place of performance. Prefer real operating service contractors; "
    "drop irrelevant results (wrong trade, national chains, retailers/suppliers rather than service "
    "providers, permanently-closed). Return 5-10 if that many fit, fewer if not. Give a concrete "
    "one-line why_fit. You select by INDEX only — never invent or alter company details."
)


def _rank_tool() -> dict:
    return {
        "name": "select_subs",
        "description": "Select the best-fit local subcontractors by index.",
        "input_schema": {
            "type": "object",
            "properties": {
                "selections": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "index": {"type": "integer"},
                            "why_fit": {"type": "string"},
                        },
                        "required": ["index", "why_fit"],
                    },
                }
            },
            "required": ["selections"],
        },
    }


def _rank_with_claude(opp: dict, candidates: list[dict]) -> list[dict] | None:
    """Return candidates re-ordered/filtered by Claude with why_fit attached, or
    None if Claude is unavailable/errors (caller then falls back to Places order)."""
    if not candidates:
        return None
    import anthropic  # lazy: the anthropic SDK is slow to import; keep it off startup
    listing = "\n".join(
        f"[{i}] {c.get('name')} — {c.get('city')}, {c.get('state')} — "
        f"rating {c.get('rating')} ({c.get('rating_count')} reviews) — "
        f"{c.get('website') or 'no website'}"
        for i, c in enumerate(candidates)
    )
    ctx = (f"Contract: {opp.get('title')} | agency {opp.get('agency')} | NAICS {opp.get('naics')} | "
           f"place of performance {opp.get('place_of_performance')} | set-aside {opp.get('set_aside')}.")
    user = (f"{ctx}\n\nCandidate businesses:\n{listing}\n\n"
            "Select the 5-10 best-fit local subs by index, each with a one-line why_fit.")
    token = oauth_token()
    try:
        if token:
            client = anthropic.Anthropic(
                api_key=None, auth_token=token,
                base_url="https://api.anthropic.com",
                default_headers={"anthropic-beta": "oauth-2025-04-20"},
            )
            system = [{"type": "text", "text": CLAUDE_CODE_IDENTITY},
                      {"type": "text", "text": RANK_SYSTEM}]
        else:
            client = anthropic.Anthropic()
            system = RANK_SYSTEM
        resp = client.messages.create(
            model=MODEL, max_tokens=2000, system=system,
            tools=[_rank_tool()], tool_choice={"type": "tool", "name": "select_subs"},
            messages=[{"role": "user", "content": user}],
        )
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use" and block.name == "select_subs":
                out: list[dict] = []
                seen: set[int] = set()
                for sel in block.input.get("selections", []):
                    i = sel.get("index")
                    if isinstance(i, int) and 0 <= i < len(candidates) and i not in seen:
                        seen.add(i)
                        c = dict(candidates[i])
                        c["why_fit"] = sel.get("why_fit")
                        out.append(c)
                return out or None
    except Exception:  # noqa: BLE001 — any failure -> fall back to Places order
        return None
    return None


def _vet(candidate: dict, sam_api_key: str | None) -> dict:
    """SAM exclusions + registration check (the 'same pull' vet). Local non-federal
    firms come back not_found = not registered (expected, fine). Never raises."""
    c = dict(candidate)
    c.setdefault("in_sam", None)
    c.setdefault("excluded", None)
    if not sam_api_key or sam_api_key == "your_api_key_here" or not candidate.get("name"):
        return c
    try:
        result, parsed = entity_service.lookup(candidate["name"], None, sam_api_key)
        if result == "found" and parsed:
            c["in_sam"] = True
            c["excluded"] = bool(parsed.get("excluded"))
            c["uei"] = parsed.get("uei")
            c["cage"] = parsed.get("cage")
        elif result == "not_found":
            c["in_sam"] = False
            c["excluded"] = False  # not a registered party -> not registered-excluded
        # 'ambiguous' leaves both None (unknown)
    except Exception:  # noqa: BLE001 — quota/network: leave vet unknown, don't fail the pull
        pass
    return c


def find_subs(opp: dict, places_api_key: str, sam_api_key: str | None,
              location: str | None = None, max_results: int = 10,
              parse_ctx: dict | None = None) -> dict:
    """Full finder pull: Places search -> Claude rank -> SAM vet. Raises
    places_service.PlacesError on a Places failure (the caller maps to HTTP).

    Requires a real location (explicit `location` override or the opp's place of
    performance). If none, returns needs_location instead of searching — without
    a place, Places would fall back to the caller's IP and return junk.

    `parse_ctx` is the optional SOW-parse result dict — when present it enriches
    the Places query with a more specific trade + location (see derive_query)."""
    loc = clean_place(location) or clean_place(opp.get("place_of_performance"))
    if parse_ctx and not clean_place(location):
        loc = clean_place(parse_ctx.get("location")) or loc
    if not loc:
        return {"query": None, "location": None, "needs_location": True,
                "ranked_by_ai": False, "found_total": 0, "candidates": [],
                "message": ("No place of performance on this notice (SAM didn't publish one). "
                            "Enter a location — e.g. 'Roanoke, VA' — and search again.")}
    query = derive_query(opp, loc, parse_ctx=parse_ctx)
    raw = places_service.search_text(query, places_api_key, max_results=20)
    ranked = _rank_with_claude(opp, raw)
    used_claude = ranked is not None
    if not ranked:
        ranked = [dict(c, why_fit=None) for c in raw[:max_results]]
    ranked = ranked[:max_results]
    vetted = [_vet(c, sam_api_key) for c in ranked]
    return {
        "query": query,
        "location": loc,
        "needs_location": False,
        "ranked_by_ai": used_claude,
        "found_total": len(raw),
        "candidates": vetted,
    }


def _dedupe_key(name: str | None) -> str:
    """Case-insensitive, whitespace-normalized company-name key for dedup."""
    return " ".join((name or "").split()).lower()


def find_more_subs(opp: dict, places_api_key: str, sam_api_key: str | None,
                   existing: list[dict], location: str | None = None,
                   want: int = 5, parse_ctx: dict | None = None) -> dict:
    """"Find 5 more" — pull additional candidates BEYOND the existing cached
    list, deduped by company name (case-insensitive). Uses the same query as a
    fresh search but pages past the first result page via Places' pageToken so
    it isn't just re-fetching the same top results; also over-fetches pages if
    a page is mostly duplicates. Does not re-rank the existing list — new
    candidates are appended and ranked by Claude among themselves only, then
    tacked onto the end (so existing ranks never move). Raises
    places_service.PlacesError on a Places failure (the caller maps to HTTP)."""
    loc = clean_place(location) or clean_place(opp.get("place_of_performance"))
    if parse_ctx and not clean_place(location):
        loc = clean_place(parse_ctx.get("location")) or loc
    if not loc:
        return {"query": None, "location": None, "needs_location": True,
                "ranked_by_ai": False, "found_total": 0, "candidates": [],
                "message": ("No place of performance on this notice (SAM didn't publish one). "
                            "Enter a location — e.g. 'Roanoke, VA' — and search again.")}
    query = derive_query(opp, loc, parse_ctx=parse_ctx)
    seen = {_dedupe_key(c.get("name")) for c in existing}
    fresh: list[dict] = []
    page_token: str | None = None
    used_claude = False
    # Up to 3 Places pages (60 results) is plenty of headroom to find 5 new,
    # non-duplicate candidates beyond whatever's already cached.
    for _ in range(3):
        page, page_token = places_service.search_text_page(
            query, places_api_key, max_results=20, page_token=page_token)
        for c in page:
            key = _dedupe_key(c.get("name"))
            if key and key not in seen:
                seen.add(key)
                fresh.append(c)
        if len(fresh) >= want or not page_token:
            break
    if fresh:
        ranked = _rank_with_claude(opp, fresh)
        used_claude = ranked is not None
        if not ranked:
            ranked = [dict(c, why_fit=None) for c in fresh]
    else:
        ranked = []
    ranked = ranked[:want]
    vetted = [_vet(c, sam_api_key) for c in ranked]
    return {
        "query": query,
        "location": loc,
        "needs_location": False,
        "ranked_by_ai": used_claude,
        "found_total": len(fresh),
        "candidates": vetted,
    }
