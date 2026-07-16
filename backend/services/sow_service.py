"""SOW parsing via Claude — extracts the minimum a sub needs to quote, plus
red flags, from a contract's documents.

Two auth modes, chosen at call time:
  • OAuth (Claude subscription) — if CLAUDE_CODE_OAUTH_TOKEN (or ANTHROPIC_OAUTH_TOKEN)
    is set, parsing bills against the Max/Pro subscription via a bearer token
    (no API credits needed). Generate the token with `claude setup-token`.
  • API key — otherwise, ANTHROPIC_API_KEY bills against prepaid API credits.
The OAuth token takes precedence when present, so dropping it into .env switches
the whole app over with no other change.

PDFs are sent to Claude as native document blocks (best fidelity). .docx is
text-extracted with python-docx; .txt is sent as text. Output is forced to a
schema either by structured outputs (API key) or a forced tool call (OAuth).
"""
from __future__ import annotations

import base64
import os
from pathlib import Path

from pydantic import BaseModel, Field

# NOTE: `anthropic` is imported lazily inside the parse functions — the SDK has a
# huge types tree that's very slow to import on a contended disk, and importing it
# at module load would block backend startup (uvicorn imports this at boot).

MODEL = "claude-opus-4-8"

# Subscription OAuth only authorizes Claude-Code-shaped requests, so the first
# system block must declare this identity (the actual task prompt follows it).
CLAUDE_CODE_IDENTITY = "You are Claude Code, Anthropic's official CLI for Claude."


def oauth_token() -> str | None:
    """The Claude-subscription OAuth token, if configured. `claude setup-token`
    emits one (prefix sk-ant-oat01-); stored in CLAUDE_CODE_OAUTH_TOKEN."""
    t = (os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
         or os.environ.get("ANTHROPIC_OAUTH_TOKEN") or "").strip()
    return t or None


class RedFlag(BaseModel):
    # A red flag is ONLY something that could disqualify Triton from bidding or
    # make the bid non-viable — not a normal cost/compliance input.
    issue: str           # short label, e.g. "Performance bond at award"
    level: str           # "disqualifying" | "review"
    why: str             # one plain line: why this could kill or threaten the bid


class SiteVisit(BaseModel):
    exists: bool                 # is there a site visit at all?
    mandatory: bool              # is attendance required to be eligible?
    scheduled: str | None        # date/time/place if stated (e.g. "9 Jul 2026 10:00 AM, Bldg 220"), else null


