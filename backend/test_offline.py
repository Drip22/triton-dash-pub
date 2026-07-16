"""Offline tests for scan parsing/classification + pricing math.

No network, no SAM quota. Uses a real raw_json sample from the legacy
cache.db when available, plus synthetic description text for flag/tier cases.

Run: venv/bin/python -m backend.test_offline
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from backend.services import amendment_service, fit_service, sam_service
from backend.services.comps_service import (
    parse_state_from_pop, rank_comps, compute_anchor,
    extract_scope_terms, derive_place_from_parse, build_relaxation_ladder,
    fetch_parse_driven_comps, score_similarity, MIN_COMPS_FOR_RUNG,
    annualize_comp, duration_class_from_parse, comp_duration_class,
    compute_anchor_avg,
)
from backend.services.pricing import calc_waterfall

CACHE_DB = Path(__file__).parent / "testdata" / "cache.db"  # optional fixture, test self-skips

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def test_raw_json_parsing() -> None:
    print("raw_json parsing (real cache.db sample):")
    if not CACHE_DB.exists():
        print("  SKIP  cache.db missing")
        return
    src = sqlite3.connect(CACHE_DB)
    raw = src.execute("SELECT raw_json FROM opportunities LIMIT 1").fetchone()[0]
    src.close()
    opp = json.loads(raw)
    row = sam_service.opp_to_row(opp)
    check("notice_id mapped", bool(row["notice_id"]))
    check("title mapped", bool(row["title"]))
    check("naics mapped", row["naics"] and row["naics"].isdigit())
    check("sam_url mapped", row["sam_url"].startswith("https://sam.gov"))
    check("pop parsed", isinstance(row["place_of_performance"], str))
    c = sam_service.classify_opportunity(opp, "")
    check("tier unknown w/o description", c["tier"] == "unknown", c["tier"])
    # detect_flags emits every FLAG_PATTERNS key PLUS the computed
    # site_visit_mandatory (which has negation logic, not a flat pattern).
    check("flags dict complete",
          set(c["flags"]) == set(sam_service.FLAG_PATTERNS) | {"site_visit_mandatory"})


def test_tier_detection() -> None:
    print("FAR 52.219-14 tier detection:")
    base = "This is a janitorial services solicitation for routine cleaning. " * 3
    check("clause number -> tier2",
          sam_service.detect_subcontracting_limit_tier(base + "FAR 52.219-14 applies.") == "tier2")
    check("en-dash clause -> tier2",
          sam_service.detect_subcontracting_limit_tier(base + "see 52.219–14.") == "tier2")
    check("clause title -> tier2",
          sam_service.detect_subcontracting_limit_tier(base + "Limitations on Subcontracting.") == "tier2")
    check("clean text -> tier1",
          sam_service.detect_subcontracting_limit_tier(base) == "tier1")
    check("empty -> unknown",
          sam_service.detect_subcontracting_limit_tier("") == "unknown")


def test_flags() -> None:
    print("flag auto-detection:")
    f = sam_service.detect_flags(
        "Contractor shall attend the mandatory site visit. A bid bond is required. "
        "Davis-Bacon wage rates apply. Wage Determination WD 2025-5631 attached. "
        "CMMC Level 2 certification required."
    )
    check("site_visit", f["site_visit"])
    check("site_visit_mandatory (mandatory phrasing)", f["site_visit_mandatory"])
    check("bonding_required", f["bonding_required"])
    check("davis_bacon_suspect", f["davis_bacon_suspect"])
    check("wd_present", f["wd_present"])
    check("cmmc", f["cmmc"])
    clean = sam_service.detect_flags("Routine lawn mowing at the ranger station.")
    check("clean text -> all false", not any(clean.values()))

    # recurring — high precision (option years / base year / IDIQ / BPA), NOT bare "option"
    check("recurring: base+option years",
          sam_service.detect_flags("Base year plus four (4) option years.")["recurring"])
    check("recurring: IDIQ/BPA",
          sam_service.detect_flags("This is an IDIQ awarded under a BPA.")["recurring"])
    check("one-time -> not recurring",
          not sam_service.detect_flags("One-time tree removal within 90 days of award.")["recurring"])
    check("'optional' alone doesn't trip recurring",
          not sam_service.detect_flags("An optional site visit will be held.")["recurring"])

    # site_visit_mandatory negation — optional / not-required must NOT flag mandatory
    opt = sam_service.detect_flags("An optional site visit will be held July 7; attendance is not required.")
    check("optional visit -> site_visit True", opt["site_visit"])
    check("optional visit -> mandatory False", not opt["site_visit_mandatory"])
    check("'not mandatory' -> mandatory False",
          not sam_service.detect_flags("A site visit is not mandatory but is encouraged.")["site_visit_mandatory"])

    # extract_site_visit — pull date + RSVP/notify-by deadline from a notice body
    real = ("Defensible space must be created around the building. A site visit will be "
            "conducted on 30 June 2026 at 9:00 am. All contractors interested in attending "
            "must contact Jane Doe at jane.d.doe@usace.army.mil and John Roe @ john.roe@usace.army.mil "
            "by 3:00 PM on 26 June 2026 and provide the name(s) attending. All attendees must have a REAL ID.")
    sv = sam_service.extract_site_visit(real)
    check("extract: status found", sv["status"] == "found")
    check("extract: visit date", sv["date"] == "30 June 2026 at 9:00 am")
    check("extract: rsvp deadline (through emails)", sv["rsvp_by"] == "26 June 2026")
    check("extract: not mandatory (invitational)", sv["mandatory"] is False)
    check("extract: snippet carries the visit text", "site visit" in (sv["text"] or "").lower())
    none = sam_service.extract_site_visit("Provide labor to mow the lawn weekly. Quotes due July 9.")
    check("extract: no visit -> none", none["status"] == "none" and none["date"] is None)
    mand = sam_service.extract_site_visit("A mandatory site visit is required on August 5, 2026 at 10:00 AM.")
    check("extract: mandatory detected", mand["mandatory"] is True and mand["date"] == "August 5, 2026 at 10:00 AM")
    # sitevisit_from_parse — docs-source record when the notice had nothing
    from backend.services import sow_service
    ds = sow_service.sitevisit_from_parse({"site_visit": {"exists": True, "mandatory": True, "scheduled": "5 Aug 2026"}})
    check("parse->sitevisit: docs source", ds and ds["source"] == "docs" and ds["mandatory"] and ds["date"] == "5 Aug 2026")
    check("parse->sitevisit: none when no visit",
          sow_service.sitevisit_from_parse({"site_visit": {"exists": False}}) is None)

    # passes_filters base-year headroom (5x): multi-year total stays, huge total drops
    cfg = sam_service.ScanConfig.from_dict(
        {"naics_codes": ["561720"], "min_award": 15000, "max_award": 150000})
    check("multi-year total within 5x headroom passes",
          sam_service.passes_filters({"award": {"amount": "400000"}, "title": "x"}, cfg))
    check("huge total beyond 5x excluded",
          not sam_service.passes_filters({"award": {"amount": "2000000"}, "title": "x"}, cfg))
    check("under-min excluded",
          not sam_service.passes_filters({"award": {"amount": "5000"}, "title": "x"}, cfg))


def test_instrument() -> None:
    print("instrument type detection:")
    check("RFQ in title", sam_service.detect_instrument_type("Solicitation", "RFQ - Janitorial INF") == "rfq")
    check("request for proposal", sam_service.detect_instrument_type("Solicitation", "Request for Proposal: Grounds") == "rfp")
    check("combined synopsis", sam_service.detect_instrument_type("Combined Synopsis/Solicitation", "Janitorial Services") == "combined")
    check("plain solicitation -> unknown", sam_service.detect_instrument_type("Solicitation", "Janitorial Services") == "unknown")


def test_comps_ranking() -> None:
    print("comps ranking + anchor:")
    check("state from PoP", parse_state_from_pop("Bishop, CA") == "CA")
    check("state from bare code", parse_state_from_pop("CA") == "CA")
    comps = [
        {"agency": "General Services Administration", "amount": 60000, "award_id": "X1", "recipient": "A"},
        {"agency": "Forest Service / USDA", "amount": 80000, "award_id": "X2", "recipient": "B"},
        {"agency": "Dept of Navy", "amount": 57000, "award_id": "X3", "recipient": "C"},
    ]
    ranked = rank_comps(comps, "AGRICULTURE, DEPARTMENT OF.FOREST SERVICE.INYO NATIONAL FOREST")
    check("same-agency comp first", ranked[0]["award_id"] == "X2", ranked[0]["award_id"])
    anchor = compute_anchor(ranked)
    check("anchor = same-agency amount", anchor["anchor"] == 80000, str(anchor))
    check("suggested bid = 95% anchor", anchor["suggested_bid"] == 76000.0, str(anchor))


def test_pricing() -> None:
    print("pricing waterfall:")
    r = calc_waterfall(40000, insurance_pct=1.5, unison_fee_pct=0, margin_pct=20)
    check("bid = 40000*1.015*1.20 = 48720", r["bid_price"] == 48720.0, str(r["bid_price"]))
    check("no warnings at 20% margin", r["warnings"] == [])
    r2 = calc_waterfall(40000, margin_pct=30)
    check("warning above 25% margin", any("broker band" in w for w in r2["warnings"]))
    r3 = calc_waterfall(40000, unison_fee_pct=0, opportunity_text="Quotes via Unison Marketplace")
    check("warning when Unison mentioned but fee 0", any("Unison" in w for w in r3["warnings"]))


def test_resource_links() -> None:
    print("SOW auto-download — resource link extraction:")
    base = "https://sam.gov/api/prod/opps/v3/opportunities/resources/files"
    raw = {"resourceLinks": [f"{base}/AAA/download", f"{base}/AAA/download",
                             f"{base}/BBB/download", None, 123]}
    links = sam_service.extract_resource_links(raw)
    check("dedup + filter non-strings", links == [f"{base}/AAA/download", f"{base}/BBB/download"], str(links))
    check("no resourceLinks -> empty", sam_service.extract_resource_links({}) == [])

    class _R:
        def __init__(self, cd):
            self.headers = {"Content-Disposition": cd} if cd else {}
    n1 = sam_service.filename_from_response(_R('attachment; filename="SOW_Final.pdf"'), f"{base}/AAA/download")
    check("filename from content-disposition", n1 == "SOW_Final.pdf", n1)
    n_enc = sam_service.filename_from_response(_R('attachment; filename="A21+-+%28B%29+Performance+Work+Statement.pdf"'), f"{base}/AAA/download")
    check("url-encoded filename decoded", n_enc == "A21 - (B) Performance Work Statement.pdf", n_enc)
    n2 = sam_service.filename_from_response(_R(None), f"{base}/abcdef123456/download")
    check("filename fallback to file id", n2.startswith("sam-abcdef"), n2)


def test_amendment() -> None:
    print("amendment (SF30) detection:")
    stored = {"noticeId": "N1", "postedDate": "2026-06-01",
              "responseDeadLine": "2026-07-01T17:00:00-04:00", "solicitationNumber": "SOL-123"}
    same = amendment_service.detect_amendment(stored, [stored])
    check("identical -> no change", same["changed"] is False, str(same))
    newer = {"noticeId": "N2", "postedDate": "2026-06-10",
             "responseDeadLine": "2026-07-15T17:00:00-04:00"}
    det = amendment_service.detect_amendment(stored, [stored, newer])
    check("newer record -> changed", det["changed"] is True, str(det))
    check("deadline change captured", any("deadline changed" in c for c in det["changes"]), str(det["changes"]))
    check("latest deadline surfaced", det["latest_deadline"] == "2026-07-15T17:00:00-04:00", det["latest_deadline"])
    empty = amendment_service.detect_amendment(stored, [])
    check("empty fetch -> safe/unchanged", empty["changed"] is False, str(empty))

    # Cross-shape: action_pull stored (posted/deadline/notice_id) vs SAM record.
    ap = {"notice_id": "AP1", "posted": "2026-06-02",
          "deadline": "2026-07-06T14:00:00-04:00", "sol": "W1"}
    same_sam = {"noticeId": "SAM1", "postedDate": "2026-06-02",
                "responseDeadLine": "2026-07-06T14:00:00-04:00", "type": "Solicitation"}
    d_same = amendment_service.detect_amendment(ap, [same_sam])
    check("cross-shape, same dates + different id -> NOT changed (no false positive)",
          d_same["changed"] is False, str(d_same))
    reposted = {"noticeId": "SAM1", "postedDate": "2026-06-23",
                "responseDeadLine": "2026-07-06T14:00:00-04:00", "type": "Solicitation"}
    d_rep = amendment_service.detect_amendment(ap, [reposted])
    check("cross-shape, SAM re-posted later -> changed", d_rep["changed"] is True, str(d_rep))
    check("re-post reason, not deadline (deadline unchanged)",
          any("re-posted" in c for c in d_rep["changes"]) and not any("deadline changed" in c for c in d_rep["changes"]),
          str(d_rep["changes"]))


def test_award_detection() -> None:
    print("award (Award Notice) detection:")
    from backend.services import award_service
    none = award_service.detect_award([])
    check("no records -> not found", none["award_found"] is False, str(none))
    solicitation_only = [{"noticeId": "N1", "type": "Combined Synopsis/Solicitation"}]
    check("solicitation record -> not an award",
          award_service.detect_award(solicitation_only)["award_found"] is False)
    award_rec = [{
        "noticeId": "AW1", "type": "Award Notice", "postedDate": "2026-07-30",
        "uiLink": "https://sam.gov/opp/AW1/view",
        "award": {"date": "2026-07-29", "number": "FA999926F0001", "amount": "34250",
                  "awardee": {"name": "Redd's Tree Service"}},
    }]
    det = award_service.detect_award(award_rec)
    check("award notice -> found", det["award_found"] is True, str(det))
    check("awardee captured", det["awardee_name"] == "Redd's Tree Service", str(det["awardee_name"]))
    check("amount parsed to float", det["award_amount"] == 34250.0, str(det["award_amount"]))
    check("award date captured", det["award_date"] == "2026-07-29", str(det["award_date"]))
    check("notice link captured", det["award_notice_link"].endswith("/AW1/view"), str(det["award_notice_link"]))
    check("source = sam", det["source"] == "sam")
    # FPDS backstop match by awarding office code
    fpds = [{"agency": "DEPT OF THE AIR FORCE FA9999", "naics": "561730", "amount": 34000},
            {"agency": "ARMY CORPS", "naics": "561730", "amount": 50000}]
    matched = award_service.match_fpds_backstop(fpds, "FA9999", "561730")
    check("fpds backstop matches awarding office", len(matched) == 1 and matched[0]["amount"] == 34000, str(matched))
    # opp_to_row captures the solicitation number so future scans can be polled
    row = sam_service.opp_to_row({"noticeId": "X", "solicitationNumber": "FA999926Q0001"})
    check("opp_to_row captures solicitation_number", row["solicitation_number"] == "FA999926Q0001", str(row.get("solicitation_number")))
    row2 = sam_service.opp_to_row({"noticeId": "Y"})
    check("opp_to_row solicitation_number None when absent", row2["solicitation_number"] is None)


def test_bid_timers() -> None:
    print("submitted-bid expiry timers:")
    from datetime import datetime, timezone
    from backend.services import bid_timer_service as bts
    now = datetime(2026, 6, 27, tzinfo=timezone.utc)  # fixture submitted_at date
    pricing = {"sub_price_hold_until": "2026-07-22", "offer_valid_until": "2026-08-30"}
    r = bts.compute_timers(pricing, "2026-06-27", now)
    by = {t["key"]: t for t in r["timers"]}
    check("sub price-hold days_left = 25", by["sub_price_hold"]["days_left"] == 25, str(by["sub_price_hold"]))
    check("offer validity days_left = 64", by["offer_valid"]["days_left"] == 64, str(by["offer_valid"]))
    check("days_outstanding = 0 on submit day", r["days_outstanding"] == 0, str(r["days_outstanding"]))
    check("no warnings far out", r["any_warning"] is False, str(r))
    # within the 7-day warn window
    near = bts.compute_timers({"sub_price_hold_until": "2026-07-22"},
                              "2026-06-27", datetime(2026, 7, 18, tzinfo=timezone.utc))
    check("hold within 7d -> warn", near["timers"][0]["status"] == "warn", str(near["timers"][0]))
    check("warn trips any_warning", near["any_warning"] is True)
    # past the hold date
    past = bts.compute_timers({"sub_price_hold_until": "2026-07-22"},
                              "2026-06-27", datetime(2026, 7, 25, tzinfo=timezone.utc))
    check("hold past -> expired", past["timers"][0]["status"] == "expired", str(past["timers"][0]))
    check("worst_status = expired", past["worst_status"] == "expired")
    # stale: 30+ days outstanding, no decision
    stale = bts.compute_timers({}, "2026-06-27", datetime(2026, 8, 1, tzinfo=timezone.utc))
    check("35d outstanding -> stale", stale["outstanding_status"] == "stale", str(stale["days_outstanding"]))


def test_fit_scoring() -> None:
    print("best-fit scoring (fit_service.score_fit):")

    def base(**over):
        # Minimal opp: tier unknown (+5), instrument unknown (+4), no deadline
        # (+5), no sub/thin market (+0). NAICS/flags/pop supplied per-case.
        o = {"naics": "561720", "flags": {}}
        o.update(over)
        return o

    # --- helper geography ---
    check("_within_4hr_sd San Diego PoP", fit_service._within_4hr_sd("Naval Base, San Diego, CA"))
    check("_within_4hr_sd case-insensitive", fit_service._within_4hr_sd("camp pendleton, ca"))
    check("_within_4hr_sd far NorCal -> False", not fit_service._within_4hr_sd("Eureka, CA"))
    check("_within_4hr_sd None -> False", not fit_service._within_4hr_sd(None))

    # --- flat NAICS weight: every core code is +15 and EQUAL ---
    r_jan = fit_service.score_fit(base(naics="561720"), [], None, None)
    r_790 = fit_service.score_fit(base(naics="561790"), [], None, None)  # was wrongly +2
    r_320 = fit_service.score_fit(base(naics="238320"), [], None, None)
    check("561720 core = 29", r_jan["score"] == 29, str(r_jan))
    check("561790 now equals 561720 (flat +15)", r_790["score"] == r_jan["score"], str(r_790))
    check("238320 core equals 561720", r_320["score"] == r_jan["score"], str(r_320))
    check("core NAICS reason present", "core NAICS" in r_jan["reasons"], str(r_jan["reasons"]))
    r_prov = fit_service.score_fit(base(naics="811310"), [], None, None)
    check("provisional core (811310) = +15", r_prov["score"] == 29, str(r_prov))
    check("provisional reason label", "core NAICS (provisional)" in r_prov["reasons"], str(r_prov["reasons"]))
    r_sec = fit_service.score_fit(base(naics="541611"), [], None, None)
    check("secondary NAICS = +8 (22)", r_sec["score"] == 22, str(r_sec))
    r_other = fit_service.score_fit(base(naics="999999"), [], None, None)
    check("non-list NAICS = +2 (16)", r_other["score"] == 16, str(r_other))

    # --- hard auto-DQ: bonding/past_perf/prime_license/cmmc kill outright ---
    for flag, frag in [("bonding_required", "bond"), ("past_perf_min", "past-performance"),
                       ("prime_license", "license"), ("cmmc", "CMMC")]:
        rdq = fit_service.score_fit(base(flags={flag: True}), [], None, None)
        check(f"DQ flag {flag} -> grade DQ", rdq["grade"] == "DQ", str(rdq))
        check(f"DQ flag {flag} -> score 0", rdq["score"] == 0, str(rdq))
        check(f"DQ flag {flag} -> AUTO-DQ reason", any(frag in r and r.startswith("AUTO-DQ") for r in rdq["reasons"]), str(rdq["reasons"]))
    multi = fit_service.score_fit(base(flags={"bonding_required": True, "cmmc": True}), [], None, None)
    check("multiple DQ flags collect all reasons", len(multi["reasons"]) == 2, str(multi["reasons"]))

    # --- recurring / monthly-QC are penalties, NOT kills ---
    rqc = fit_service.score_fit(base(flags={"monthly_prime_qc": True}), [], None, None)
    check("monthly_prime_qc -25 (29->4)", rqc["score"] == 4 and rqc["grade"] != "DQ", str(rqc))
    check("monthly QC reason", any("monthly prime" in r for r in rqc["reasons"]), str(rqc["reasons"]))
    rrec = fit_service.score_fit(base(flags={"recurring": True}), [], None, None)
    check("recurring -10 (29->19)", rrec["score"] == 19, str(rrec))
    rdb = fit_service.score_fit(base(flags={"davis_bacon_suspect": True}), [], None, None)
    check("davis_bacon now 0 penalty (stays 29), not DQ", rdb["score"] == 29 and rdb["grade"] != "DQ", str(rdb))
    check("davis_bacon informational reason present",
          any("Davis-Bacon" in r for r in rdb["reasons"]), str(rdb["reasons"]))

    # --- site visit: geo-aware, never a kill ---
    ropt = fit_service.score_fit(base(flags={"site_visit": True}), [], None, None)
    check("optional site visit -2 (29->27)", ropt["score"] == 27, str(ropt))
    check("optional site-visit reason", any("optional" in r for r in ropt["reasons"]), str(ropt["reasons"]))
    r_in = fit_service.score_fit(
        base(flags={"site_visit": True, "site_visit_mandatory": True},
             place_of_performance="MCAS Miramar, San Diego, CA"), [], None, None)
    check("mandatory site visit within SoCal -> 0 penalty (29)", r_in["score"] == 29, str(r_in))
    check("within-SoCal reason", any("within SoCal" in r for r in r_in["reasons"]), str(r_in["reasons"]))
    r_far = fit_service.score_fit(
        base(flags={"site_visit": True, "site_visit_mandatory": True},
             place_of_performance="Fort Wainwright, AK"), [], None, None)
    check("mandatory site visit >4hr SD -> -8 (21), not DQ", r_far["score"] == 21 and r_far["grade"] != "DQ", str(r_far))
    check("far-site REVIEW reason", any("REVIEW" in r for r in r_far["reasons"]), str(r_far["reasons"]))

    # --- DQ short-circuits before site-visit/penalty logic ---
    rmix = fit_service.score_fit(
        base(flags={"bonding_required": True, "site_visit": True, "recurring": True}), [], None, None)
    check("DQ wins over penalties (score 0, only DQ reason)",
          rmix["score"] == 0 and all(r.startswith("AUTO-DQ") for r in rmix["reasons"]), str(rmix))


def test_sow_flags() -> None:
    print("SOW parse -> grader flags (sow_service.sow_parse_to_flags):")
    from backend.services import sow_service
    # DSCR-like: past-perf MINIMUM + bond -> both DQ flags set
    dscr = sow_service.sow_parse_to_flags({
        "bond_required_at_submission": True, "past_performance_minimum": True,
        "recurring_multiyear": False})
    check("DSCR-like -> bonding_required", dscr["bonding_required"])
    check("DSCR-like -> past_perf_min", dscr["past_perf_min"])
    # Clean recurring janitorial: past-perf is an eval factor (False), recurring True
    # -> NO DQ flags, only the recurring downgrade. This is the load-bearing case:
    # a multi-year clean opp must NOT get auto-DQ'd.
    clean = sow_service.sow_parse_to_flags({
        "past_performance_minimum": False, "recurring_multiyear": True})
    check("clean recurring -> no DQ flags", not any(
        clean[k] for k in ("bonding_required", "past_perf_min", "prime_license", "monthly_prime_qc")))
    check("clean recurring -> recurring True (downgrade not DQ)", clean["recurring"])
    # mandatory site visit implies a visit exists
    mand = sow_service.sow_parse_to_flags({"site_visit_mandatory": True})
    check("mandatory site visit also sets site_visit", mand["site_visit"] and mand["site_visit_mandatory"])
    check("empty parse -> all False", not any(sow_service.sow_parse_to_flags({}).values()))


def test_sub_finder() -> None:
    print("subcontractor finder (query derivation + places normalize):")
    from backend.services import places_service, sub_finder_service
    q = sub_finder_service.derive_query(
        {"naics": "561730", "title": "x", "place_of_performance": "Springfield, IL"})
    check("NAICS->trade query", "landscaping" in q.lower(), q)
    check("query includes place", "Springfield, IL" in q, q)
    qt = sub_finder_service.derive_query(
        {"naics": "000000", "title": "Hazard Tree & Stump Removal", "place_of_performance": "Dresser, WI"})
    check("title fallback (tree)", "tree" in qt.lower(), qt)
    # placeholder PoP ('—') must NOT become 'near —' (that caused IP-based results)
    qd = sub_finder_service.derive_query(
        {"naics": "238990", "title": "fence", "place_of_performance": "—"})
    check("placeholder place dropped (no 'near')", "near" not in qd, qd)
    qo = sub_finder_service.derive_query(
        {"naics": "238990", "title": "fence", "place_of_performance": "—"}, location="Roanoke, VA")
    check("location override wins over placeholder", qo.endswith("near Roanoke, VA"), qo)
    check("clean_place strips placeholders", sub_finder_service.clean_place("N/A") is None)
    samp = {"displayName": {"text": "Reddy Tree LLC"}, "nationalPhoneNumber": "(501) 555-1212",
            "websiteUri": "https://x.com", "rating": 4.6, "userRatingCount": 33,
            "addressComponents": [{"types": ["locality"], "longText": "Springfield"},
                                  {"types": ["administrative_area_level_1"], "shortText": "IL"}]}
    n = places_service.normalize(samp)
    check("places normalize name+phone", n["name"] == "Reddy Tree LLC" and n["phone"] == "(501) 555-1212", str(n))
    check("places normalize city/state", n["city"] == "Springfield" and n["state"] == "IL", str(n))

    # --- A3: parse-enriched query (trade + location mined from a SOW parse) ---
    parse_ctx = {"location": "two NPS sites near St. Croix Falls & Dresser, WI",
                 "sub_requirements": "Must self-perform chain-link fence and automated gate install.",
                 "key_numbers": ["~700 ft chain-link removed + replaced"]}
    qp = sub_finder_service.derive_query(
        {"naics": "000000", "title": "generic contract", "place_of_performance": "—"},
        parse_ctx=parse_ctx)
    check("parse trade wins over generic fallback", "chain-link" in qp.lower(), qp)
    check("parse location used when opp PoP is a placeholder", "Croix Falls" in qp, qp)
    # explicit location override still wins over the parse's location
    qp2 = sub_finder_service.derive_query(
        {"naics": "000000", "title": "x", "place_of_performance": "—"},
        location="Roanoke, VA", parse_ctx=parse_ctx)
    check("explicit location override beats parse location", qp2.endswith("near Roanoke, VA"), qp2)
    # no parse -> unchanged behavior
    qnone = sub_finder_service.derive_query(
        {"naics": "238990", "title": "fence", "place_of_performance": "Roanoke, VA"})
    check("no parse_ctx -> normal NAICS trade", "fencing contractor" in qnone.lower(), qnone)

    # --- A1: dedupe key + find_more_subs plumbing (pure parts only) ---
    check("dedupe key is case/space insensitive",
          sub_finder_service._dedupe_key("  ACME   Fence Co.  ") == "acme fence co.")
    check("dedupe key handles None", sub_finder_service._dedupe_key(None) == "")

    # search_text_page returns (candidates, next_page_token) and normalize()
    # still works the same when a nextPageToken is present in the payload.
    check("search_text_page is exposed", hasattr(places_service, "search_text_page"))


def test_parse_driven_comps() -> None:
    print("parse-driven comps (scope terms, place, ladder, scoring):")

    # --- Term extraction, NEW shape (what_it_is + key_numbers) ---
    new_parse = {
        "what_it_is": "Herbicide/pesticide spraying across 7 USACE lakes. Spray "
                      "road edges, boat ramps, dam rip-rap, plus fire ant "
                      "treatment. Sub provides all chems, equipment, PPE.",
        "location": "Trinity Region lakes, North TX: Benbrook, Grapevine. "
                    "Counties: Tarrant, Denton.",
        "key_numbers": ["7 lakes", "3-ft spray strips", "colored dye required"],
    }
    t_new = extract_scope_terms(new_parse)
    check("new-shape: 3-6 terms", 3 <= len(t_new) <= 6, str(t_new))
    check("new-shape: keeps trade nouns", "herbicide" in t_new and "spraying" in t_new, str(t_new))
    check("new-shape: drops filler", "provides" not in t_new and "all" not in t_new, str(t_new))
    check("new-shape: trade terms ranked first",
          t_new.index("herbicide") < len(t_new), str(t_new))

    # --- Term extraction, OLD shape (scope_summary + size_metrics + key_tasks) ---
    old_parse = {
        "scope_summary": "USACE seeks hazard tree and vegetation removal. Fell "
                         "and remove 21 designated trees; chipping/disposal of slash.",
        "size_metrics": "21 trees (DBH 5.5-23in); ~2,300 ft2 corridor; stump grinding.",
        "key_tasks": ["Fell 21 marked trees", "Chip slash and woody debris"],
    }
    t_old = extract_scope_terms(old_parse)
    check("old-shape: yields terms", len(t_old) >= 3, str(t_old))
    check("old-shape: keeps trade nouns", "tree" in t_old or "removal" in t_old, str(t_old))

    check("empty parse -> []", extract_scope_terms({}) == [], str(extract_scope_terms({})))

    # --- Place derivation, both shapes + fallback ---
    p_new = derive_place_from_parse(new_parse)
    check("new-shape: state from location", p_new["state"] == "TX", str(p_new))
    fence = {"location": "St. Croix Falls, WI — St. Croix National Scenic Riverway"}
    p_f = derive_place_from_parse(fence)
    check("new-shape: city from location", p_f["city"] == "St. Croix Falls", str(p_f))
    check("new-shape: state parsed", p_f["state"] == "WI", str(p_f))
    old_place = {"place_of_performance": "B. Everett Jordan Lake, Moncure, NC 27559"}
    p_o = derive_place_from_parse(old_place)
    check("old-shape: state from PoP", p_o["state"] == "NC", str(p_o))
    p_fb = derive_place_from_parse({}, fallback_state="CA", fallback_city="Bishop")
    check("fallback state/city used", p_fb["state"] == "CA" and p_fb["city"] == "Bishop", str(p_fb))

    # --- Relaxation ladder shape + ordering (most specific first) ---
    ladder = build_relaxation_ladder("561730", ["herbicide", "spray"],
                                     psc="S208", state="TX", city="Benbrook")
    levels = [r["level"] for r in ladder]
    check("ladder starts most-specific",
          levels[0] == "keywords+psc+city+state", str(levels))
    check("ladder ends naics-only", levels[-1] == "naics+state", str(levels))
    check("ladder drops psc before geo",
          levels.index("keywords+state") < levels.index("keywords"), str(levels))
    # No-city ladder should not emit a city rung
    ladder_nc = build_relaxation_ladder("561730", ["herbicide"], psc="S208",
                                        state="TX", city=None)
    check("no-city ladder has no city rung",
          not any("city" in l["level"] for l in ladder_nc), str([r["level"] for r in ladder_nc]))
    # No-terms ladder collapses to naics+state only
    ladder_nt = build_relaxation_ladder("561730", [], psc="S208", state="TX", city="X")
    check("no-terms ladder is naics-only",
          [r["level"] for r in ladder_nt] == ["naics+state"], str(ladder_nt))

    # --- Ladder walk stops at first rung >= MIN_COMPS_FOR_RUNG (offline stub) ---
    import backend.services.comps_service as cs
    calls: list[dict] = []
    _real = cs.fetch_usaspending_query

    def _stub(naics, **kw):
        calls.append(kw)
        # First rung (has city) returns too few; second returns enough.
        if kw.get("city"):
            return [{"award_id": "A", "amount": 1}]
        return [{"award_id": f"B{i}", "amount": 1} for i in range(MIN_COMPS_FOR_RUNG)]

    cs.fetch_usaspending_query = _stub
    try:
        res = fetch_parse_driven_comps("561730", ["herbicide"], psc="S208",
                                       state="TX", city="Benbrook")
    finally:
        cs.fetch_usaspending_query = _real
    check("walk relaxes past thin rung", res["level_used"] == "keywords+psc+state", str(res["level_used"]))
    check("walk stops at first sufficient rung", len(res["comps"]) == MIN_COMPS_FOR_RUNG, str(len(res["comps"])))
    check("walk records rungs tried", "keywords+psc+city+state" in res["rungs_tried"], str(res["rungs_tried"]))

    # --- Similarity ranking: scope match beats a bigger unrelated award ---
    ctx = {"naics": "561730", "psc": "S208", "agency": "USACE",
           "scope_terms": ["herbicide", "fire", "ant"]}
    on_scope = {"award_id": "ON", "amount": 40000, "psc": "S208",
                "description": "HERBICIDE AND FIRE ANT TREATMENT AT LAKE"}
    off_scope_big = {"award_id": "OFF", "amount": 480000, "psc": "S208",
                     "description": "GROUNDS MOWING AND IRRIGATION MAINTENANCE"}
    s_on, r_on = score_similarity(on_scope, ctx)
    s_off, _ = score_similarity(off_scope_big, ctx)
    check("on-scope outscores bigger off-scope", s_on > s_off, f"{s_on} vs {s_off}")
    check("scope hit produces a reason", any("scope:" in x for x in r_on), str(r_on))
    ranked = sorted([off_scope_big, on_scope],
                    key=lambda c: score_similarity(c, ctx)[0], reverse=True)
    check("fit ranking puts on-scope first (not amount)", ranked[0]["award_id"] == "ON", str(ranked[0]))


def test_comps_sizing_v2() -> None:
    print("comps sizing v2 (annualization, duration class, anchor trimming):")

    # --- B1: annualize_comp ---
    oy = {"amount": 120000, "description": "OPTION YR #2 grounds maintenance",
          "period_start": "2024-01-01", "period_end": "2024-12-31"}
    a_oy = annualize_comp(oy)
    check("OY marker: amount kept as-is", a_oy["annualized_amount"] == 120000, str(a_oy))
    check("OY marker: basis tagged", a_oy["annualize_basis"] == "option_year_marker", str(a_oy))

    five_yr = {"amount": 500000, "description": "landscaping IDIQ base + option years",
               "period_start": "2019-01-01", "period_end": "2024-01-01"}
    a_5y = annualize_comp(five_yr)
    check("5-year span: divided by ~5", 95000 <= a_5y["annualized_amount"] <= 105000, str(a_5y))
    check("5-year span: basis tagged", a_5y["annualize_basis"] == "span_divided", str(a_5y))

    one_yr = {"amount": 60000, "description": "janitorial services",
              "period_start": "2024-01-01", "period_end": "2024-12-31"}
    a_1y = annualize_comp(one_yr)
    check("12-month span: untouched", a_1y["annualized_amount"] == 60000, str(a_1y))
    check("12-month span: basis single_period", a_1y["annualize_basis"] == "single_period", str(a_1y))

    missing = {"amount": 42000, "description": "no dates here"}
    a_missing = annualize_comp(missing)
    check("missing dates: safe passthrough", a_missing["annualized_amount"] == 42000, str(a_missing))
    check("missing dates: basis unknown", a_missing["annualize_basis"] == "unknown", str(a_missing))

    no_amount = {"description": "no amount", "period_start": "2024-01-01", "period_end": "2024-12-31"}
    a_no_amt = annualize_comp(no_amount)
    check("missing amount: safe (None, unknown)",
          a_no_amt["annualized_amount"] is None and a_no_amt["annualize_basis"] == "unknown",
          str(a_no_amt))

    # --- B2: duration classes ---
    parse_90day = {"what_it_is": "Fence removal and replacement.",
                   "key_dates": ["Quotes due 8 Jul 2026", "90-day construction window"]}
    check("parse '90-day' -> one_time",
          duration_class_from_parse(parse_90day) == "one_time",
          str(duration_class_from_parse(parse_90day)))

    parse_multi = {"what_it_is": "Grounds maintenance, base + 4 option years.",
                   "key_dates": ["Base year starts Oct 2026"]}
    check("parse 'base + 4 option years' -> multi_year",
          duration_class_from_parse(parse_multi) == "multi_year",
          str(duration_class_from_parse(parse_multi)))

    parse_bool_multi = {"what_it_is": "Herbicide spraying.", "recurring_multiyear": True}
    check("parse recurring_multiyear=True -> multi_year",
          duration_class_from_parse(parse_bool_multi) == "multi_year",
          str(duration_class_from_parse(parse_bool_multi)))

    check("no parse, no flags -> None", duration_class_from_parse(None, None) is None)
    check("no parse, opp recurring flag -> multi_year",
          duration_class_from_parse(None, {"recurring": True}) == "multi_year")

    comp_with_oy = {"amount": 80000, "description": "OY 3 pest control",
                    "period_start": "2024-01-01", "period_end": "2024-12-31"}
    check("comp with OY marker -> multi_year",
          comp_duration_class(comp_with_oy) == "multi_year", str(comp_with_oy))

    comp_short = {"amount": 30000, "period_start": "2024-01-01", "period_end": "2024-04-01"}
    check("comp with short span, no marker -> one_time",
          comp_duration_class(comp_short) == "one_time", str(comp_short))

    # score_similarity: duration match/mismatch adjusts score
    ctx_one_time = {"naics": "561730", "duration_class": "one_time"}
    s_match, r_match = score_similarity(comp_short, ctx_one_time)
    s_mismatch, r_mismatch = score_similarity(comp_with_oy, ctx_one_time)
    check("duration match scores higher than mismatch", s_match > s_mismatch,
          f"{s_match} vs {s_mismatch}")
    check("duration match reason present", any("same duration class" in r for r in r_match), str(r_match))
    check("duration mismatch reason present", any("duration mismatch" in r for r in r_mismatch), str(r_mismatch))

    # --- B3: anchor outlier trimming ---
    normal_comps = [
        {"award_id": f"N{i}", "recipient": f"Normal Co {i}", "amount": 50000 + i * 1000,
         "psc": "S208", "period_start": "2024-01-01", "period_end": "2024-12-31",
         "description": "herbicide spraying"}
        for i in range(4)
    ]
    outlier = {"award_id": "OUT", "recipient": "Mega Vendor Inc", "amount": 600000,
               "psc": "S208", "period_start": "2024-01-01", "period_end": "2024-12-31",
               "description": "herbicide spraying"}
    ctx_trim = {"naics": "561730", "psc": "S208"}
    anchor_trim = compute_anchor_avg(normal_comps + [outlier], ctx_trim, top_n=5, detail=False)
    check("trimming excludes the 10x-ish outlier", anchor_trim["trimmed_count"] == 1,
          str(anchor_trim))
    check("trimming keeps the rest", anchor_trim["kept_count"] == 4, str(anchor_trim))
    check("anchor_basis tagged annualized", anchor_trim["anchor_basis"] == "annualized", str(anchor_trim))
    check("trimmed_examples has the outlier recipient",
          any("Mega Vendor" in ex for ex in anchor_trim["trimmed_examples"]), str(anchor_trim))
    check("existing anchor/suggested_bid keys unchanged (additive only)",
          anchor_trim["anchor"] is not None and anchor_trim["suggested_bid"] is not None,
          str(anchor_trim))

    # <3 survivors after trimming -> fallback
    tiny_comps = [
        {"award_id": "T1", "recipient": "A", "amount": 10000, "psc": "S208",
         "period_start": "2024-01-01", "period_end": "2024-12-31", "description": "x"},
        {"award_id": "T2", "recipient": "B", "amount": 500000, "psc": "S208",
         "period_start": "2024-01-01", "period_end": "2024-12-31", "description": "x"},
    ]
    anchor_fallback = compute_anchor_avg(tiny_comps, ctx_trim, top_n=5, detail=False)
    check("fewer than 3 survivors -> trimmed_fallback true",
          anchor_fallback.get("trimmed_fallback") is True, str(anchor_fallback))


def test_triage_autofill() -> None:
    print("triage auto-fill mapping (triage_service.autofill_triage):")
    from datetime import datetime, timezone
    from backend.services import triage_service
    NOW = datetime(2026, 7, 1, tzinfo=timezone.utc)
    basket = ["561730", "561210", "541611"]

    opp = {
        "notice_type": "Combined Synopsis/Solicitation",
        "set_aside": "Total Small Business",
        "naics": "561730",
        "place_of_performance": "Camp Pendleton, CA 92055",
        "response_deadline": "2026-07-20T17:00:00",  # 19 days out
    }
    # New-shape parse: booleans + red_flags
    parse_clean = {
        "what_it_is": "grounds maintenance", "red_flags": [],
        "bond_required_at_submission": False,
    }
    r = triage_service.autofill_triage(opp, parse_clean, {}, naics_basket=basket, now=NOW)
    s = r["set"]
    check("notice_type Combined -> pass", s.get("notice_type") is True)
    check("Total Small Business -> pass", s.get("set_aside") is True)
    check("NAICS in basket -> pass", s.get("naics_registered") is True)
    check("pop_ca removed — never auto-set", "pop_ca" not in s)
    check("deadline 19d -> pass", s.get("deadline_10d") is True)
    check("no bond -> no_bonding pass", s.get("no_bonding") is True)
    check("no CMMC flag -> no_cmmc pass", s.get("no_cmmc") is True)
    check("dollar_tier left unset (no numeric)", "dollar_tier" not in s)

    # Failing cases: RFI notice, HUBZone set-aside, NAICS off-list, non-CA, tight deadline
    opp_bad = {
        "notice_type": "Sources Sought",
        "set_aside": "HUBZone Set-Aside",
        "naics": "238990",
        "place_of_performance": "Fort Bragg, NC 28310",
        "response_deadline": "2026-07-05T17:00:00",  # 4 days out
    }
    parse_bond = {
        "bond_required_at_submission": True,
        "red_flags": [{"issue": "CMMC Level 2", "level": "disqualifying",
                       "why": "offeror must hold CMMC certification"}],
    }
    rb = triage_service.autofill_triage(opp_bad, parse_bond, {}, naics_basket=basket, now=NOW)
    sb = rb["set"]
    check("Sources Sought -> notice_type fail", sb.get("notice_type") is False)
    check("HUBZone -> set_aside fail", sb.get("set_aside") is False)
    check("NAICS off-list -> fail", sb.get("naics_registered") is False)
    check("PoP NC -> no pop_ca key (item removed; nationwide bidding)", "pop_ca" not in sb)
    check("deadline 4d -> fail", sb.get("deadline_10d") is False)
    check("bond required -> no_bonding fail", sb.get("no_bonding") is False)
    check("CMMC flag -> no_cmmc fail", sb.get("no_cmmc") is False)

    # Never overwrite a manual answer
    manual = {"notice_type": False, "no_bonding": True}
    rm = triage_service.autofill_triage(opp, parse_clean, manual, naics_basket=basket, now=NOW)
    check("manual notice_type NOT overwritten", "notice_type" not in rm["set"])
    check("manual notice_type in skipped_existing", "notice_type" in rm["skipped_existing"])
    check("manual no_bonding in skipped_existing", "no_bonding" in rm["skipped_existing"])
    check("still fills the untouched keys", rm["set"].get("set_aside") is True)

    # Old-shape parse: no boolean determinations, only red_flags + scope_summary
    old_parse = {
        "scope_summary": "mowing and edging 20 acres",
        "red_flags": [{"category": "Bonding", "detail": "performance bond due at award"}],
    }
    ro = triage_service.autofill_triage(opp, old_parse, {}, naics_basket=basket, now=NOW)
    check("old-shape bond red_flag -> no_bonding fail", ro["set"].get("no_bonding") is False)
    check("old-shape no CMMC flag -> no_cmmc pass", ro["set"].get("no_cmmc") is True)

    # naics_basket None -> naics_registered not decided
    rn = triage_service.autofill_triage(opp, parse_clean, {}, naics_basket=None, now=NOW)
    check("no basket -> naics_registered unset", "naics_registered" not in rn["set"])

    # No parse at all -> only opp-derived keys, no parse-derived keys
    rp = triage_service.autofill_triage(opp, None, {}, naics_basket=basket, now=NOW)
    check("no parse -> no no_bonding", "no_bonding" not in rp["set"])
    check("no parse -> no no_cmmc", "no_cmmc" not in rp["set"])
    check("no parse -> still has notice_type", rp["set"].get("notice_type") is True)

    # A stale stored pop_ca=false (pre-removal data) must not gate: TRIAGE_KEYS
    # no longer contains it, so the workup gate's failed-triage scan ignores it.
    check("pop_ca not in TRIAGE_KEYS (stale stored values ignored by gate)",
          "pop_ca" not in triage_service.TRIAGE_KEYS)


def test_workup_steps() -> None:
    print("workup pipeline step logic (workup_service):")
    from backend.services import workup_service
    # Fresh run initializes all steps pending
    steps = workup_service.init_steps()
    check("init has all pipeline steps", [s["name"] for s in steps] == list(workup_service.STEP_ORDER))
    check("init all pending", all(s["status"] == "pending" for s in steps))

    # first_pending: resume skips done/skipped, stops at first non-terminal
    s2 = workup_service.init_steps()
    s2[0]["status"] = "done"; s2[1]["status"] = "skipped"
    check("first_pending resumes past done+skipped",
          workup_service.first_pending_index(s2) == 2)
    for s in s2:
        s["status"] = "done"
    check("all done -> no pending", workup_service.first_pending_index(s2) is None)

    # An error step is a resume point (re-run retries it)
    s3 = workup_service.init_steps()
    s3[0]["status"] = "done"; s3[1]["status"] = "error"
    check("error step is the resume point", workup_service.first_pending_index(s3) == 1)

    # is_running / is_terminal helpers
    check("running detected", workup_service.is_running(
        {"steps": [{"name": "fetch_docs", "status": "running"}], "finished_at": None}))
    check("finished not running", not workup_service.is_running(
        {"steps": [{"name": "fetch_docs", "status": "done"}], "finished_at": "x"}))

    # gate summary
    check("gate reason formatted",
          "bond" in workup_service.summarize_gate(
              ["bond required"], []).lower())

    # Concurrent-claim fork guard: many simultaneous claims on separate
    # connections, exactly one may start a thread (the atomic UPDATE winner).
    import os as _os
    import tempfile as _tf
    import threading as _th
    from pathlib import Path as _P
    from backend import db as _dbmod
    fd, dbpath = _tf.mkstemp(suffix=".db"); _os.close(fd)
    try:
        c0 = _dbmod.init_db(_P(dbpath))
        c0.execute("INSERT INTO opportunities (notice_id,title) VALUES ('N1','t')"); c0.commit()
        workup_service.claim_or_get(c0, "N1", force=False)
        c0.execute("UPDATE workup_runs SET finished_at='x' WHERE notice_id='N1'"); c0.commit()
        c0.close()
        started, lock = [], _th.Lock()

        def _claim():
            c = _dbmod.get_conn(_P(dbpath))
            _run, s = workup_service.claim_or_get(c, "N1", force=False)
            with lock:
                started.append(s)
            c.close()
        threads = [_th.Thread(target=_claim) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        check("concurrent claim: exactly one thread starts", started.count(True) == 1,
              f"got {started.count(True)} winners")
    finally:
        _os.unlink(dbpath)


def test_dq_folder_purge() -> None:
    print("DQ cleanup removes the whole derived contracts folder:")
    import os as _os
    import shutil as _sh
    import tempfile as _tf
    from pathlib import Path as _P
    from backend import db as _dbmod
    from backend import dq_cleanup_job as _dq
    fd, dbpath = _tf.mkstemp(suffix=".db"); _os.close(fd)
    tmpdir = _P(_tf.mkdtemp())
    old_vault = _dq.CONTRACTS_DIR
    try:
        _dq.CONTRACTS_DIR = tmpdir
        c = _dbmod.init_db(_P(dbpath))
        nid = "aabbccdd11223344"
        c.execute("INSERT INTO opportunities (notice_id,title,stage,dq_at) "
                  "VALUES (?, 'Fence Job', 'dq', '2000-01-01T00:00:00+00:00')", (nid,))
        folder = tmpdir / "Fence-Job-aabbccdd"
        folder.mkdir()
        tracked = folder / "sow.pdf"; tracked.write_bytes(b"x" * 10)
        (folder / "00 - Contract Overview.md").write_text("untracked note")
        (folder / ".DS_Store").write_bytes(b"")
        c.execute("INSERT INTO contract_files (notice_id, filename, path, size_bytes, "
                  "kind, source, uploaded_at) VALUES (?, 'sow.pdf', ?, 10, "
                  "'attachment', 'sam', '2000-01-01')", (nid, str(tracked)))
        # A manually named folder (no -<id8> suffix) must never be matched.
        manual = tmpdir / "Fence Job (W12345)"
        manual.mkdir(); (manual / "notes.md").write_text("keep me")
        c.commit()

        dry = _dq.run_dq_cleanup(c, buffer_hours=24, dry_run=True)
        check("dry run counts the folder", dry["folders_deleted"] == 1)
        check("dry run deletes nothing", folder.exists())

        res = _dq.run_dq_cleanup(c, buffer_hours=24)
        check("cleaned the opp", res["cleaned"] == 1)
        check("folder removed incl. untracked files", not folder.exists())
        check("folders_deleted reported", res["folders_deleted"] == 1)
        check("manual folder untouched", (manual / "notes.md").exists())
        row = c.execute("SELECT stage FROM opportunities WHERE notice_id = ?", (nid,)).fetchone()
        check("stub row kept while deadline is live/NULL", row is not None and row["stage"] == "dq")

        # Stub purge: deadline long past -> row hard-deleted; future deadline,
        # recent dq, or bid history -> kept.
        c.execute("UPDATE opportunities SET response_deadline = '2000-06-01T15:00:00-04:00' "
                  "WHERE notice_id = ?", (nid,))
        c.execute("INSERT INTO opportunities (notice_id,title,stage,dq_at,response_deadline) "
                  "VALUES ('fresh111aaaa2222','Open Job','dq','2000-01-01T00:00:00+00:00','2999-01-01T00:00:00+00:00')")
        c.execute("INSERT INTO opportunities (notice_id,title,stage,dq_at,response_deadline) "
                  "VALUES ('recent22bbbb3333','Just DQd','dq',datetime('now'),'2000-01-01T00:00:00+00:00')")
        c.execute("INSERT INTO opportunities (notice_id,title,stage,dq_at,response_deadline) "
                  "VALUES ('bidhist33cccc444','Was Bid','dq','2000-01-01T00:00:00+00:00','2000-01-01T00:00:00+00:00')")
        c.execute("INSERT INTO bids (notice_id) VALUES ('bidhist33cccc444')")
        c.commit()
        res2 = _dq.run_dq_cleanup(c, buffer_hours=24)
        check("expired stub hard-deleted", res2["stubs_purged"] == 1 and c.execute(
            "SELECT 1 FROM opportunities WHERE notice_id = ?", (nid,)).fetchone() is None)
        check("future-deadline stub kept", c.execute(
            "SELECT 1 FROM opportunities WHERE notice_id = 'fresh111aaaa2222'").fetchone() is not None)
        check("recently-DQ'd stub kept (buffer)", c.execute(
            "SELECT 1 FROM opportunities WHERE notice_id = 'recent22bbbb3333'").fetchone() is not None)
        check("stub with bid history kept", c.execute(
            "SELECT 1 FROM opportunities WHERE notice_id = 'bidhist33cccc444'").fetchone() is not None)
        c.close()
    finally:
        _dq.CONTRACTS_DIR = old_vault
        _os.unlink(dbpath)
        _sh.rmtree(tmpdir, ignore_errors=True)


def test_contract_dir_override() -> None:
    print("contract_dir override routes files to the hand-named folder:")
    import os as _os
    import shutil as _sh
    import tempfile as _tf
    from pathlib import Path as _P
    from backend import db as _dbmod
    from backend import dq_cleanup_job as _dq
    import backend.main as _main
    fd, dbpath = _tf.mkstemp(suffix=".db"); _os.close(fd)
    tmpdir = _P(_tf.mkdtemp())
    old_vault_main, old_vault_dq = _main.CONTRACTS_DIR, _dq.CONTRACTS_DIR
    try:
        _main.CONTRACTS_DIR = tmpdir
        _dq.CONTRACTS_DIR = tmpdir
        c = _dbmod.init_db(_P(dbpath))
        nid = "deadbeef00001111"
        human = tmpdir / "Sample AFB - Tree Removal (FA999926Q0001)"
        human.mkdir()
        c.execute("INSERT INTO opportunities (notice_id,title,stage,contract_dir) "
                  "VALUES (?, 'Sample AFB Tree Removal', 'new', ?)", (nid, str(human)))
        c.commit()
        check("override returned", _main._contract_dir(c, nid) == human)
        check("no slug folder created", not any(
            p.name.endswith("-deadbeef") for p in tmpdir.iterdir() if p.is_dir()))
        # Override pointing at a missing folder falls back to derived slug
        c.execute("UPDATE opportunities SET contract_dir = ? WHERE notice_id = ?",
                  (str(tmpdir / "does-not-exist"), nid))
        c.commit()
        d2 = _main._contract_dir(c, nid)
        check("missing override falls back to derived slug",
              d2.name.endswith("-deadbeef") and d2.parent == tmpdir)
        c.execute("UPDATE opportunities SET contract_dir = NULL WHERE notice_id = ?", (nid,))
        c.commit()
        check("no override behaves as before",
              _main._contract_dir(c, nid).name.endswith("-deadbeef"))
        # DQ cleanup must never rmtree an override folder, even when its name
        # happens to match the derived *-<id8> pattern.
        nid2 = "cafef00d22223333"
        slugish = tmpdir / "Hand-Made-Package-cafef00d"
        slugish.mkdir(); (slugish / "notes.md").write_text("keep")
        c.execute("INSERT INTO opportunities (notice_id,title,stage,dq_at,contract_dir) "
                  "VALUES (?, 'Hand Made Package', 'dq', '2000-01-01T00:00:00+00:00', ?)",
                  (nid2, str(slugish)))
        c.commit()
        res = _dq.run_dq_cleanup(c, buffer_hours=24)
        check("override folder survives DQ cleanup", (slugish / "notes.md").exists())
        check("DQ row still cleaned", res["cleaned"] == 1)
        c.close()
    finally:
        _main.CONTRACTS_DIR = old_vault_main
        _dq.CONTRACTS_DIR = old_vault_dq
        _os.unlink(dbpath)
        _sh.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    test_raw_json_parsing()
    test_tier_detection()
    test_flags()
    test_instrument()
    test_comps_ranking()
    test_pricing()
    test_resource_links()
    test_amendment()
    test_award_detection()
    test_bid_timers()
    test_fit_scoring()
    test_sow_flags()
    test_sub_finder()
    test_parse_driven_comps()
    test_comps_sizing_v2()
    test_triage_autofill()
    test_workup_steps()
    test_dq_folder_purge()
    test_contract_dir_override()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