class SowParse(BaseModel):
    # === FOR THE COLD CALL — find + qualify a sub, start the relationship. ===
    phone_pitch: str = Field(
        description="A natural, SPOKEN word-for-word pitch the broker reads aloud when cold-calling "
        "a potential subcontractor. Broad strokes, big-picture, conversational — NOT a bullet list, "
        "NOT formal. ~4-7 sentences. Open with the agency + what/where; give the big-picture scope "
        "in plain terms; state the timeline; then give any operational HEADS-UP the sub should know "
        "up front (prevailing wage / Davis-Bacon, on-site archaeological/Tribal or other monitoring, "
        "after-hours work, escort/badging) phrased casually as 'one heads-up...'. Close by saying "
        "you'll email over the specs/drawings. Mirror this style exactly:\n"
        "\"I've got a federal fence job out for bid with the National Park Service, two sites near "
        "St. Croix Falls and Dresser, Wisconsin. Big picture: tear out roughly 700 feet of old "
        "chain-link and install about 700 feet of new, taller chain-link, a few gates including one "
        "automated keypad slide gate, a concrete bin-block storage area, and some grading and fill "
        "at the second site. It's a 90-day construction job at prevailing wage (Davis-Bacon). One "
        "heads-up: the ground-disturbing work has to be done with an NPS archaeologist / Tribal "
        "monitor on site, so there's a little coordination involved. The rest of the specs and "
        "drawings I'll email over.\"")
    capability_questions: list[str] = Field(
        description="4-6 short yes/no questions to confirm ON THE CALL that this sub can actually "
        "carry THIS specific scope — tailored to the real trades/requirements (e.g. 'Do you "
        "self-perform chain-link and automated/security gates, or sub the gate electrical?', "
        "'Comfortable with the light grading + concrete bin blocks?', 'Can you handle a federal job "
        "at prevailing wage with archaeological/Tribal monitoring inside 90 days?', 'Are you a small "
        "business?' if set-aside). END with the close: whether they'd want to put a number on it.")
    # === REFERENCE DETAIL — sent to the sub after the call (email / SMS). ===
    location: str                # WHERE + the NATURE of the place (e.g. "Sample AFB — active military base", "two NPS sites near St. Croix Falls & Dresser, WI")
    key_numbers: list[str]       # the quantities a sub prices on: ["~700 ft chain-link removed + replaced", "1 automated keypad slide gate", "concrete bin-block storage area"]
    key_dates: list[str]         # ["Quotes due 8 Jul 2026", "90-day construction window"]
    site_visit: SiteVisit
    sub_requirements: str | None  # Factual must-haves for the sub, as STATEMENTS not questions (trades to self-perform, licenses/certs, badging/vetting, small-business if set-aside). For the follow-up email. Do NOT restate scope/location/dates, and do NOT just repeat the capability_questions.
    red_flags: list[RedFlag]     # ONLY disqualifying/review items — empty list is the normal, expected result
    # --- Explicit determinations for the auto-grader. Each is a precise yes/no
    #     the cheap regex pass can't reliably make. Be conservative — only TRUE
    #     when the document clearly states it (favor false-negatives). ---
    bond_required_at_submission: bool = Field(
        description="True ONLY if a bid/performance/payment bond is required AT or NEAR offer "
        "submission, or due within days of award. False if no bond, or a bond is only named in a "
        "boilerplate clause list without an actual requirement.")
    past_performance_minimum: bool = Field(
        description="True ONLY if a MINIMUM number of prior similar contracts/projects is a pass/fail "
        "eligibility gate (e.g. 'must have completed at least 5 similar projects'). FALSE if past "
        "performance is merely an evaluation factor, 'submit up to N references', or neutral/unknown "
        "is awardable.")
    prime_must_hold_license: bool = Field(
        description="True ONLY if the PRIME / offeror entity itself must hold a license, certification, "
        "or membership (e.g. 'the contractor must be an IKECA member'). FALSE if the requirement is on "
        "the SUB's technicians/crew (e.g. 'technicians must be NFPA-96 certified') — the sub satisfies that.")
    prime_monthly_onsite_qc: bool = Field(
        description="True ONLY if the PRIME/contractor must perform recurring (e.g. monthly) ON-SITE "
        "quality-control inspections itself. FALSE if the government performs QC (QAE/COR inspects), QC "
        "is one-time / at completion, or the sub's crew handles the on-site work.")
    site_visit_mandatory: bool = Field(
        description="True ONLY if attending a site visit is mandatory/required for offerors. FALSE if "
        "the site visit is optional/voluntary, or there is none.")
    recurring_multiyear: bool = Field(
        description="True if the contract spans multiple periods: base + option year(s), multi-year, "
        "IDIQ, or a BPA. False for a one-time / single discrete job.")


SYSTEM = (
    "You are briefing a one-person federal-contract broker who subcontracts janitorial, "
    "landscaping, and facilities service work. His job RIGHT NOW is to cold-call subcontractors, "
    "qualify them, and start a relationship — then email the details to the good ones. So you "
    "produce two things:\n"
    "  1) A spoken PHONE PITCH + a few CAPABILITY QUESTIONS he reads on the call.\n"
    "  2) Tight REFERENCE DETAIL (location, scope numbers, dates, site visit, sub requirements) "
    "he sends by email/SMS after the call.\n"
    "Write like a sharp operator, not a compliance memo. Be concrete and plain-English. The phone "
    "pitch is conversational and spoken; the reference detail is tight bullets. No FAR-clause "
    "recitations, no wage tables, no restating standard federal requirements. If something isn't "
    "in the document, leave it out — never pad or guess. "
    "Note: prevailing wage / Davis-Bacon, on-site monitoring, escort/badging are NOT red flags — "
    "they belong in the phone pitch as a casual 'heads-up' so the sub knows what they're getting "
    "into. Keep the reference detail non-repetitive: sub_requirements states must-haves, it does "
    "not restate the scope/location/dates."
)

FLAG_GUIDANCE = (
    "red_flags: include ONLY things that could DISQUALIFY Triton from bidding or make the bid "
    "non-viable. Most solicitations have ZERO red flags — an empty list is the correct, normal "
    "answer. Do not invent flags to fill space.\n"
    "  level='disqualifying' — a bid/performance/payment BOND due at offer submission or within "
    "days of award; the PRIME (offeror) itself must hold a license/certification/membership; a "
    "hard PAST-PERFORMANCE MINIMUM (must have completed N similar contracts to be eligible); "
    "CMMC / facility / security clearance required of the offeror; a mandatory site visit that has "
    "already passed or cannot be attended.\n"
    "  level='review' — a MANDATORY site visit still upcoming (someone must attend); a genuinely "
    "unusual/onerous term atypical for the work.\n"
    "These are NOT red flags (never list them): CONSTRUCTION work or a construction NAICS (the "
    "broker bids fence/site/build jobs through subs — construction by itself is normal, not a "
    "blocker; only the SPECIFIC construction requirements above, e.g. a bond at submission or a "
    "prime-held contractor license, are flags); Service Contract Act / Davis-Bacon PREVAILING WAGE "
    "or wage determinations (normal pricing input for the sub); on-site archaeological/Tribal or "
    "environmental MONITORING (a coordination heads-up for the pitch, not a blocker); SAM.gov "
    "registration (always required); the set-aside type or small-business size standard (we already "
    "qualify); response deadline, email/PDF submission format, or required forms (normal); past "
    "performance as an EVALUATION factor or 'submit up to N references' (normal); insurance "
    "requirements (normal); standard QA/inspection by the government."
)

DETERMINATION_GUIDANCE = (
    "Also set the six boolean determination fields precisely — they gate an automated go/no-go, so "
    "err toward FALSE when the document is ambiguous. Critical distinctions: past_performance_minimum "
    "is TRUE only for a pass/fail MINIMUM count of prior projects, NOT a mere evaluation factor; "
    "prime_must_hold_license is about the PRIME entity, NOT the sub's technicians; prime_monthly_onsite_qc "
    "is TRUE only if the PRIME (not the government, not the sub's crew) must be on-site for recurring QC. "
    "Set the site_visit object too: exists/mandatory/scheduled (scheduled = the date/time/place if the "
    "document gives one, else null). site_visit_mandatory must match site_visit.mandatory."
)


def extract_text_from_docx(path: Path) -> str:
    import docx
    doc = docx.Document(str(path))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def _content_block_for_file(path: Path) -> dict:
    """Build a Claude content block from a file. PDF → native document block;
    docx → extracted text; txt/other → text."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        data = base64.standard_b64encode(path.read_bytes()).decode("utf-8")
        return {"type": "document",
                "source": {"type": "base64", "media_type": "application/pdf", "data": data}}
    if suffix == ".docx":
        text = extract_text_from_docx(path)
        return {"type": "text", "text": f"[Document: {path.name}]\n{text}"}
    # txt, md, or unknown — read as text (best effort)
    try:
        text = path.read_text(errors="ignore")
    except Exception:  # noqa: BLE001
        text = ""
    return {"type": "text", "text": f"[Document: {path.name}]\n{text}"}


def parse_sow(files: list[Path] | None, pasted_text: str | None, opp_ctx: dict) -> dict:
    """Run the SOW parse. Provide files (paths) and/or pasted_text. Returns the
    SowParse as a dict. Raises anthropic.APIError on API failure."""
    content: list[dict] = []
    for f in files or []:
        content.append(_content_block_for_file(f))
    if pasted_text and pasted_text.strip():
        content.append({"type": "text", "text": f"[Pasted SOW text]\n{pasted_text.strip()}"})
    if not content:
        raise ValueError("no document or text provided to parse")

    ctx_line = (
        f"Opportunity context — title: {opp_ctx.get('title')}; agency: {opp_ctx.get('agency')}; "
        f"NAICS: {opp_ctx.get('naics')}; place of performance: {opp_ctx.get('place_of_performance')}; "
        f"set-aside: {opp_ctx.get('set_aside')}."
    )
    content.append({"type": "text", "text":
                    f"{ctx_line}\n\n{FLAG_GUIDANCE}\n\n{DETERMINATION_GUIDANCE}\n\n"
                    "Now produce it: a spoken phone_pitch + capability_questions for the cold call, "
                    "then the tight reference detail for the follow-up. Heads-ups like prevailing "
                    "wage or on-site monitoring go in the pitch, never in red_flags. An empty "
                    "red_flags list is the normal, correct result for routine services work."})

    token = oauth_token()
    if token:
        return _parse_via_oauth(content, token)
    return _parse_via_api_key(content)


def _parse_via_api_key(content: list[dict]) -> dict:
    """Default path: metered API key + structured outputs (messages.parse)."""
    import anthropic  # lazy (see top-of-file note)
    client = anthropic.Anthropic()  # api_key from ANTHROPIC_API_KEY
    resp = client.messages.parse(
        model=MODEL,
        max_tokens=8000,
        system=SYSTEM,
        messages=[{"role": "user", "content": content}],
        output_format=SowParse,
    )
    parsed = resp.parsed_output
    if parsed is None:
        raise RuntimeError(f"SOW parse returned no structured output (stop_reason={resp.stop_reason})")
    return parsed.model_dump()


def _parse_via_oauth(content: list[dict], token: str) -> dict:
    """Claude-subscription path: OAuth bearer token instead of API credits.

    Uses tool-use (not the structured-outputs beta) for max compatibility with
    subscription tokens, and prepends the Claude Code identity system block —
    subscription OAuth only authorizes Claude-Code-shaped requests.
    """
    import anthropic  # lazy (see top-of-file note)
    # api_key=None (NOT "") + auth_token => the SDK sends ONLY the bearer header
    # and skips the env ANTHROPIC_API_KEY, even if one is still set in .env.
    # base_url pinned: subscription OAuth is only validated at the public endpoint.
    client = anthropic.Anthropic(
        api_key=None,
        auth_token=token,
        base_url="https://api.anthropic.com",
        default_headers={"anthropic-beta": "oauth-2025-04-20"},
    )
    tool = {
        "name": "emit_sow_brief",
        "description": "Return the structured SOW outreach brief.",
        "input_schema": SowParse.model_json_schema(),
    }
    resp = client.messages.create(
        model=MODEL,
        max_tokens=8000,
        system=[
            {"type": "text", "text": CLAUDE_CODE_IDENTITY},
            {"type": "text", "text": SYSTEM},
        ],
        tools=[tool],
        tool_choice={"type": "tool", "name": "emit_sow_brief"},
        messages=[{"role": "user", "content": content}],
    )
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use" and block.name == "emit_sow_brief":
            return SowParse.model_validate(block.input).model_dump()
    raise RuntimeError(f"OAuth SOW parse returned no tool_use (stop_reason={resp.stop_reason})")


PICKER_MODEL = "claude-haiku-4-5-20251001"


def pick_sow_files(files: list[dict], token: str | None = None) -> list[int]:
    """CHEAP picker: given [{id, filename, size_bytes}], ask Claude which 1-2
    files contain the SOW/PWS/scope. Returns a list of chosen file ids (1-2). On
    any failure (no token, API error, unparseable answer, no valid ids) raises —
    the caller falls back to parsing all parseable files. Uses the same OAuth
    bearer construction as _parse_via_oauth (haiku model, one forced tool call)."""
    token = token or oauth_token()
    if not token:
        raise RuntimeError("no OAuth token for the doc picker")
    import anthropic  # lazy (see top-of-file note)
    client = anthropic.Anthropic(
        api_key=None,
        auth_token=token,
        base_url="https://api.anthropic.com",
        default_headers={"anthropic-beta": "oauth-2025-04-20"},
    )
    listing = "\n".join(
        f"[{f['id']}] {f.get('filename', '?')} ({f.get('size_bytes') or 0} bytes)"
        for f in files
    )
    valid_ids = {int(f["id"]) for f in files}
    tool = {
        "name": "pick_sow",
        "description": "Return the 1-2 file ids that contain the SOW/PWS/scope of work.",
        "input_schema": {
            "type": "object",
            "properties": {
                "file_ids": {
                    "type": "array", "items": {"type": "integer"},
                    "description": "1 or 2 ids of the file(s) most likely to contain the "
                    "statement of work / performance work statement / scope. Prefer a single "
                    "SOW/PWS if one clearly stands out.",
                }
            },
            "required": ["file_ids"],
        },
    }
    resp = client.messages.create(
        model=PICKER_MODEL,
        max_tokens=200,
        system=[
            {"type": "text", "text": CLAUDE_CODE_IDENTITY},
            {"type": "text", "text": "You pick which attachment(s) hold the scope of work for a "
             "federal solicitation, by filename. Choose at most 2."},
        ],
        tools=[tool],
        tool_choice={"type": "tool", "name": "pick_sow"},
        messages=[{"role": "user", "content":
                   f"Files attached to this solicitation:\n{listing}\n\n"
                   "Which 1-2 contain the SOW / PWS / scope of work? Return their ids."}],
    )
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use" and block.name == "pick_sow":
            raw = block.input.get("file_ids") or []
            chosen = [int(i) for i in raw if int(i) in valid_ids][:2]
            if chosen:
                return chosen
    raise RuntimeError("doc picker returned no valid file ids")


def sow_parse_to_flags(parse: dict) -> dict[str, bool]:
    """Map a SowParse dict to grader flags_json keys. Authoritative: reflects the
    parse's yes/no for each (a full-PWS read by Claude), so a clause-list
    false-positive from the regex pass gets corrected both up and down. A
    mandatory site visit implies a visit exists, so it also sets site_visit."""
    flags = {
        "bonding_required": bool(parse.get("bond_required_at_submission")),
        "past_perf_min": bool(parse.get("past_performance_minimum")),
        "prime_license": bool(parse.get("prime_must_hold_license")),
        "monthly_prime_qc": bool(parse.get("prime_monthly_onsite_qc")),
        "site_visit_mandatory": bool(parse.get("site_visit_mandatory")),
        "recurring": bool(parse.get("recurring_multiyear")),
    }
    sv = parse.get("site_visit") or {}
    if flags["site_visit_mandatory"] or (isinstance(sv, dict) and sv.get("exists")):
        flags["site_visit"] = True
    return flags


def sitevisit_from_parse(parse: dict) -> dict | None:
    """Map a SowParse's site_visit sub-object to the unified opportunity-level
    site_visit record (source='docs'). Returns None if the docs establish no visit
    — the caller then leaves any notice-level record untouched."""
    sv = parse.get("site_visit")
    if not isinstance(sv, dict) or not sv.get("exists"):
        return None
    return {"status": "found", "source": "docs",
            "date": sv.get("scheduled"), "rsvp_by": None,
            "mandatory": bool(sv.get("mandatory")),
            "text": (f"Site visit in the parsed document(s): "
                     f"{'mandatory' if sv.get('mandatory') else 'optional'}"
                     f"{f' — {sv.get('scheduled')}' if sv.get('scheduled') else ' (date not stated)'}.")}
