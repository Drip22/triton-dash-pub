"""Triton Platform API — Phase 1.

Single-user local tool: no auth, FastAPI + SQLite, port 8200.
Run: uvicorn backend.main:app --port 8200 (from the triton-platform dir).
"""
from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from backend.db import APP_DIR, get_setting, init_db, set_setting
from backend.services import (amendment_service, award_service,
                              bid_timer_service, comps_service, entity_service,
                              fit_service, market_service, notify_service,
                              pricing, sam_service, sow_service)
from backend.services import places_service, preview_service, sub_finder_service, task_service
from backend.services import triage_service

from backend.dq_cleanup_job import CONTRACTS_DIR

load_dotenv(APP_DIR / ".env")

CONFIG_PATH = APP_DIR / "backend" / "config.yaml"
STAGES = ["new", "triage", "bid", "drafting", "submitted", "won", "lost", "dq"]
ACTIVE_STAGES = ("triage", "bid", "drafting")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: launch the daily Award Watch scheduler (defined below; resolved at
    # runtime). Shutdown: stop it. Replaces the deprecated @app.on_event hooks.
    _start_scheduler()
    try:
        yield
    finally:
        _stop_scheduler()


app = FastAPI(title="Triton Platform", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def conn():
    return init_db()


def parse_iso(dt_str: str | None) -> datetime | None:
    if not dt_str:
        return None
    try:
        dt = datetime.fromisoformat(dt_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def opp_dict(row) -> dict:
    d = dict(row)
    d["flags"] = json.loads(d.pop("flags_json") or "{}")
    d["site_visit"] = json.loads(d.pop("site_visit_json", None) or "{}")
    d.pop("raw_json", None)
    d.pop("description", None)  # heavy; workspace endpoint returns it
    d.pop("notice_body_raw", None)  # heavy; not needed client-side
    return d


AUTO_DQ_REASON = "Auto-DQ: response deadline passed (untouched)"


def auto_dq_expired(db) -> int:
    """Move untouched 'new' opportunities past their response deadline to DQ.
    Only touches stage='new' — anything you've already triaged is left alone.
    Skips opps that were already DQ'd once (dq_reason set), so a contract you
    manually restore from DQ back to 'new' won't get instantly re-DQ'd.
    Returns the number moved. Caller commits."""
    now = datetime.now(timezone.utc)
    moved = 0
    rows = db.execute(
        "SELECT notice_id, response_deadline FROM opportunities "
        "WHERE stage = 'new' AND response_deadline IS NOT NULL "
        "AND (dq_reason IS NULL OR dq_reason = '')"
    ).fetchall()
    for r in rows:
        dl = parse_iso(r["response_deadline"])
        if dl and dl < now:
            db.execute(
                "UPDATE opportunities SET stage = 'dq', dq_reason = ?, dq_at = ?, "
                "dq_cleaned_at = NULL WHERE notice_id = ?",
                (AUTO_DQ_REASON, now.isoformat(), r["notice_id"]),
            )
            moved += 1
    if moved:
        db.commit()
    return moved


# ---------- Dashboard ----------

@app.get("/api/dashboard")
def dashboard():
    db = conn()
    try:
        auto_dq_expired(db)
        stage_counts = {s: 0 for s in STAGES}
        for row in db.execute("SELECT stage, COUNT(*) n FROM opportunities GROUP BY stage"):
            stage_counts[row["stage"]] = row["n"]

        now = datetime.now(timezone.utc)
        horizon = now + timedelta(days=14)
        deadlines = []
        for row in db.execute(
            "SELECT notice_id, title, agency, response_deadline, stage FROM opportunities "
            "WHERE response_deadline IS NOT NULL AND stage NOT IN ('won','lost','dq','submitted')"
        ):
            dl = parse_iso(row["response_deadline"])
            if dl and now <= dl <= horizon:
                deadlines.append({
                    "notice_id": row["notice_id"],
                    "title": row["title"],
                    "agency": row["agency"],
                    "deadline": row["response_deadline"],
                    "stage": row["stage"],
                    "days_left": (dl - now).days,
                })
        deadlines.sort(key=lambda d: d["deadline"])

        subs_by_status = {}
        for row in db.execute("SELECT status, COUNT(*) n FROM subs GROUP BY status"):
            subs_by_status[row["status"]] = row["n"]

        # Award Watch + expiry alerts on submitted bids
        award_alerts: list[dict] = []
        expiry_alerts: list[dict] = []
        for o in db.execute("SELECT * FROM opportunities WHERE stage = 'submitted'").fetchall():
            bid = db.execute("SELECT * FROM bids WHERE notice_id = ?", (o["notice_id"],)).fetchone()
            row = _bid_list_row(o, bid, now)
            if row["award_detected"]:
                award_alerts.append({
                    "notice_id": row["notice_id"], "title": row["title"],
                    "agency": row["agency"], "award": row["award"],
                })
            warn_timers = [t for t in row["timers"] if t["status"] in ("warn", "expired")]
            if warn_timers or row["outstanding_status"] == "stale":
                expiry_alerts.append({
                    "notice_id": row["notice_id"], "title": row["title"],
                    "agency": row["agency"], "timers": warn_timers,
                    "days_outstanding": row["days_outstanding"],
                    "outstanding_status": row["outstanding_status"],
                    "worst_status": row["worst_status"],
                })

        return {
            "stage_counts": stage_counts,
            "upcoming_deadlines": deadlines,
            "subs_by_status": subs_by_status,
            "last_scan_at": get_setting(db, "last_scan_at"),
            "award_alerts": award_alerts,
            "expiry_alerts": expiry_alerts,
            "last_award_check_at": get_setting(db, "last_award_check_at"),
        }
    finally:
        db.close()


# ---------- Opportunities ----------

def _attach_fit(db, opps: list[dict]) -> None:
    """Annotate each opp dict with a composite fit score (in place).
    Loads the sub roster, active set-aside, and market-supply cache once.
    Lazily tops up a few missing market-supply pairs per call (self-warming;
    USAspending is free/no-quota) so readiness scores even with a thin roster."""
    subs_by_naics: dict[str, list[dict]] = {}
    for s in db.execute("SELECT naics, location, state, status FROM subs").fetchall():
        for code in (s["naics"] or "").split(","):
            code = code.strip()
            if code:
                subs_by_naics.setdefault(code, []).append(dict(s))
    cfg = _load_scan_config(db)

    # market-supply: load cache, lazily refresh up to a few uncached pairs
    pairs = []
    for o in opps:
        naics = (o.get("naics") or "").strip()
        st = comps_service.parse_state_from_pop(o.get("place_of_performance"))
        if naics and st:
            pairs.append((naics, st))
    try:
        market_service.refresh_pairs(db, pairs, cap=6)
    except Exception:  # noqa: BLE001 — never let a market fetch break the list
        pass
    supply = market_service.load_cache(db)

    for o in opps:
        state = comps_service.parse_state_from_pop(o.get("place_of_performance"))
        ms = supply.get(((o.get("naics") or "").strip(), state or ""))
        fit = fit_service.score_fit(o, subs_by_naics.get((o.get("naics") or "").strip(), []),
                                    state, cfg.set_aside, market_supply=ms)
        o["fit_score"] = fit["score"]
        o["fit_grade"] = fit["grade"]
        o["fit_reasons"] = fit["reasons"]


def _attach_docs_status(db, opps: list[dict]) -> None:
    """Annotate each opp dict with has_files/parsed (in place). Two grouped
    queries over the whole table rather than a per-row lookup — the list can
    be 250+ opps."""
    files_notice_ids = {
        r["notice_id"] for r in db.execute(
            "SELECT notice_id FROM contract_files GROUP BY notice_id"
        ).fetchall()
    }
    parsed_notice_ids = {
        r["notice_id"] for r in db.execute(
            "SELECT notice_id FROM sow_parses GROUP BY notice_id"
        ).fetchall()
    }
    for o in opps:
        o["has_files"] = o["notice_id"] in files_notice_ids
        o["parsed"] = o["notice_id"] in parsed_notice_ids


@app.get("/api/opportunities")
def list_opportunities(stage: str | None = None):
    db = conn()
    try:
        auto_dq_expired(db)
        if stage:
            rows = db.execute(
                "SELECT * FROM opportunities WHERE stage = ? ORDER BY response_deadline", (stage,)
            ).fetchall()
        else:
            rows = db.execute("SELECT * FROM opportunities ORDER BY response_deadline").fetchall()
        opps = [opp_dict(r) for r in rows]
        _attach_fit(db, opps)
        _attach_docs_status(db, opps)
        return opps
    finally:
        db.close()


class OppCreate(BaseModel):
    title: str
    agency: str | None = None
    naics: str | None = None
    set_aside: str | None = None
    notice_type: str | None = None
    response_deadline: str | None = None  # ISO date or datetime
    place_of_performance: str | None = None
    sam_url: str | None = None
    description: str | None = None


@app.post("/api/opportunities")
def create_opportunity(body: OppCreate):
    """Manually add an opportunity (found outside the scanner: eBuy, Unison,
    a CO email, word of mouth). Lands in `triage` since adding it by hand
    already implies interest. notice_id is synthetic and prefixed `manual-`
    so it can never collide with a SAM notice id on a later scan."""
    if not body.title.strip():
        raise HTTPException(400, "title is required")
    notice_id = "manual-" + uuid.uuid4().hex[:10]
    now = datetime.now(timezone.utc).isoformat()
    deadline = body.response_deadline or None
    if deadline and len(deadline) == 10:  # bare date → end of business day
        deadline = f"{deadline}T17:00:00-07:00"
    db = conn()
    try:
        db.execute(
            "INSERT INTO opportunities (notice_id, title, agency, naics, set_aside, "
            "notice_type, posted_date, response_deadline, place_of_performance, sam_url, "
            "description, tier, instrument_type, stage, first_seen, last_seen, flags_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                notice_id, body.title.strip(), body.agency, body.naics, body.set_aside,
                body.notice_type, now[:10], deadline, body.place_of_performance,
                body.sam_url, body.description, "unknown", "unknown", "triage",
                now, now, json.dumps({"manual": True}),
            ),
        )
        db.commit()
        row = db.execute("SELECT * FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
        return opp_dict(row)
    finally:
        db.close()


class OppPatch(BaseModel):
    stage: str | None = None
    dq_reason: str | None = None
    tier: str | None = None
    flags: dict[str, bool] | None = None  # overrides, merged into flags_json
    solicitation_number: str | None = None  # used by Award Watch to poll SAM
    starred: bool | None = None  # pinned to top of its pipeline column
    contract_dir: str | None = None  # folder override; "" clears back to derived slug


@app.patch("/api/opportunities/{notice_id}")
def patch_opportunity(notice_id: str, patch: OppPatch):
    db = conn()
    try:
        row = db.execute("SELECT * FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
        if not row:
            raise HTTPException(404, "opportunity not found")
        if patch.stage is not None:
            if patch.stage not in STAGES:
                raise HTTPException(400, f"invalid stage; must be one of {STAGES}")
            db.execute("UPDATE opportunities SET stage = ? WHERE notice_id = ?",
                       (patch.stage, notice_id))
            # Track DQ entry/exit for the retention sweep. Entering DQ starts the
            # 24h clock; leaving DQ (manual restore) cancels any pending cleanup.
            if patch.stage == "dq" and row["stage"] != "dq":
                db.execute("UPDATE opportunities SET dq_at = ?, dq_cleaned_at = NULL "
                           "WHERE notice_id = ?",
                           (datetime.now(timezone.utc).isoformat(), notice_id))
            elif patch.stage != "dq" and row["stage"] == "dq":
                db.execute("UPDATE opportunities SET dq_at = NULL, dq_cleaned_at = NULL "
                           "WHERE notice_id = ?", (notice_id,))
        if patch.dq_reason is not None:
            db.execute("UPDATE opportunities SET dq_reason = ? WHERE notice_id = ?",
                       (patch.dq_reason, notice_id))
        if patch.tier is not None:
            if patch.tier not in ("tier1", "tier2", "unknown"):
                raise HTTPException(400, "tier must be tier1/tier2/unknown")
            db.execute("UPDATE opportunities SET tier = ? WHERE notice_id = ?",
                       (patch.tier, notice_id))
        if patch.flags is not None:
            flags = json.loads(row["flags_json"] or "{}")
            flags.update(patch.flags)
            db.execute("UPDATE opportunities SET flags_json = ? WHERE notice_id = ?",
                       (json.dumps(flags), notice_id))
        if patch.solicitation_number is not None:
            db.execute("UPDATE opportunities SET solicitation_number = ? WHERE notice_id = ?",
                       (patch.solicitation_number.strip() or None, notice_id))
        if patch.starred is not None:
            db.execute("UPDATE opportunities SET starred = ? WHERE notice_id = ?",
                       (1 if patch.starred else 0, notice_id))
        if patch.contract_dir is not None:
            cd = patch.contract_dir.strip()
            if cd:
                p = Path(cd)
                if not p.is_absolute() or not p.is_dir():
                    raise HTTPException(400, "contract_dir must be an existing absolute folder path")
                db.execute("UPDATE opportunities SET contract_dir = ? WHERE notice_id = ?",
                           (str(p), notice_id))
            else:
                db.execute("UPDATE opportunities SET contract_dir = NULL WHERE notice_id = ?",
                           (notice_id,))
        db.commit()
        updated = db.execute("SELECT * FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
        return opp_dict(updated)
    finally:
        db.close()


# ---------- Scan ----------

def _load_scan_config(db) -> sam_service.ScanConfig:
    """Stored filters win; config.yaml is the seed/default."""
    stored = get_setting(db, "scan_config")
    if stored:
        return sam_service.ScanConfig.from_dict(json.loads(stored))
    return sam_service.ScanConfig.load(CONFIG_PATH)


@app.get("/api/scan-config")
def get_scan_config():
    db = conn()
    try:
        cfg = _load_scan_config(db)
        return {**cfg.to_dict(), "estimated_calls": cfg.estimated_calls()}
    finally:
        db.close()


class ScanConfigBody(BaseModel):
    naics_codes: list[str]
    set_aside: str = ""
    states: list[str] = []
    posted_days_back: int = 14
    notice_types: list[str] = ["o", "k"]
    min_response_days: int = 10
    min_award: float | None = None
    max_award: float | None = None
    include_keywords: list[str] = []
    exclude_keywords: list[str] = []
    agency_contains: str = ""


def _validate_config(body: ScanConfigBody) -> sam_service.ScanConfig:
    if not body.naics_codes:
        raise HTTPException(400, "at least one NAICS code required")
    if not body.notice_types:
        raise HTTPException(400, "at least one notice type required")
    if any(not re.fullmatch(r"\d{6}", n) for n in body.naics_codes):
        raise HTTPException(400, "NAICS codes must be 6 digits")
    return sam_service.ScanConfig.from_dict(body.model_dump())


@app.put("/api/scan-config")
def put_scan_config(body: ScanConfigBody):
    cfg = _validate_config(body)
    db = conn()
    try:
        set_setting(db, "scan_config", json.dumps(cfg.to_dict()))
        # manual apply diverges from any active preset
        set_setting(db, "active_search_id", "")
        db.commit()
        return {**cfg.to_dict(), "estimated_calls": cfg.estimated_calls()}
    finally:
        db.close()


# ---------- Saved searches ----------

def _search_row(row) -> dict:
    cfg = sam_service.ScanConfig.from_dict(json.loads(row["config_json"]))
    return {
        "id": row["id"],
        "name": row["name"],
        "config": cfg.to_dict(),
        "estimated_calls": cfg.estimated_calls(),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@app.get("/api/saved-searches")
def list_saved_searches():
    db = conn()
    try:
        rows = db.execute("SELECT * FROM saved_searches ORDER BY name").fetchall()
        active = get_setting(db, "active_search_id")
        return {"searches": [_search_row(r) for r in rows],
                "active_id": int(active) if active else None}
    finally:
        db.close()


class SavedSearchCreate(BaseModel):
    name: str
    config: ScanConfigBody


class SavedSearchUpdate(BaseModel):
    name: str | None = None
    config: ScanConfigBody | None = None


@app.post("/api/saved-searches")
def create_saved_search(body: SavedSearchCreate):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "name is required")
    cfg = _validate_config(body.config)
    now = datetime.now(timezone.utc).isoformat()
    db = conn()
    try:
        exists = db.execute("SELECT 1 FROM saved_searches WHERE name = ?", (name,)).fetchone()
        if exists:
            raise HTTPException(409, f"a saved search named “{name}” already exists")
        cur = db.execute(
            "INSERT INTO saved_searches (name, config_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (name, json.dumps(cfg.to_dict()), now, now),
        )
        db.commit()
        return _search_row(db.execute("SELECT * FROM saved_searches WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        db.close()


@app.put("/api/saved-searches/{search_id}")
def update_saved_search(search_id: int, body: SavedSearchUpdate):
    db = conn()
    try:
        row = db.execute("SELECT * FROM saved_searches WHERE id = ?", (search_id,)).fetchone()
        if not row:
            raise HTTPException(404, "saved search not found")
        now = datetime.now(timezone.utc).isoformat()
        if body.name is not None and body.name.strip():
            dup = db.execute("SELECT 1 FROM saved_searches WHERE name = ? AND id != ?",
                             (body.name.strip(), search_id)).fetchone()
            if dup:
                raise HTTPException(409, f"a saved search named “{body.name.strip()}” already exists")
            db.execute("UPDATE saved_searches SET name = ?, updated_at = ? WHERE id = ?",
                       (body.name.strip(), now, search_id))
        if body.config is not None:
            cfg = _validate_config(body.config)
            db.execute("UPDATE saved_searches SET config_json = ?, updated_at = ? WHERE id = ?",
                       (json.dumps(cfg.to_dict()), now, search_id))
            # if this is the active search, keep the working config in sync
            if get_setting(db, "active_search_id") == str(search_id):
                set_setting(db, "scan_config", json.dumps(cfg.to_dict()))
        db.commit()
        return _search_row(db.execute("SELECT * FROM saved_searches WHERE id = ?", (search_id,)).fetchone())
    finally:
        db.close()


@app.delete("/api/saved-searches/{search_id}")
def delete_saved_search(search_id: int):
    db = conn()
    try:
        row = db.execute("SELECT 1 FROM saved_searches WHERE id = ?", (search_id,)).fetchone()
        if not row:
            raise HTTPException(404, "saved search not found")
        db.execute("DELETE FROM saved_searches WHERE id = ?", (search_id,))
        if get_setting(db, "active_search_id") == str(search_id):
            set_setting(db, "active_search_id", "")
        db.commit()
        return {"deleted": search_id}
    finally:
        db.close()


@app.post("/api/saved-searches/{search_id}/activate")
def activate_saved_search(search_id: int):
    """Load a saved search into the working config so the next scan uses it."""
    db = conn()
    try:
        row = db.execute("SELECT * FROM saved_searches WHERE id = ?", (search_id,)).fetchone()
        if not row:
            raise HTTPException(404, "saved search not found")
        cfg = sam_service.ScanConfig.from_dict(json.loads(row["config_json"]))
        set_setting(db, "scan_config", json.dumps(cfg.to_dict()))
        set_setting(db, "active_search_id", str(search_id))
        db.commit()
        return {**cfg.to_dict(), "estimated_calls": cfg.estimated_calls(), "active_id": search_id}
    finally:
        db.close()


def perform_scan(db, cfg: sam_service.ScanConfig, api_key: str) -> dict:
    """Run one scan pass against `cfg` and persist results. Pure of HTTP concerns
    so both the /api/scan endpoint and the cron job (backend.scan_job) can call it.
    Raises sam_service.RateLimitExceeded / SamApiError on API failure."""
    opps, api_calls, warnings = sam_service.fetch_all(api_key, cfg)
    fetched_total = len(opps)
    # Apply filters BEFORE insertion — filtered-out opps never enter the pipeline
    opps = [o for o in opps if sam_service.passes_filters(o, cfg)]
    filtered_out = fetched_total - len(opps)
    now = datetime.now(timezone.utc).isoformat()
    new_ids: list[str] = []
    for opp in opps:
        nid = opp.get("noticeId")
        if not nid:
            continue
        exists = db.execute(
            "SELECT 1 FROM opportunities WHERE notice_id = ?", (nid,)
        ).fetchone()
        row = sam_service.opp_to_row(opp)
        if exists:
            # Backfill solicitation_number on re-seen rows that lack one (older
            # scans / action_pull imports didn't capture it) — never clobber a set value.
            db.execute(
                "UPDATE opportunities SET last_seen = ?, raw_json = ?, "
                "solicitation_number = COALESCE(solicitation_number, ?) WHERE notice_id = ?",
                (now, row["raw_json"], row["solicitation_number"], nid),
            )
        else:
            db.execute(
                "INSERT INTO opportunities (notice_id, title, agency, naics, psc, "
                "set_aside, notice_type, posted_date, response_deadline, "
                "place_of_performance, sam_url, solicitation_number, raw_json, "
                "first_seen, last_seen, stage) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'new')",
                (
                    row["notice_id"], row["title"], row["agency"], row["naics"],
                    row["psc"], row["set_aside"], row["notice_type"],
                    row["posted_date"], row["response_deadline"],
                    row["place_of_performance"], row["sam_url"],
                    row["solicitation_number"], row["raw_json"],
                    now, now,
                ),
            )
            new_ids.append(nid)
    db.commit()

    # Tier-classify + flag-detect only new survivors (quota discipline:
    # each description fetch burns 1 API call)
    classified = 0
    survivors = [o for o in opps if o.get("noticeId") in set(new_ids)
                 and sam_service.passes_filters(o, cfg)]
    for opp in survivors:
        nid = opp["noticeId"]
        try:
            desc = sam_service.fetch_notice_description(api_key, nid)
            api_calls += 1
        except sam_service.RateLimitExceeded as e:
            warnings.append(f"Quota exhausted during tier classification: {e}")
            break
        c = sam_service.classify_opportunity(opp, desc)
        sv = sam_service.extract_site_visit(f"{opp.get('title') or ''} {desc}")
        db.execute(
            "UPDATE opportunities SET description = ?, notice_body_raw = ?, tier = ?, "
            "instrument_type = ?, flags_json = ?, site_visit_json = ? WHERE notice_id = ?",
            (desc, desc, c["tier"], c["instrument_type"], json.dumps(c["flags"]),
             json.dumps(sv), nid),
        )
        classified += 1
    # Anything new but unclassified still gets instrument/flags from title alone
    for opp in opps:
        nid = opp.get("noticeId")
        if nid in set(new_ids) and nid not in {s["noticeId"] for s in survivors[:classified]}:
            c = sam_service.classify_opportunity(opp, "")
            db.execute(
                "UPDATE opportunities SET instrument_type = ?, flags_json = ? "
                "WHERE notice_id = ? AND description IS NULL",
                (c["instrument_type"], json.dumps(c["flags"]), nid),
            )
    db.commit()
    set_setting(db, "last_scan_at", now)

    return {
        "fetched": fetched_total,
        "filtered_out": filtered_out,
        "new": len(new_ids),
        "classified": classified,
        "api_calls_used": api_calls,
        "warnings": warnings,
    }


@app.post("/api/scan")
def run_scan():
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key or api_key == "your_api_key_here":
        raise HTTPException(500, "SAM_API_KEY not configured in .env")
    db = conn()
    try:
        cfg = _load_scan_config(db)
        return perform_scan(db, cfg, api_key)
    except sam_service.RateLimitExceeded as e:
        raise HTTPException(429, str(e))
    except sam_service.SamApiError as e:
        raise HTTPException(502, str(e))
    finally:
        db.close()


def backfill_descriptions_core(db, api_key: str, limit: int = 200) -> dict:
    """Fetch+classify missing descriptions against an open db conn. Pure of HTTP
    concerns so the /api endpoint and the cron job (backend.scan_job) share it.
    Resumable: stops cleanly on 429, skips opps already done."""
    # Only fetch opps we've never pulled a description for. (Was "< 50 chars",
    # which re-fetched genuinely-short descriptions on every run — wasted quota.)
    rows = db.execute(
        "SELECT notice_id, title, notice_type, raw_json FROM opportunities "
        "WHERE description IS NULL "
        "AND notice_id NOT LIKE 'manual-%' ORDER BY response_deadline LIMIT ?",
        (limit,),
    ).fetchall()
    pending = len(rows)
    done = 0
    api_calls = 0
    quota_hit = False
    for r in rows:
        try:
            desc = sam_service.fetch_notice_description(api_key, r["notice_id"])
            api_calls += 1
        except sam_service.RateLimitExceeded:
            quota_hit = True
            break
        except Exception:  # noqa: BLE001 — one bad notice must not kill the batch
            continue
        if not desc:
            continue
        try:
            opp = json.loads(r["raw_json"]) if r["raw_json"] else {"title": r["title"], "type": r["notice_type"]}
            c = sam_service.classify_opportunity(opp, desc)
            sv = sam_service.extract_site_visit(f"{opp.get('title') or r['title'] or ''} {desc}")
            db.execute(
                "UPDATE opportunities SET description = ?, notice_body_raw = ?, tier = ?, "
                "instrument_type = ?, flags_json = ?, site_visit_json = ? WHERE notice_id = ?",
                (desc, desc, c["tier"], c["instrument_type"], json.dumps(c["flags"]),
                 json.dumps(sv), r["notice_id"]),
            )
            done += 1
        except Exception:  # noqa: BLE001
            continue
    db.commit()
    return {"classified": done, "pending_before": pending,
            "remaining": pending - done, "api_calls_used": api_calls,
            "quota_hit": quota_hit}


@app.post("/api/opportunities/backfill-descriptions")
def backfill_descriptions(limit: int = 200):
    """Fetch the SAM notice description for opportunities that don't have one,
    and (re)classify tier + instrument + flags from it. This is what makes
    tier/flags populate automatically across the whole board — they're regex
    on the description, which the scan only fetches for a few survivors due to
    quota. Resumable: stops cleanly on 429, skips opps already done."""
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key or api_key == "your_api_key_here":
        raise HTTPException(500, "SAM_API_KEY not configured in .env")
    db = conn()
    try:
        return backfill_descriptions_core(db, api_key, limit)
    finally:
        db.close()


# ---------- SOW auto-enrich (scan-time PWS parse → authoritative flags) ----------

# Cap on how many in-scope opps the daily scan downloads + Claude-parses per run.
# Each opp burns ~1-4 SAM calls (doc downloads) + 1 Claude call; 12 keeps a scan
# well under the 1,000/day SAM quota while covering the freshest survivors.
SOW_ENRICH_CAP = 12


def _download_docs_for_scan(db, notice_id: str, api_key: str) -> dict:
    """Lean SAM-attachment downloader for SOW-enrich (mirrors /fetch-sam-docs but
    takes an open db and never raises HTTP). Burns 1 SAM call per file (+1 if it
    must recover resourceLinks by solnum). Stops on 429."""
    opp = db.execute("SELECT raw_json FROM opportunities WHERE notice_id = ?",
                     (notice_id,)).fetchone()
    raw = json.loads(opp["raw_json"]) if opp and opp["raw_json"] else {}
    links = sam_service.extract_resource_links(raw)
    api_calls = 0
    if not links:
        solnum = raw.get("solicitationNumber") or raw.get("sol")
        if solnum:
            try:
                records = sam_service.fetch_by_solnum(api_key, str(solnum))
                api_calls += 1
            except sam_service.RateLimitExceeded:
                return {"downloaded": 0, "api_calls": api_calls, "quota_hit": True}
            except sam_service.SamApiError:
                records = []
            match = next((x for x in records if x.get("noticeId") == notice_id), None)
            if match is None and records:
                match = max(records, key=lambda x: str(x.get("postedDate") or ""))
            if match:
                links = sam_service.extract_resource_links(match)
                db.execute("UPDATE opportunities SET raw_json = ? WHERE notice_id = ?",
                           (json.dumps(match), notice_id))
                db.commit()
    already = {r["source_url"] for r in db.execute(
        "SELECT source_url FROM contract_files WHERE notice_id = ? AND source_url IS NOT NULL",
        (notice_id,)).fetchall()}
    todo = [u for u in links if u not in already]
    folder = _contract_dir(db, notice_id)
    downloaded = 0
    quota_hit = False
    now = datetime.now(timezone.utc).isoformat()
    for url in todo:
        try:
            dest, size = sam_service.download_resource(api_key, url, folder)
            api_calls += 1
        except sam_service.RateLimitExceeded:
            quota_hit = True
            break
        except sam_service.SamApiError:
            continue
        kind = ("sow" if re.search(r"sow|scope|statement|pws|performance\s*work",
                                   dest.name, re.IGNORECASE) else "attachment")
        db.execute(
            "INSERT INTO contract_files (notice_id, filename, path, size_bytes, kind, "
            "source, source_url, uploaded_at) VALUES (?,?,?,?,?,?,?,?)",
            (notice_id, dest.name, str(dest), size, kind, "sam", url, now))
        downloaded += 1
    db.commit()
    return {"downloaded": downloaded, "api_calls": api_calls, "quota_hit": quota_hit}


def merge_doc_sitevisit(db, notice_id: str, parse: dict) -> dict:
    """Fold a doc parse's findings into the opportunity: merge authoritative flags,
    and populate site_visit_json from the docs ONLY when the notice-level record
    didn't already find one (a SAM-notice site visit wins over a docs-inferred one).
    Returns the doc flags so the caller can use them (e.g. DQ counting). Caller commits."""
    row = db.execute("SELECT flags_json, site_visit_json FROM opportunities WHERE notice_id = ?",
                     (notice_id,)).fetchone()
    doc_flags = sow_service.sow_parse_to_flags(parse)
    if not row:
        return doc_flags
    flags = json.loads(row["flags_json"] or "{}")
    flags.update(doc_flags)
    sv_json = row["site_visit_json"] or "{}"
    if json.loads(sv_json).get("status") != "found":
        doc_sv = sow_service.sitevisit_from_parse(parse)
        if doc_sv:
            sv_json = json.dumps(doc_sv)
    db.execute("UPDATE opportunities SET flags_json = ?, site_visit_json = ? WHERE notice_id = ?",
               (json.dumps(flags), sv_json, notice_id))
    return doc_flags


def sow_enrich_core(db, api_key: str, cap: int = SOW_ENRICH_CAP) -> dict:
    """For the freshest in-scope opps without a SOW parse yet: download their SAM
    docs, Claude-parse the PWS, and merge the authoritative flags into flags_json.

    Fail-safe — any per-opp error is counted and skipped, never raised, so this
    can never break the daily scan. Only sets flags/grade; it NEVER moves an
    opp's stage. Stops cleanly when SAM quota is hit. If Anthropic creds aren't
    resolvable in this runtime (env key OR `ant auth login` OAuth profile), the
    first parse's auth error stops the pass (so it wastes at most one opp's
    downloads) and the result is marked skipped."""
    cfg = _load_scan_config(db)
    basket = set(cfg.naics_codes)
    rows = db.execute(
        "SELECT o.notice_id, o.title, o.agency, o.naics, o.place_of_performance, o.set_aside "
        "FROM opportunities o LEFT JOIN sow_parses s ON s.notice_id = o.notice_id "
        "WHERE o.stage IN ('new', 'triage') AND s.notice_id IS NULL "
        "AND o.notice_id NOT LIKE 'manual-%' "
        "ORDER BY o.response_deadline LIMIT ?",
        (cap * 4,),
    ).fetchall()
    targets = [r for r in rows if (r["naics"] or "").strip() in basket][:cap]
    enriched = flagged = sam_calls = errors = 0
    auth_failed = False
    for r in targets:
        nid = r["notice_id"]
        try:
            dl = _download_docs_for_scan(db, nid, api_key)
            sam_calls += dl["api_calls"]
            if dl["quota_hit"]:
                break
            files = db.execute(
                "SELECT path FROM contract_files WHERE notice_id = ?", (nid,)).fetchall()
            paths = [Path(f["path"]) for f in files
                     if Path(f["path"]).exists()
                     and Path(f["path"]).suffix.lower() in (".pdf", ".docx", ".txt")]
            if not paths:
                continue
            ctx = {k: r[k] for k in ("title", "agency", "naics", "place_of_performance", "set_aside")}
            parse = sow_service.parse_sow(paths, None, ctx)
            now = datetime.now(timezone.utc).isoformat()
            db.execute(
                "INSERT INTO sow_parses (notice_id, result_json, source_file, parsed_at) "
                "VALUES (?,?,?,?) ON CONFLICT(notice_id) DO UPDATE SET "
                "result_json = excluded.result_json, source_file = excluded.source_file, "
                "parsed_at = excluded.parsed_at",
                (nid, json.dumps(parse), ", ".join(p.name for p in paths), now))
            new_flags = merge_doc_sitevisit(db, nid, parse)
            db.commit()
            enriched += 1
            if any(new_flags.get(k) for k in
                   ("bonding_required", "past_perf_min", "prime_license", "monthly_prime_qc")):
                flagged += 1
        except sam_service.RateLimitExceeded:
            break
        except Exception as e:  # noqa: BLE001 — one bad opp must never break the scan
            # Anthropic creds not resolvable here → stop (don't waste SAM
            # downloads on every remaining opp); any other error skips one opp.
            name = type(e).__name__
            if "Authentication" in name or "PermissionDenied" in name:
                auth_failed = True
                break
            errors += 1
            continue
    out = {"enriched": enriched, "flagged_dq": flagged, "sam_calls": sam_calls,
           "errors": errors, "targeted": len(targets)}
    if auth_failed:
        out["skipped"] = "anthropic auth unavailable in this runtime"
    return out


@app.post("/api/opportunities/sow-enrich")
def sow_enrich(cap: int = SOW_ENRICH_CAP):
    """Manually run the scan's SOW-enrich pass: download + Claude-parse the PWS
    for in-scope un-parsed opps and merge authoritative flags. Same logic the
    daily cron runs after the scan + backfill."""
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key or api_key == "your_api_key_here":
        raise HTTPException(500, "SAM_API_KEY not configured in .env")
    db = conn()
    try:
        return sow_enrich_core(db, api_key, cap)
    finally:
        db.close()


# ---------- Bids (workspace state) ----------

def get_or_create_bid(db, notice_id: str):
    opp = db.execute("SELECT 1 FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
    if not opp:
        raise HTTPException(404, "opportunity not found")
    row = db.execute("SELECT * FROM bids WHERE notice_id = ?", (notice_id,)).fetchone()
    if not row:
        db.execute("INSERT INTO bids (notice_id) VALUES (?)", (notice_id,))
        db.commit()
        row = db.execute("SELECT * FROM bids WHERE notice_id = ?", (notice_id,)).fetchone()
    return row


def bid_dict(row, db) -> dict:
    d = dict(row)
    for k in ("triage_json", "pricing_json", "comps_json"):
        d[k.replace("_json", "")] = json.loads(d.pop(k) or ("{}" if k != "comps_json" else "[]"))
    # Award Watch state (award_json column may be absent on very old rows)
    d["award_detected"] = bool(d.get("award_detected"))
    award = json.loads(d.pop("award_json", None) or "{}")
    d["award"] = award or None
    # Expiry timers, computed from the pricing dict + submitted_at
    timers = bid_timer_service.compute_timers(d["pricing"], d.get("submitted_at"))
    d["timers"] = timers["timers"]
    d["days_outstanding"] = timers["days_outstanding"]
    d["outstanding_status"] = timers["outstanding_status"]
    opp = db.execute("SELECT * FROM opportunities WHERE notice_id = ?", (row["notice_id"],)).fetchone()
    od = dict(opp)
    od["flags"] = json.loads(od.pop("flags_json") or "{}")
    od["site_visit"] = json.loads(od.pop("site_visit_json", None) or "{}")
    od.pop("raw_json", None)
    od.pop("notice_body_raw", None)
    d["opportunity"] = od
    return d


@app.get("/api/bids/{notice_id}")
def get_bid(notice_id: str):
    db = conn()
    try:
        row = get_or_create_bid(db, notice_id)
        return bid_dict(row, db)
    finally:
        db.close()


class BidPut(BaseModel):
    triage: dict | None = None
    pricing: dict | None = None
    proposal_path: str | None = None
    submitted_at: str | None = None
    outcome: str | None = None
    debrief_notes: str | None = None


@app.put("/api/bids/{notice_id}")
def put_bid(notice_id: str, body: BidPut):
    db = conn()
    try:
        get_or_create_bid(db, notice_id)
        sets, vals = [], []
        if body.triage is not None:
            sets.append("triage_json = ?"); vals.append(json.dumps(body.triage))
        if body.pricing is not None:
            sets.append("pricing_json = ?"); vals.append(json.dumps(body.pricing))
        for col in ("proposal_path", "submitted_at", "outcome", "debrief_notes"):
            v = getattr(body, col)
            if v is not None:
                sets.append(f"{col} = ?"); vals.append(v)
        if sets:
            vals.append(notice_id)
            db.execute(f"UPDATE bids SET {', '.join(sets)} WHERE notice_id = ?", vals)
            db.commit()
        return bid_dict(db.execute("SELECT * FROM bids WHERE notice_id = ?", (notice_id,)).fetchone(), db)
    finally:
        db.close()


@app.post("/api/bids/{notice_id}/comps")
def fetch_comps(notice_id: str):
    db = conn()
    try:
        get_or_create_bid(db, notice_id)
        opp = db.execute("SELECT * FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
        naics = opp["naics"]
        if not naics:
            raise HTTPException(400, "opportunity has no NAICS code")
        state = comps_service.parse_state_from_pop(opp["place_of_performance"])

        # Opportunity context for similarity scoring. City parsed from PoP text;
        # county isn't in SAM's summary so it stays None (comps still score on
        # PSC/agency/city/set-aside).
        pop = opp["place_of_performance"] or ""
        city = pop.split(",")[0].strip() if "," in pop else None
        ctx = {
            "naics": naics,
            "psc": opp["psc"],
            "agency": opp["agency"],
            "city": city,
            "county": None,
            "set_aside": opp["set_aside"],
        }

        # --- Parse-driven path: when an AI-parsed SOW exists, comp on SCOPE ---
        # (keyword-matched, fit-ranked) instead of the amount-desc legacy fetch
        # (which surfaces the biggest awards in a band regardless of scope).
        parse_row = db.execute(
            "SELECT result_json FROM sow_parses WHERE notice_id = ?", (notice_id,)
        ).fetchone()
        parse = None
        if parse_row and parse_row["result_json"]:
            try:
                parse = json.loads(parse_row["result_json"])
            except (json.JSONDecodeError, TypeError):
                parse = None

        # Duration class (B2): informs comp-vs-subject size-fit scoring below.
        # Falls back to the opportunity's own recurring flag when the parse is
        # silent/missing on it.
        opp_flags = json.loads(opp["flags_json"] or "{}") if opp["flags_json"] else {}
        ctx["duration_class"] = comps_service.duration_class_from_parse(parse, opp_flags)

        comps: list[dict] = []
        errors: list[str] = []
        enriched = False
        parse_terms_used: list[str] = []
        relax_level = None
        rungs_tried: list[str] = []
        hint = None

        if parse:
            terms = comps_service.extract_scope_terms(parse)
            place = comps_service.derive_place_from_parse(
                parse, fallback_state=state, fallback_city=city)
            ctx["scope_terms"] = terms
            if place.get("city"):
                ctx["city"] = place["city"]
            try:
                res = comps_service.fetch_parse_driven_comps(
                    naics, terms, psc=opp["psc"],
                    state=place.get("state"), city=place.get("city"))
                comps = res["comps"]
                parse_terms_used = res["terms"]
                relax_level = res["level_used"]
                rungs_tried = res["rungs_tried"]
                enriched = True
            except Exception as e:  # noqa: BLE001 — fall back, don't crash
                errors.append(f"usaspending (parse-driven): {e}")
        else:
            hint = "Parse the SOW first for scope-matched comps"

        # Fallback / no-parse: the legacy amount-band fetch keeps prior behavior.
        if not comps:
            try:
                comps += comps_service.fetch_usaspending_comps(naics, state)
            except Exception as e:  # noqa: BLE001 — surface, don't crash
                errors.append(f"usaspending: {e}")
            fpds = comps_service.fetch_fpds_comps(naics)
            if not fpds:
                errors.append("fpds: no rows parsed (feed empty or format shifted)")
            comps += fpds

        comps_service.persist_comps(db, comps)

        anchor = comps_service.compute_anchor_avg(comps, ctx)
        contrib_ids = {c["award_id"] for c in anchor["contributors"]}
        ranked = sorted(comps, key=lambda c: c.get("sim_score", 0), reverse=True)
        for c in ranked:
            c["is_contributor"] = c.get("award_id") in contrib_ids
            # Additive per-comp fields the frontend can ignore.
            c["fit_score"] = round(c.get("sim_score", 0))
            c["fit_reasons"] = c.get("sim_reasons", [])

        db.execute("UPDATE bids SET comps_json = ? WHERE notice_id = ?",
                   (json.dumps({"comps": ranked, "anchor": anchor}), notice_id))
        db.commit()
        resp: dict = {"comps": ranked, "anchor": anchor, "count": len(ranked),
                      "state_used": state, "errors": errors,
                      "enriched": enriched,
                      "parse_terms_used": parse_terms_used,
                      "relaxation_level": relax_level,
                      "rungs_tried": rungs_tried}
        if hint:
            resp["hint"] = hint
        return resp
    finally:
        db.close()


# ---------- Sub ↔ contract links ----------

def _sub_matches_opp(sub: dict, opp_naics: str | None, opp_state: str | None) -> dict:
    """Auto-match: does this roster sub fit the contract's NAICS + location?"""
    sub_naics = {c.strip() for c in (sub.get("naics") or "").split(",") if c.strip()}
    naics_match = bool(opp_naics and opp_naics in sub_naics)
    sub_state = (sub.get("state") or "").upper() or \
        (comps_service.parse_state_from_pop(sub.get("location")) or "")
    state_match = bool(opp_state and sub_state == opp_state.upper())
    return {"naics_match": naics_match, "state_match": state_match}


@app.get("/api/bids/{notice_id}/subs")
def bid_subs(notice_id: str):
    """Linked subs for this contract + roster candidates auto-matched on
    NAICS + location, so you can pull the right subs from the list."""
    db = conn()
    try:
        opp = db.execute("SELECT naics, place_of_performance FROM opportunities WHERE notice_id = ?",
                         (notice_id,)).fetchone()
        if not opp:
            raise HTTPException(404, "opportunity not found")
        opp_naics = (opp["naics"] or "").strip()
        opp_state = comps_service.parse_state_from_pop(opp["place_of_performance"])

        linked_ids = {}
        for r in db.execute("SELECT sub_id, role FROM sub_contracts WHERE notice_id = ?",
                            (notice_id,)).fetchall():
            linked_ids[r["sub_id"]] = r["role"]

        linked, candidates = [], []
        for row in db.execute("SELECT * FROM subs ORDER BY company").fetchall():
            s = sub_dict(row)
            s.update(_sub_matches_opp(s, opp_naics, opp_state))
            if s["id"] in linked_ids:
                s["role"] = linked_ids[s["id"]]
                linked.append(s)
            else:
                candidates.append(s)
        # best matches first among candidates
        candidates.sort(key=lambda s: (s["naics_match"], s["state_match"]), reverse=True)
        return {"linked": linked, "candidates": candidates,
                "opp_naics": opp_naics, "opp_state": opp_state}
    finally:
        db.close()


class LinkSubBody(BaseModel):
    sub_id: int
    role: str | None = None


@app.post("/api/bids/{notice_id}/subs")
def link_sub(notice_id: str, body: LinkSubBody):
    db = conn()
    try:
        if not db.execute("SELECT 1 FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone():
            raise HTTPException(404, "opportunity not found")
        if not db.execute("SELECT 1 FROM subs WHERE id = ?", (body.sub_id,)).fetchone():
            raise HTTPException(404, "sub not found")
        db.execute(
            "INSERT OR IGNORE INTO sub_contracts (sub_id, notice_id, role, created_at) "
            "VALUES (?, ?, ?, ?)",
            (body.sub_id, notice_id, body.role, datetime.now(timezone.utc).isoformat()),
        )
        db.commit()
        return {"linked": body.sub_id, "notice_id": notice_id}
    finally:
        db.close()


@app.delete("/api/bids/{notice_id}/subs/{sub_id}")
def unlink_sub(notice_id: str, sub_id: int):
    db = conn()
    try:
        db.execute("DELETE FROM sub_contracts WHERE notice_id = ? AND sub_id = ?",
                   (notice_id, sub_id))
        db.commit()
        return {"unlinked": sub_id, "notice_id": notice_id}
    finally:
        db.close()


# ---------- Contract files (organized into the contracts folder) ----------

def _contract_dir(db, notice_id: str) -> Path:
    """Contract folder for a contract's files. A contract_dir override on the
    opportunity (absolute path to a hand-named workspace folder) wins when it
    exists; otherwise contracts/<slug>-<id8>, a readable, filesystem-safe name
    derived from the title + a short id."""
    opp = db.execute("SELECT title, contract_dir FROM opportunities WHERE notice_id = ?",
                     (notice_id,)).fetchone()
    if opp and opp["contract_dir"]:
        override = Path(opp["contract_dir"])
        if override.is_dir():
            return override
    title = (opp["title"] if opp else "") or "untitled"
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")[:48] or "untitled"
    folder = CONTRACTS_DIR / f"{slug}-{notice_id[:8]}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def file_dict(row) -> dict:
    return dict(row)


@app.get("/api/bids/{notice_id}/files")
def list_files(notice_id: str):
    db = conn()
    try:
        rows = db.execute(
            "SELECT * FROM contract_files WHERE notice_id = ? ORDER BY uploaded_at DESC",
            (notice_id,)).fetchall()
        return [file_dict(r) for r in rows]
    finally:
        db.close()


@app.post("/api/bids/{notice_id}/files")
async def upload_file(notice_id: str, file: UploadFile = File(...),
                      kind: str = Form("attachment")):
    db = conn()
    try:
        if not db.execute("SELECT 1 FROM opportunities WHERE notice_id = ?",
                          (notice_id,)).fetchone():
            raise HTTPException(404, "opportunity not found")
        folder = _contract_dir(db, notice_id)
        safe_name = os.path.basename(file.filename or "upload")
        dest = folder / safe_name
        # de-dupe filename collisions
        i = 1
        while dest.exists():
            dest = folder / f"{Path(safe_name).stem}-{i}{Path(safe_name).suffix}"
            i += 1
        data = await file.read()
        dest.write_bytes(data)
        now = datetime.now(timezone.utc).isoformat()
        cur = db.execute(
            "INSERT INTO contract_files (notice_id, filename, path, size_bytes, kind, source, uploaded_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (notice_id, dest.name, str(dest), len(data), kind, "manual", now),
        )
        db.commit()
        return file_dict(db.execute("SELECT * FROM contract_files WHERE id = ?",
                                    (cur.lastrowid,)).fetchone())
    finally:
        db.close()


@app.post("/api/bids/{notice_id}/fetch-sam-docs")
def fetch_sam_docs(notice_id: str):
    """Auto-download this notice's SAM attachments (the `resourceLinks` in raw_json)
    into the contract folder and register them — the metered step that was
    gated on the entity key. Each file = 1 SAM call. Skips links already pulled
    (deduped by source_url) and stops cleanly on 429 (resume by calling again)."""
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key or api_key == "your_api_key_here":
        raise HTTPException(500, "SAM_API_KEY not configured in .env")
    db = conn()
    try:
        opp = db.execute("SELECT raw_json, title, posted_date FROM opportunities WHERE notice_id = ?",
                         (notice_id,)).fetchone()
        if not opp:
            raise HTTPException(404, "opportunity not found")
        task_id = task_service.start(db, "sam_docs",
                                     f"Fetch SAM docs — {(opp['title'] or 'contract')[:46]}",
                                     f"/bid/{notice_id}")
        raw = json.loads(opp["raw_json"]) if opp["raw_json"] else {}
        links = sam_service.extract_resource_links(raw)
        api_calls = 0
        refreshed = False
        quota_return = {"links_found": 0, "skipped_existing": 0, "downloaded": 0,
                        "files": [], "api_calls_used": 0, "quota_hit": True}
        # The stored raw_json is often a stripped stub (no resourceLinks). Recover
        # the full record from SAM: by noticeId first (exact — works even when the
        # solnum was never stored), then fall back to a solnum search for opps whose
        # stored notice_id isn't SAM's real id (action_pull imports).
        if not links and not notice_id.startswith("manual-"):
            match = None
            try:
                match = sam_service.fetch_by_notice_id(api_key, notice_id, opp["posted_date"])
                api_calls += 1
            except sam_service.RateLimitExceeded:
                task_service.done(db, task_id, "SAM quota hit — resume tomorrow")
                return {**quota_return, "api_calls_used": api_calls}
            except sam_service.SamApiError:
                match = None
            if not (match and sam_service.extract_resource_links(match)):
                solnum = (raw.get("solicitationNumber") or raw.get("sol")
                          or (match or {}).get("solicitationNumber"))
                if solnum:
                    try:
                        records = sam_service.fetch_by_solnum(api_key, str(solnum))
                        api_calls += 1
                    except sam_service.RateLimitExceeded:
                        task_service.done(db, task_id, "SAM quota hit — resume tomorrow")
                        return {**quota_return, "api_calls_used": api_calls}
                    except sam_service.SamApiError:
                        records = []
                    m2 = next((x for x in records if x.get("noticeId") == notice_id), None)
                    if m2 is None and records:
                        m2 = max(records, key=lambda x: str(x.get("postedDate") or ""))
                    if m2 and sam_service.extract_resource_links(m2):
                        match = m2
            if match:
                links = sam_service.extract_resource_links(match)
                db.execute(
                    "UPDATE opportunities SET raw_json = ?, "
                    "solicitation_number = COALESCE(solicitation_number, ?) WHERE notice_id = ?",
                    (json.dumps(match), match.get("solicitationNumber"), notice_id))
                db.commit()
                refreshed = True
        already = {r["source_url"] for r in db.execute(
            "SELECT source_url FROM contract_files WHERE notice_id = ? AND source_url IS NOT NULL",
            (notice_id,)).fetchall()}
        todo = [u for u in links if u not in already]
        folder = _contract_dir(db, notice_id)
        downloaded: list[dict] = []
        quota_hit = False
        now = datetime.now(timezone.utc).isoformat()
        for url in todo:
            try:
                dest, size = sam_service.download_resource(api_key, url, folder)
                api_calls += 1
            except sam_service.RateLimitExceeded:
                quota_hit = True
                break
            except sam_service.SamApiError:
                continue  # skip a single bad link, keep going
            kind = ("sow" if re.search(r"sow|scope|statement|pws|performance\s*work",
                                       dest.name, re.IGNORECASE) else "attachment")
            cur = db.execute(
                "INSERT INTO contract_files (notice_id, filename, path, size_bytes, kind, "
                "source, source_url, uploaded_at) VALUES (?,?,?,?,?,?,?,?)",
                (notice_id, dest.name, str(dest), size, kind, "sam", url, now),
            )
            downloaded.append(file_dict(db.execute(
                "SELECT * FROM contract_files WHERE id = ?", (cur.lastrowid,)).fetchone()))
        db.commit()
        n = len(downloaded)
        task_service.done(db, task_id,
                          (f"{n} file(s) downloaded" if n else
                           ("no new attachments" if links else "no SAM attachments on this notice")),
                          f"/bid/{notice_id}")
        return {"links_found": len(links), "skipped_existing": len(links) - len(todo),
                "downloaded": len(downloaded), "files": downloaded,
                "api_calls_used": api_calls, "quota_hit": quota_hit,
                "refreshed_from_sam": refreshed}
    finally:
        db.close()


@app.get("/api/bids/{notice_id}/files/{file_id}/content")
def download_file(notice_id: str, file_id: int, download: bool = False):
    """Serve a contract file. Preview-first by default (opens in the browser
    tab — links already carry target="_blank"): PDF renders natively inline,
    DOCX/XLSX are converted to clean HTML. Everything else, and anything
    passed ?download=true (the explicit ⬇ affordance in the UI), downloads as
    before. Conversion failures fall back to a plain download rather than 500."""
    db = conn()
    try:
        row = db.execute("SELECT * FROM contract_files WHERE id = ? AND notice_id = ?",
                         (file_id, notice_id)).fetchone()
        if not row or not Path(row["path"]).exists():
            raise HTTPException(404, "file not found")
        path = Path(row["path"])
        filename = row["filename"]
        suffix = path.suffix.lower()
        if not download:
            if suffix == ".pdf":
                return FileResponse(path, filename=filename, media_type="application/pdf",
                                    content_disposition_type="inline")
            if suffix == ".docx":
                try:
                    return HTMLResponse(preview_service.docx_to_html(path, filename))
                except Exception:  # noqa: BLE001 — bad/corrupt docx: fall back to download
                    pass
            if suffix == ".xlsx":
                try:
                    return HTMLResponse(preview_service.xlsx_to_html(path, filename))
                except Exception:  # noqa: BLE001 — bad/corrupt xlsx: fall back to download
                    pass
        return FileResponse(path, filename=filename)
    finally:
        db.close()


@app.delete("/api/bids/{notice_id}/files/{file_id}")
def delete_file(notice_id: str, file_id: int):
    db = conn()
    try:
        row = db.execute("SELECT * FROM contract_files WHERE id = ? AND notice_id = ?",
                         (file_id, notice_id)).fetchone()
        if not row:
            raise HTTPException(404, "file not found")
        try:
            Path(row["path"]).unlink(missing_ok=True)
        except OSError:
            pass
        db.execute("DELETE FROM contract_files WHERE id = ?", (file_id,))
        db.commit()
        return {"deleted": file_id}
    finally:
        db.close()


# ---------- SOW parse (Claude) ----------

class ParseSowBody(BaseModel):
    file_ids: list[int] = []
    text: str | None = None


@app.get("/api/bids/{notice_id}/sow")
def get_sow(notice_id: str):
    db = conn()
    try:
        row = db.execute("SELECT * FROM sow_parses WHERE notice_id = ?", (notice_id,)).fetchone()
        if not row:
            return {"parsed": None}
        return {"parsed": json.loads(row["result_json"]),
                "source_file": row["source_file"], "parsed_at": row["parsed_at"]}
    finally:
        db.close()


@app.post("/api/bids/{notice_id}/parse-sow")
def parse_sow(notice_id: str, body: ParseSowBody):
    db = conn()
    try:
        opp = db.execute("SELECT * FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
        if not opp:
            raise HTTPException(404, "opportunity not found")
        paths: list[Path] = []
        labels: list[str] = []
        for fid in body.file_ids:
            r = db.execute("SELECT * FROM contract_files WHERE id = ? AND notice_id = ?",
                           (fid, notice_id)).fetchone()
            if r and Path(r["path"]).exists():
                paths.append(Path(r["path"]))
                labels.append(r["filename"])
        if not paths and not (body.text and body.text.strip()):
            raise HTTPException(400, "provide at least one file or pasted text to parse")
        ctx = {k: opp[k] for k in ("title", "agency", "naics", "place_of_performance", "set_aside")}
        task_id = task_service.start(db, "sow_parse",
                                     f"Parse SOW — {(opp['title'] or 'contract')[:48]}",
                                     f"/bid/{notice_id}")
        try:
            result = sow_service.parse_sow(paths, body.text, ctx)
        except anthropic_error_types() as e:  # noqa: F821 - defined below
            task_service.error(db, task_id, f"Claude error: {e}")
            raise HTTPException(502, f"Claude error: {e}")
        now = datetime.now(timezone.utc).isoformat()
        src = ", ".join(labels) if labels else "pasted text"
        db.execute(
            "INSERT INTO sow_parses (notice_id, result_json, source_file, parsed_at) "
            "VALUES (?,?,?,?) ON CONFLICT(notice_id) DO UPDATE SET "
            "result_json = excluded.result_json, source_file = excluded.source_file, "
            "parsed_at = excluded.parsed_at",
            (notice_id, json.dumps(result), src, now),
        )
        merge_doc_sitevisit(db, notice_id, result)
        db.commit()
        rf = len(result.get("red_flags") or [])
        task_service.done(db, task_id, f"SOW parsed · {rf} red flag(s)", f"/bid/{notice_id}")
        return {"parsed": result, "source_file": src, "parsed_at": now}
    finally:
        db.close()


# ---------- Triage auto-fill (from the SOW parse + opp facts) ----------

def autofill_triage_core(db, notice_id: str) -> dict:
    """Derive triage answers from the opp row + SOW parse, apply the
    never-overwrite rule, and persist any newly-set keys into triage_json.
    Returns {"set": {...}, "skipped_existing": [...]}. Shared by the endpoint
    and the workup pipeline. Caller need not hold anything open; commits itself."""
    opp = db.execute("SELECT * FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
    if not opp:
        raise HTTPException(404, "opportunity not found")
    bid = get_or_create_bid(db, notice_id)
    bid_triage = json.loads(bid["triage_json"] or "{}")

    parse = _get_parse_ctx(db, notice_id)  # dict or None
    naics_basket = _load_scan_config(db).naics_codes

    result = triage_service.autofill_triage(dict(opp), parse, bid_triage, naics_basket=naics_basket)
    to_set = result["set"]
    if to_set:
        merged = {**bid_triage, **to_set}
        prev_auto = merged.get("_auto") if isinstance(merged.get("_auto"), list) else []
        merged["_auto"] = sorted(set(prev_auto) | set(to_set.keys()))
        db.execute("UPDATE bids SET triage_json = ? WHERE notice_id = ?",
                   (json.dumps(merged), notice_id))
        db.commit()
    return result


@app.post("/api/bids/{notice_id}/autofill-triage")
def autofill_triage(notice_id: str):
    """Fill the mechanical triage items from the opp facts + the SOW parse's
    determinations, without ever overwriting a manual answer. Auto-set keys are
    recorded under triage_json['_auto'] so the UI can badge them."""
    db = conn()
    try:
        return autofill_triage_core(db, notice_id)
    finally:
        db.close()


# ---------- One-button workup pipeline ----------

import threading  # noqa: E402 — kept local to the workup section

from backend.services import workup_service  # noqa: E402

PARSEABLE_EXT = (".pdf", ".docx", ".txt")


def _parseable_files(db, notice_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT id, filename, path, size_bytes FROM contract_files WHERE notice_id = ? "
        "ORDER BY id", (notice_id,)).fetchall()
    out = []
    for r in rows:
        if Path(r["filename"]).suffix.lower() in PARSEABLE_EXT and Path(r["path"]).exists():
            out.append({"id": r["id"], "filename": r["filename"], "size_bytes": r["size_bytes"]})
    return out


def _make_workup_steps(plan: dict) -> dict:
    """Build the step-callable map. `plan` is a per-run scratchpad (mutated across
    steps, e.g. pick_doc records the chosen file_ids that parse_sow consumes).
    Each callable: (db, notice_id, force) -> {skip?/blocked?/reason?/detail?/summary?}."""

    def fetch_docs(db, notice_id, force):
        existing = db.execute(
            "SELECT COUNT(*) c FROM contract_files WHERE notice_id = ?", (notice_id,)).fetchone()["c"]
        if existing and not force:
            return {"skip": True, "detail": f"{existing} file(s) already on disk"}
        try:
            r = fetch_sam_docs(notice_id)
        except HTTPException as e:
            # No SAM key etc. — not fatal to the whole run; we can still parse notice text.
            return {"detail": f"fetch skipped: {e.detail}"}
        dl = r.get("downloaded", 0)
        return {"detail": f"{dl} downloaded, {r.get('skipped_existing', 0)} already had"}

    def pick_doc(db, notice_id, force):
        files = _parseable_files(db, notice_id)
        if not files:
            # No attachments -> fall back to the stored notice text at parse time.
            opp = db.execute(
                "SELECT notice_body_raw, description FROM opportunities WHERE notice_id = ?",
                (notice_id,)).fetchone()
            text = (opp["notice_body_raw"] or opp["description"] or "").strip() if opp else ""
            if not text:
                return {"blocked": True, "reason": "no attachments and no notice text to parse"}
            plan["file_ids"] = []
            plan["use_text"] = True
            return {"detail": "no attachments — will parse the stored notice text"}
        if len(files) <= 2:
            plan["file_ids"] = [f["id"] for f in files]
            return {"detail": f"using {len(files)} parseable file(s)"}
        # >2 files: cheap Claude picker, fall back to all-parseable on any failure.
        try:
            chosen = sow_service.pick_sow_files(files, token=sow_service.oauth_token())
            plan["file_ids"] = chosen
            names = {f["id"]: f["filename"] for f in files}
            return {"detail": "picker chose: " + ", ".join(names.get(i, str(i)) for i in chosen)}
        except Exception as e:  # noqa: BLE001 — picker failure -> parse all
            plan["file_ids"] = [f["id"] for f in files]
            return {"detail": f"picker failed ({type(e).__name__}); parsing all {len(files)}"}

    def parse_sow_step(db, notice_id, force):
        exists = db.execute("SELECT 1 FROM sow_parses WHERE notice_id = ?", (notice_id,)).fetchone()
        if exists and not force:
            return {"skip": True, "detail": "parse already cached", "summary": {"parsed": True}}
        body = ParseSowBody(file_ids=plan.get("file_ids") or [], text=None)
        if plan.get("use_text"):
            opp = db.execute(
                "SELECT notice_body_raw, description FROM opportunities WHERE notice_id = ?",
                (notice_id,)).fetchone()
            body.text = (opp["notice_body_raw"] or opp["description"] or "") if opp else ""
        r = parse_sow(notice_id, body)  # the route fn; raises HTTPException on Claude error
        rf = len(r.get("parsed", {}).get("red_flags") or [])
        return {"detail": f"parsed · {rf} red flag(s)", "summary": {"parsed": True}}

    def autofill_step(db, notice_id, force):
        r = autofill_triage_core(db, notice_id)
        n = len(r["set"])
        # Total answered (auto + manual) out of 8, for the summary.
        bid = db.execute("SELECT triage_json FROM bids WHERE notice_id = ?", (notice_id,)).fetchone()
        tri = json.loads(bid["triage_json"] or "{}") if bid else {}
        answered = sum(1 for k in triage_service.TRIAGE_KEYS if tri.get(k) in (True, False))
        return {"detail": f"{n} auto-set, {answered}/8 answered",
                "summary": {"triage_auto": answered}}

    def comps_step(db, notice_id, force):
        bid = db.execute("SELECT comps_json FROM bids WHERE notice_id = ?", (notice_id,)).fetchone()
        cj = json.loads(bid["comps_json"] or "[]") if bid else []
        has = isinstance(cj, dict) and cj.get("comps")
        if has and not force:
            return {"skip": True, "detail": f"{len(cj['comps'])} comps cached",
                    "summary": {"comps": len(cj["comps"])}}
        r = fetch_comps(notice_id)  # the route fn
        n = r.get("count", len(r.get("comps", [])))
        return {"detail": f"{n} comp(s)", "summary": {"comps": n}}

    def find_subs_step(db, notice_id, force):
        existing = db.execute(
            "SELECT COUNT(*) c FROM sub_candidates WHERE notice_id = ?", (notice_id,)).fetchone()["c"]
        if existing and not force:
            return {"skip": True, "detail": f"{existing} sub candidate(s) cached",
                    "summary": {"subs": existing}}
        try:
            r = find_subs_for_bid(notice_id, refresh=bool(force))
        except HTTPException as e:
            return {"detail": f"find-subs skipped: {e.detail}"}
        if r.get("needs_location"):
            return {"detail": "needs a location — none resolvable"}
        n = len(r.get("candidates", []))
        return {"detail": f"{n} candidate sub(s)", "summary": {"subs": n}}

    return {
        "fetch_docs": fetch_docs,
        "pick_doc": pick_doc,
        "parse_sow": parse_sow_step,
        "autofill_triage": autofill_step,
        "comps": comps_step,
        "find_subs": find_subs_step,
    }


def _workup_gate_check(db, notice_id: str) -> dict:
    """Gate: stop before comps if the parse has a disqualifying red flag OR any
    triage item is set to False. Returns {gated, reasons, failed_triage}."""
    reasons: list[str] = []
    parse = _get_parse_ctx(db, notice_id)
    if parse:
        for f in parse.get("red_flags") or []:
            level = (f.get("level") or f.get("severity") or "").lower()
            if level == "disqualifying" or level == "high":
                issue = f.get("issue") or f.get("category") or "disqualifying flag"
                reasons.append(str(issue))
    bid = db.execute("SELECT triage_json FROM bids WHERE notice_id = ?", (notice_id,)).fetchone()
    tri = json.loads(bid["triage_json"] or "{}") if bid else {}
    failed = [k for k in triage_service.TRIAGE_KEYS if tri.get(k) is False]
    return {"gated": bool(reasons or failed), "reasons": reasons, "failed_triage": failed}


def _run_workup_thread(notice_id: str, force: bool, force_past_gate: bool) -> None:
    plan: dict = {}
    step_fns = _make_workup_steps(plan)
    workup_service.run_pipeline(
        conn, notice_id, step_fns,
        force=force, force_past_gate=force_past_gate,
        task_api=task_service, gate_check=_workup_gate_check,
    )


class WorkupBody(BaseModel):
    force: bool = False
    force_past_gate: bool = False


def _workup_state(db, notice_id: str) -> dict:
    run = workup_service.load_run(db, notice_id)
    if not run:
        return {"notice_id": notice_id, "steps": workup_service.init_steps(),
                "started_at": None, "finished_at": None, "gated": False, "running": False}
    run["running"] = workup_service.is_running(run)
    return run


@app.post("/api/bids/{notice_id}/workup")
def start_workup(notice_id: str, body: WorkupBody | None = None):
    """Kick off (or resume) the one-button workup on a background thread and
    return the current run state immediately. If a run is already in-flight, its
    running state is returned unchanged (guards double-click forks)."""
    body = body or WorkupBody()
    db = conn()
    try:
        if not db.execute("SELECT 1 FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone():
            raise HTTPException(404, "opportunity not found")
        run, started = workup_service.claim_or_get(db, notice_id, force=body.force)
        if not started:
            run["running"] = True
            return run
    finally:
        db.close()
    t = threading.Thread(
        target=_run_workup_thread,
        args=(notice_id, body.force, body.force_past_gate),
        daemon=True,
    )
    t.start()
    return {**run, "running": True}


@app.get("/api/bids/{notice_id}/workup")
def get_workup(notice_id: str):
    db = conn()
    try:
        return _workup_state(db, notice_id)
    finally:
        db.close()


def anthropic_error_types():
    import anthropic
    return (anthropic.APIError, ValueError, RuntimeError)


# ---------- Amendment (SF30) watch ----------

# Stages worth polling for amendments — anything we're actively pursuing.
WATCH_STAGES = ("triage", "bid", "drafting", "submitted")


def _check_one_amendment(db, api_key: str, notice_id: str, raw: dict,
                         notify_cfg: dict | None = None) -> dict:
    """Re-fetch a solicitation by number and flag changes vs what we stored.
    Persists amendment_flag/note/checked_at. Burns 1 SAM call when a solnum
    exists. On a NEW change, fires a (de-duped) notification when notify_cfg is
    enabled. Raises sam_service.RateLimitExceeded / SamApiError to the caller."""
    now = datetime.now(timezone.utc).isoformat()
    # action_pull records store the solicitation number under "sol"; SAM-native
    # records use "solicitationNumber". Check both (plus the legacy "solnum").
    solnum = raw.get("solicitationNumber") or raw.get("sol") or raw.get("solnum")
    if not solnum:
        db.execute(
            "UPDATE opportunities SET amendment_checked_at = ?, amendment_note = ? "
            "WHERE notice_id = ?",
            (now, "no solicitation number to poll", notice_id),
        )
        return {"notice_id": notice_id, "changed": False, "changes": [],
                "note": "no solicitation number to poll", "checked_at": now,
                "api_calls_used": 0, "notified": False}
    records = sam_service.fetch_by_solnum(api_key, str(solnum))
    det = amendment_service.detect_amendment(raw, records)
    note = "; ".join(det["changes"]) if det["changed"] else "no change detected"
    db.execute(
        "UPDATE opportunities SET amendment_flag = ?, amendment_note = ?, "
        "amendment_checked_at = ? WHERE notice_id = ?",
        (1 if det["changed"] else 0, note, now, notice_id),
    )
    # Notify once per NEW change (de-duped against amendment_notified_note).
    notified = False
    if det["changed"] and notify_cfg and notify_cfg.get("any_enabled"):
        row = db.execute("SELECT title, amendment_notified_note FROM opportunities "
                         "WHERE notice_id = ?", (notice_id,)).fetchone()
        prev = row["amendment_notified_note"] if row else None
        if note != prev:
            title = (row["title"] if row else None) or raw.get("title") or notice_id
            body = (f"{title}\nSolicitation {solnum}\n{note}\n"
                    f"→ Review in Triton before the deadline (unacknowledged SF30 = nonconforming quote).")
            n = notify_service.send_notification(notify_cfg, "📝 Solicitation amended — SF30 watch", body)
            if n.get("sent"):
                db.execute("UPDATE opportunities SET amendment_notified_note = ? "
                           "WHERE notice_id = ?", (note, notice_id))
                notified = True
    return {"notice_id": notice_id, **det, "note": note, "checked_at": now,
            "api_calls_used": 1, "notified": notified}


@app.post("/api/bids/{notice_id}/check-amendment")
def check_amendment(notice_id: str):
    """Check one actively-bid notice for an amendment (SF30) since we last saw it."""
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key or api_key == "your_api_key_here":
        raise HTTPException(500, "SAM_API_KEY not configured in .env")
    db = conn()
    try:
        opp = db.execute("SELECT raw_json FROM opportunities WHERE notice_id = ?",
                         (notice_id,)).fetchone()
        if not opp:
            raise HTTPException(404, "opportunity not found")
        raw = json.loads(opp["raw_json"]) if opp["raw_json"] else {}
        result = _check_one_amendment(db, api_key, notice_id, raw, _notify_cfg(db))
        db.commit()
        return result
    except sam_service.RateLimitExceeded as e:
        raise HTTPException(429, str(e))
    except sam_service.SamApiError as e:
        raise HTTPException(502, str(e))
    finally:
        db.close()


@app.post("/api/amendments/poll")
def poll_amendments():
    """Sweep every actively-pursued notice (triage/bid/drafting/submitted) for
    amendments. 1 SAM call per notice with a solicitation number. Resumable:
    stops cleanly on 429 and reports what it got through."""
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key or api_key == "your_api_key_here":
        raise HTTPException(500, "SAM_API_KEY not configured in .env")
    db = conn()
    try:
        rows = db.execute(
            f"SELECT notice_id, raw_json FROM opportunities "
            f"WHERE stage IN ({','.join('?' * len(WATCH_STAGES))})",
            WATCH_STAGES,
        ).fetchall()
        notify_cfg = _notify_cfg(db)
        checked = 0
        changed = 0
        notified = 0
        api_calls = 0
        quota_hit = False
        results: list[dict] = []
        for r in rows:
            raw = json.loads(r["raw_json"]) if r["raw_json"] else {}
            try:
                res = _check_one_amendment(db, api_key, r["notice_id"], raw, notify_cfg)
            except sam_service.RateLimitExceeded:
                quota_hit = True
                break
            except sam_service.SamApiError:
                continue
            checked += 1
            api_calls += res.get("api_calls_used", 0)
            if res.get("changed"):
                changed += 1
            if res.get("notified"):
                notified += 1
            results.append(res)
        db.commit()
        return {"candidates": len(rows), "checked": checked, "changed": changed,
                "notified": notified, "api_calls_used": api_calls,
                "quota_hit": quota_hit, "results": results}
    finally:
        db.close()


# ---------- Notification bell / task activity feed ----------

@app.get("/api/tasks")
def list_tasks(limit: int = 30):
    """Header-bell feed: running tasks (spinner) + recent completed + unread count."""
    db = conn()
    try:
        running = db.execute(
            "SELECT * FROM tasks WHERE status='running' ORDER BY id DESC").fetchall()
        recent = db.execute(
            "SELECT * FROM tasks WHERE status!='running' ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        unread = db.execute(
            "SELECT COUNT(*) FROM tasks WHERE status!='running' AND read_at IS NULL").fetchone()[0]
        return {"running": [dict(r) for r in running],
                "recent": [dict(r) for r in recent],
                "unread_count": unread}
    finally:
        db.close()


class TaskReadBody(BaseModel):
    ids: list[int] | None = None  # None = mark all read


@app.post("/api/tasks/read")
def mark_tasks_read(body: TaskReadBody):
    db = conn()
    try:
        now = datetime.now(timezone.utc).isoformat()
        if body.ids:
            qs = ",".join("?" * len(body.ids))
            db.execute(f"UPDATE tasks SET read_at=? WHERE id IN ({qs}) AND read_at IS NULL",
                       (now, *body.ids))
        else:
            db.execute("UPDATE tasks SET read_at=? WHERE status!='running' AND read_at IS NULL",
                       (now,))
        db.commit()
        return {"ok": True}
    finally:
        db.close()


# ---------- Subcontractor finder (Google Places + Claude rank + SAM vet) ----------

def _candidate_dict(row) -> dict:
    d = dict(row)
    for k in ("in_sam", "excluded"):
        d[k] = None if d.get(k) is None else bool(d[k])
    return d


@app.get("/api/bids/{notice_id}/find-subs")
def get_found_subs(notice_id: str):
    """Return cached subcontractor candidates only (no spend) — used on bid open."""
    db = conn()
    try:
        rows = db.execute(
            "SELECT * FROM sub_candidates WHERE notice_id = ? ORDER BY rank",
            (notice_id,)).fetchall()
        return {"candidates": [_candidate_dict(r) for r in rows]}
    finally:
        db.close()


def _get_parse_ctx(db, notice_id: str) -> dict | None:
    """The SOW parse's result_json for this notice, if one exists — used to
    enrich the Places query (derive_query's parse_ctx param). None if no parse
    or the row is unparseable JSON (never raises)."""
    sow = db.execute("SELECT result_json FROM sow_parses WHERE notice_id = ?",
                     (notice_id,)).fetchone()
    if not sow:
        return None
    try:
        parsed = json.loads(sow["result_json"])
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        return None


def _resolve_finder_location(db, notice_id: str, opp_row, override: str | None,
                             parse_ctx: dict | None = None) -> str | None:
    """Location for the Places query: explicit override > opp place of performance
    > the SOW parse's extracted location. Placeholders ('—', N/A) count as none."""
    loc = sub_finder_service.clean_place(override)
    if loc:
        return loc
    loc = sub_finder_service.clean_place(opp_row["place_of_performance"])
    if loc:
        return loc
    if parse_ctx is not None:
        return sub_finder_service.clean_place(parse_ctx.get("location"))
    sow = db.execute("SELECT result_json FROM sow_parses WHERE notice_id = ?",
                     (notice_id,)).fetchone()
    if sow:
        try:
            return sub_finder_service.clean_place(json.loads(sow["result_json"]).get("location"))
        except (ValueError, TypeError):
            return None
    return None


@app.post("/api/bids/{notice_id}/find-subs")
def find_subs_for_bid(notice_id: str, refresh: bool = False, location: str | None = None,
                      more: bool = False):
    """Find 5-10 local subcontractor candidates for this contract: Google Places
    discovery -> Claude fit-rank -> SAM exclusions/registration vet (same pull).
    `location` overrides the notice's place of performance (use when SAM has none).
    Cached per notice; pass ?refresh=true to re-pull. Pass ?more=true to instead
    APPEND ~5 additional candidates beyond the cached list (keeps existing rows
    + ranks, dedupes by company name — see 'Find 5 more' in the UI). When a SOW
    parse exists for this notice, the search query is enriched with the parse's
    trade + location (see sub_finder_service.derive_query). Needs
    GOOGLE_PLACES_API_KEY."""
    places_key = os.environ.get("GOOGLE_PLACES_API_KEY")
    if not places_key or places_key == "your_api_key_here":
        raise HTTPException(400, "GOOGLE_PLACES_API_KEY not configured in .env")
    sam_key = os.environ.get("SAM_API_KEY")
    db = conn()
    try:
        opp = db.execute(
            "SELECT title, agency, naics, place_of_performance, set_aside "
            "FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
        if not opp:
            raise HTTPException(404, "opportunity not found")
        ctx = {k: opp[k] for k in ("title", "agency", "naics", "place_of_performance", "set_aside")}
        parse_ctx = _get_parse_ctx(db, notice_id)

        if more:
            existing = db.execute(
                "SELECT * FROM sub_candidates WHERE notice_id = ? ORDER BY rank",
                (notice_id,)).fetchall()
            existing_dicts = [_candidate_dict(r) for r in existing]
            resolved_loc = _resolve_finder_location(db, notice_id, opp, location, parse_ctx)
            task_id = task_service.start(db, "find_subs",
                                         f"Find 5 more subs — {(opp['title'] or 'contract')[:40]}",
                                         f"/bid/{notice_id}")
            try:
                result = sub_finder_service.find_more_subs(
                    ctx, places_key, sam_key, existing_dicts, location=resolved_loc,
                    want=5, parse_ctx=parse_ctx)
            except places_service.PlacesError as e:
                task_service.error(db, task_id, f"Places error: {e}")
                raise HTTPException(502, f"Google Places error: {e}")
            if result.get("needs_location"):
                task_service.done(db, task_id, "needs a location to search")
                return {"cached": False, "needs_location": True,
                        "message": result.get("message"), "candidates": existing_dicts}
            now = datetime.now(timezone.utc).isoformat()
            next_rank = (max((r["rank"] or 0) for r in existing) + 1) if existing else 0
            for i, c in enumerate(result["candidates"]):
                db.execute(
                    "INSERT INTO sub_candidates (notice_id, rank, name, city, state, phone, "
                    "website, why_fit, in_sam, excluded, rating, rating_count, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (notice_id, next_rank + i, c.get("name"), c.get("city"), c.get("state"),
                     c.get("phone"), c.get("website"), c.get("why_fit"),
                     (None if c.get("in_sam") is None else int(c["in_sam"])),
                     (None if c.get("excluded") is None else int(c["excluded"])),
                     c.get("rating"), c.get("rating_count"), now),
                )
            db.commit()
            stored = db.execute("SELECT * FROM sub_candidates WHERE notice_id = ? ORDER BY rank",
                                (notice_id,)).fetchall()
            n_new = len(result["candidates"])
            task_service.done(db, task_id,
                              f"{n_new} more candidate sub(s) found" if n_new else "no new candidates found",
                              f"/bid/{notice_id}")
            return {"cached": False, "query": result["query"], "location": result.get("location"),
                    "ranked_by_ai": result["ranked_by_ai"], "found_total": result["found_total"],
                    "added": n_new, "candidates": [_candidate_dict(r) for r in stored]}

        if not refresh and not location:
            cached = db.execute(
                "SELECT * FROM sub_candidates WHERE notice_id = ? ORDER BY rank",
                (notice_id,)).fetchall()
            if cached:
                return {"cached": True, "candidates": [_candidate_dict(r) for r in cached]}
        resolved_loc = _resolve_finder_location(db, notice_id, opp, location, parse_ctx)
        task_id = task_service.start(db, "find_subs",
                                     f"Find subs — {(opp['title'] or 'contract')[:48]}",
                                     f"/bid/{notice_id}")
        try:
            result = sub_finder_service.find_subs(ctx, places_key, sam_key, location=resolved_loc,
                                                  parse_ctx=parse_ctx)
        except places_service.PlacesError as e:
            task_service.error(db, task_id, f"Places error: {e}")
            raise HTTPException(502, f"Google Places error: {e}")
        if result.get("needs_location"):
            task_service.done(db, task_id, "needs a location to search")
            return {"cached": False, "needs_location": True,
                    "message": result.get("message"), "candidates": []}
        now = datetime.now(timezone.utc).isoformat()
        db.execute("DELETE FROM sub_candidates WHERE notice_id = ?", (notice_id,))
        for i, c in enumerate(result["candidates"]):
            db.execute(
                "INSERT INTO sub_candidates (notice_id, rank, name, city, state, phone, "
                "website, why_fit, in_sam, excluded, rating, rating_count, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (notice_id, i, c.get("name"), c.get("city"), c.get("state"), c.get("phone"),
                 c.get("website"), c.get("why_fit"),
                 (None if c.get("in_sam") is None else int(c["in_sam"])),
                 (None if c.get("excluded") is None else int(c["excluded"])),
                 c.get("rating"), c.get("rating_count"), now),
            )
        db.commit()
        stored = db.execute("SELECT * FROM sub_candidates WHERE notice_id = ? ORDER BY rank",
                            (notice_id,)).fetchall()
        task_service.done(db, task_id,
                          f"{len(stored)} candidate sub(s) found", f"/bid/{notice_id}")
        return {"cached": False, "query": result["query"], "location": result.get("location"),
                "ranked_by_ai": result["ranked_by_ai"], "found_total": result["found_total"],
                "candidates": [_candidate_dict(r) for r in stored]}
    finally:
        db.close()


class SubCandidatePatch(BaseModel):
    contacted: bool


@app.patch("/api/bids/{notice_id}/sub-candidates/{candidate_id}")
def patch_sub_candidate(notice_id: str, candidate_id: int, patch: SubCandidatePatch):
    """Toggle the 'contacted' check-off on a single candidate row — so re-opening
    the finder never suggests double-contacting someone the operator already called."""
    db = conn()
    try:
        row = db.execute("SELECT * FROM sub_candidates WHERE id = ? AND notice_id = ?",
                         (candidate_id, notice_id)).fetchone()
        if not row:
            raise HTTPException(404, "candidate not found")
        contacted_at = datetime.now(timezone.utc).isoformat() if patch.contacted else None
        db.execute("UPDATE sub_candidates SET contacted_at = ? WHERE id = ?",
                   (contacted_at, candidate_id))
        db.commit()
        updated = db.execute("SELECT * FROM sub_candidates WHERE id = ?", (candidate_id,)).fetchone()
        return _candidate_dict(updated)
    finally:
        db.close()


# ---------- Award Watch ----------

def _resolve_solnum(opp_row) -> str | None:
    """Solicitation number for an opportunity: the dedicated column wins, then
    fall back to whatever the scanned raw_json carried."""
    sn = None
    try:
        sn = opp_row["solicitation_number"]
    except (KeyError, IndexError):
        sn = None
    if sn:
        return str(sn).strip()
    raw = json.loads(opp_row["raw_json"]) if opp_row["raw_json"] else {}
    # action_pull records use "sol"; SAM-native use "solicitationNumber".
    sn = raw.get("solicitationNumber") or raw.get("sol") or raw.get("solnum")
    return str(sn).strip() if sn else None


def _notify_cfg(db) -> dict:
    return notify_service.load_config(get_setting, db)


def _check_one_award(db, api_key: str, opp_row, notify_cfg: dict | None = None) -> dict:
    """Poll SAM for an Award Notice on one submitted opportunity (1 SAM call when
    a solnum exists). Persists award_detected/award_json/award_checked_at on the
    bid. Runs a free FPDS backstop. Fires a notification on a *newly* detected
    award. Raises sam_service.RateLimitExceeded / SamApiError to the caller."""
    notice_id = opp_row["notice_id"]
    now = datetime.now(timezone.utc).isoformat()
    get_or_create_bid(db, notice_id)
    solnum = _resolve_solnum(opp_row)

    result = {
        "notice_id": notice_id,
        "title": opp_row["title"],
        "solicitation_number": solnum,
        "award_found": False,
        "newly_detected": False,
        "award": None,
        "fpds_backstop": [],
        "note": "",
        "api_calls_used": 0,
        "checked_at": now,
    }

    if not solnum:
        db.execute("UPDATE bids SET award_checked_at = ? WHERE notice_id = ?", (now, notice_id))
        result["note"] = "no solicitation number stored — set one to poll for an award"
        return result

    records = sam_service.fetch_awards_by_solnum(api_key, solnum)
    result["api_calls_used"] = 1
    det = award_service.detect_award(records)

    # Free FPDS backstop (NAICS feed, filtered by awarding office text).
    office = (opp_row["agency"] or "")
    # Awarding office code like "FA9999" usually appears in the agency path.
    m = re.search(r"\bF[A-Z]\d{4}\b|\b[A-Z]\d{5}\b", office)
    office_code = m.group(0) if m else None
    try:
        fpds = comps_service.fetch_fpds_comps(opp_row["naics"]) if opp_row["naics"] else []
        result["fpds_backstop"] = award_service.match_fpds_backstop(fpds, office_code, opp_row["naics"])
    except Exception:  # noqa: BLE001 — backstop is best-effort, never blocks
        result["fpds_backstop"] = []

    bid = db.execute("SELECT award_detected, award_notified_at FROM bids WHERE notice_id = ?",
                     (notice_id,)).fetchone()
    was_detected = bool(bid["award_detected"]) if bid else False

    if det["award_found"]:
        award_data = {**det, "detected_at": now, "solicitation_number": solnum}
        result["award_found"] = True
        result["award"] = award_data
        result["newly_detected"] = not was_detected
        db.execute(
            "UPDATE bids SET award_detected = 1, award_json = ?, award_checked_at = ? "
            "WHERE notice_id = ?",
            (json.dumps(award_data), now, notice_id),
        )
        result["note"] = "award notice posted — review and confirm outcome"
        if result["newly_detected"] and notify_cfg is not None:
            amt = f"${award_data['award_amount']:,.0f}" if award_data.get("award_amount") else "amount n/a"
            body = (f"{opp_row['title']} ({solnum})\n"
                    f"Awardee: {award_data.get('awardee_name') or 'unknown'} · {amt}\n"
                    f"Award date: {award_data.get('award_date') or 'n/a'}\n"
                    f"{award_data.get('award_notice_link') or ''}\n"
                    f"→ Confirm won/lost in Triton.")
            n = notify_service.send_notification(notify_cfg, "🏁 Award posted — review", body)
            if n["sent"]:
                db.execute("UPDATE bids SET award_notified_at = ? WHERE notice_id = ?", (now, notice_id))
            result["notify"] = n
    else:
        db.execute("UPDATE bids SET award_checked_at = ? WHERE notice_id = ?", (now, notice_id))
        result["note"] = "no award found"
    return result


def _submitted_opps(db) -> list:
    return db.execute(
        "SELECT * FROM opportunities WHERE stage = 'submitted' ORDER BY title"
    ).fetchall()


@app.post("/api/bids/award-check")
def award_check_all():
    """Daily Award Watch sweep: for every opportunity in stage 'submitted', poll
    SAM for an Award Notice by solicitation number (1 SAM call each, max). Detects
    + flags awards; does NOT change stage — the operator confirms won/lost manually.
    Resumable: stops cleanly on 429 and reports what it got through."""
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key or api_key == "your_api_key_here":
        raise HTTPException(500, "SAM_API_KEY not configured in .env")
    db = conn()
    try:
        rows = _submitted_opps(db)
        notify_cfg = _notify_cfg(db)
        checked = 0
        awards = 0
        new_awards = 0
        api_calls = 0
        quota_hit = False
        missing_solnum = 0
        results: list[dict] = []
        for r in rows:
            try:
                res = _check_one_award(db, api_key, r, notify_cfg)
            except sam_service.RateLimitExceeded:
                quota_hit = True
                break
            except sam_service.SamApiError as e:
                results.append({"notice_id": r["notice_id"], "title": r["title"],
                                "error": str(e), "api_calls_used": 0})
                continue
            checked += 1
            api_calls += res.get("api_calls_used", 0)
            if not res.get("solicitation_number"):
                missing_solnum += 1
            if res.get("award_found"):
                awards += 1
            if res.get("newly_detected"):
                new_awards += 1
            results.append(res)
        db.commit()
        set_setting(db, "last_award_check_at", datetime.now(timezone.utc).isoformat())
        return {
            "submitted_bids": len(rows),
            "checked": checked,
            "awards_detected": awards,
            "newly_detected": new_awards,
            "missing_solnum": missing_solnum,
            "api_calls_used": api_calls,
            "quota_hit": quota_hit,
            # entity-registered (Active SAM) keys get 1,000/day; personal keys 10/day.
            "quota_note": ("Quota hit — if this key is personal (10/day), regenerate an "
                           "entity-registered key for 1,000/day." if quota_hit else None),
            "results": results,
        }
    finally:
        db.close()


@app.post("/api/bids/{notice_id}/award-check")
def award_check_one(notice_id: str):
    """Poll a single submitted bid for an award now."""
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key or api_key == "your_api_key_here":
        raise HTTPException(500, "SAM_API_KEY not configured in .env")
    db = conn()
    try:
        opp = db.execute("SELECT * FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
        if not opp:
            raise HTTPException(404, "opportunity not found")
        res = _check_one_award(db, api_key, opp, _notify_cfg(db))
        db.commit()
        return res
    except sam_service.RateLimitExceeded as e:
        raise HTTPException(429, str(e))
    except sam_service.SamApiError as e:
        raise HTTPException(502, str(e))
    finally:
        db.close()


class OutcomeConfirm(BaseModel):
    outcome: str                      # 'won' | 'lost'
    winning_price: float | None = None  # captured as competitive intel on a loss
    debrief_notes: str | None = None


@app.post("/api/bids/{notice_id}/confirm-outcome")
def confirm_outcome(notice_id: str, body: OutcomeConfirm):
    """the operator's manual call on a submitted bid. Sets the opportunity stage to
    won/lost and records the bid outcome. On a LOST with a known winning price,
    captures it as a competitive-intel comp row (source 'award_intel')."""
    if body.outcome not in ("won", "lost"):
        raise HTTPException(400, "outcome must be 'won' or 'lost'")
    db = conn()
    try:
        opp = db.execute("SELECT * FROM opportunities WHERE notice_id = ?", (notice_id,)).fetchone()
        if not opp:
            raise HTTPException(404, "opportunity not found")
        bid = get_or_create_bid(db, notice_id)
        award = json.loads(bid["award_json"] or "{}")
        now = datetime.now(timezone.utc).isoformat()

        db.execute("UPDATE opportunities SET stage = ? WHERE notice_id = ?", (body.outcome, notice_id))
        sets = ["outcome = ?"]
        vals: list = [body.outcome]
        if body.debrief_notes is not None:
            sets.append("debrief_notes = ?"); vals.append(body.debrief_notes)
        vals.append(notice_id)
        db.execute(f"UPDATE bids SET {', '.join(sets)} WHERE notice_id = ?", vals)

        intel = None
        if body.outcome == "lost":
            win_price = body.winning_price if body.winning_price is not None else award.get("award_amount")
            if win_price is not None:
                pop = opp["place_of_performance"] or ""
                db.execute(
                    "INSERT INTO comps (naics, psc, agency, place, recipient, amount, "
                    "source, award_id, url, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (opp["naics"], opp["psc"], opp["agency"], pop,
                     award.get("awardee_name") or "winning bidder (unknown)", win_price,
                     "award_intel", _resolve_solnum(opp), award.get("award_notice_link"), now),
                )
                intel = {"winning_price": win_price, "awardee": award.get("awardee_name")}
        db.commit()
        return {"notice_id": notice_id, "outcome": body.outcome, "captured_intel": intel}
    finally:
        db.close()


# ---------- Bids list + timers ----------

BIDS_LIST_STAGES = ("submitted", "won", "lost")


def _bid_list_row(opp_row, bid_row, now: datetime) -> dict:
    """Assemble one Bids-page row: pricing summary + computed expiry timers."""
    pricing_d = json.loads(bid_row["pricing_json"] or "{}") if bid_row else {}
    submitted_at = bid_row["submitted_at"] if bid_row else None
    timers = bid_timer_service.compute_timers(pricing_d, submitted_at, now)
    award = json.loads(bid_row["award_json"] or "{}") if bid_row else {}
    return {
        "notice_id": opp_row["notice_id"],
        "title": opp_row["title"],
        "agency": opp_row["agency"],
        "solicitation_number": _resolve_solnum(opp_row),
        "stage": opp_row["stage"],
        "bid_amount": pricing_d.get("bid_amount"),
        "sub_cost": pricing_d.get("sub_cost"),
        "sub": pricing_d.get("sub"),
        "margin_pct": pricing_d.get("margin_pct"),
        "submitted_at": submitted_at,
        "outcome": bid_row["outcome"] if bid_row else None,
        "award_detected": bool(bid_row["award_detected"]) if bid_row else False,
        "award": award or None,
        "award_checked_at": bid_row["award_checked_at"] if bid_row else None,
        "days_outstanding": timers["days_outstanding"],
        "outstanding_status": timers["outstanding_status"],
        "timers": timers["timers"],
        "worst_status": timers["worst_status"],
        "any_warning": timers["any_warning"],
    }


@app.get("/api/bids")
def list_bids():
    """Every submitted/won/lost bid with pricing, expiry timers, award flag, outcome."""
    db = conn()
    try:
        now = datetime.now(timezone.utc)
        rows = db.execute(
            f"SELECT o.*, b.id AS bid_id FROM opportunities o "
            f"LEFT JOIN bids b ON b.notice_id = o.notice_id "
            f"WHERE o.stage IN ({','.join('?' * len(BIDS_LIST_STAGES))}) "
            f"ORDER BY o.stage, o.title",
            BIDS_LIST_STAGES,
        ).fetchall()
        out = []
        for r in rows:
            bid = db.execute("SELECT * FROM bids WHERE notice_id = ?", (r["notice_id"],)).fetchone()
            out.append(_bid_list_row(r, bid, now))
        return {"bids": out, "last_award_check_at": get_setting(db, "last_award_check_at")}
    finally:
        db.close()


# ---------- Notification settings ----------

class NotifySettings(BaseModel):
    notify_discord_webhook: str | None = None
    notify_email_enabled: bool | None = None
    notify_smtp_host: str | None = None
    notify_smtp_port: str | None = None
    notify_smtp_user: str | None = None
    notify_smtp_pass: str | None = None
    notify_smtp_from: str | None = None
    notify_smtp_to: str | None = None


@app.get("/api/settings/notifications")
def get_notify_settings():
    db = conn()
    try:
        cfg = _notify_cfg(db)
        return notify_service._redact(cfg)
    finally:
        db.close()


@app.put("/api/settings/notifications")
def put_notify_settings(body: NotifySettings):
    db = conn()
    try:
        if body.notify_discord_webhook is not None:
            set_setting(db, "notify_discord_webhook", body.notify_discord_webhook.strip())
        if body.notify_email_enabled is not None:
            set_setting(db, "notify_email_enabled", "1" if body.notify_email_enabled else "0")
        for k in ("notify_smtp_host", "notify_smtp_port", "notify_smtp_user",
                  "notify_smtp_from", "notify_smtp_to"):
            v = getattr(body, k)
            if v is not None:
                set_setting(db, k, v.strip())
        # Only overwrite the password when a real (non-masked) value is sent.
        if body.notify_smtp_pass is not None and body.notify_smtp_pass != "********":
            set_setting(db, "notify_smtp_pass", body.notify_smtp_pass)
        return notify_service._redact(_notify_cfg(db))
    finally:
        db.close()


@app.post("/api/settings/notifications/test")
def test_notify():
    """Send a test message through every configured channel."""
    db = conn()
    try:
        cfg = _notify_cfg(db)
        return notify_service.send_notification(
            cfg, "✅ Triton test notification",
            "If you can read this, Award Watch alerts will reach this channel.")
    finally:
        db.close()


# ---------- Pricing ----------

class PricingInput(BaseModel):
    sub_quote: float = Field(gt=0)
    insurance_pct: float = 1.5
    unison_fee_pct: float = 0.0
    margin_pct: float = 20.0
    notice_id: str | None = None  # optional: enables Unison-mention warning


@app.post("/api/pricing/calc")
def pricing_calc(body: PricingInput):
    opp_text = ""
    if body.notice_id:
        db = conn()
        try:
            row = db.execute(
                "SELECT title, description FROM opportunities WHERE notice_id = ?",
                (body.notice_id,),
            ).fetchone()
            if row:
                opp_text = f"{row['title'] or ''} {row['description'] or ''}"
        finally:
            db.close()
    return pricing.calc_waterfall(
        sub_quote=body.sub_quote,
        insurance_pct=body.insurance_pct,
        unison_fee_pct=body.unison_fee_pct,
        margin_pct=body.margin_pct,
        opportunity_text=opp_text,
    )


# ---------- Subs ----------

def sub_dict(row) -> dict:
    d = dict(row)
    d["vetting"] = json.loads(d.pop("vetting_json") or "{}")
    d["docs"] = json.loads(d.pop("docs_json") or "{}")
    d["sse_verified"] = bool(d["sse_verified"])
    return d


def _attach_contracts(db, subs: list[dict]) -> None:
    """Annotate each sub with the contracts it's linked to (in place)."""
    if not subs:
        return
    by_sub: dict[int, list[dict]] = {}
    for r in db.execute(
        "SELECT sc.sub_id, sc.notice_id, sc.role, o.title, o.stage "
        "FROM sub_contracts sc JOIN opportunities o ON o.notice_id = sc.notice_id"
    ).fetchall():
        by_sub.setdefault(r["sub_id"], []).append(
            {"notice_id": r["notice_id"], "title": r["title"],
             "stage": r["stage"], "role": r["role"]})
    for s in subs:
        s["contracts"] = by_sub.get(s["id"], [])


@app.get("/api/subs")
def list_subs(status: str | None = None):
    db = conn()
    try:
        if status:
            rows = db.execute("SELECT * FROM subs WHERE status = ? ORDER BY company", (status,)).fetchall()
        else:
            rows = db.execute("SELECT * FROM subs ORDER BY company").fetchall()
        subs = [sub_dict(r) for r in rows]
        _attach_contracts(db, subs)
        return subs
    finally:
        db.close()


class SubBody(BaseModel):
    company: str | None = None
    naics: str | None = None
    status: str | None = None
    uei: str | None = None
    cage: str | None = None
    poc_name: str | None = None
    email: str | None = None
    phone: str | None = None
    awards_3yr: int | None = None
    awards_value_3yr: float | None = None
    notes: str | None = None
    location: str | None = None
    state: str | None = None
    sse_verified: bool | None = None
    sse_verified_date: str | None = None
    exclusions_checked_date: str | None = None
    vetting: dict | None = None
    coi_expiry: str | None = None
    docs: dict | None = None


SUB_STATUSES = ("identified", "contacted", "engaged", "active")


@app.post("/api/subs")
def create_sub(body: SubBody):
    if not body.company:
        raise HTTPException(400, "company is required")
    if body.status and body.status not in SUB_STATUSES:
        raise HTTPException(400, f"status must be one of {SUB_STATUSES}")
    db = conn()
    try:
        cur = db.execute(
            "INSERT INTO subs (company, naics, status, uei, cage, poc_name, email, phone, "
            "awards_3yr, awards_value_3yr, notes, location, state, vetting_json, docs_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                body.company, body.naics, body.status or "identified", body.uei,
                body.cage, body.poc_name, body.email, body.phone, body.awards_3yr,
                body.awards_value_3yr, body.notes, body.location,
                (body.state or "").upper()[:2] or None,
                json.dumps(body.vetting or {}), json.dumps(body.docs or {}),
            ),
        )
        db.commit()
        return sub_dict(db.execute("SELECT * FROM subs WHERE id = ?", (cur.lastrowid,)).fetchone())
    finally:
        db.close()


@app.patch("/api/subs/{sub_id}")
def patch_sub(sub_id: int, body: SubBody):
    if body.status and body.status not in SUB_STATUSES:
        raise HTTPException(400, f"status must be one of {SUB_STATUSES}")
    db = conn()
    try:
        row = db.execute("SELECT * FROM subs WHERE id = ?", (sub_id,)).fetchone()
        if not row:
            raise HTTPException(404, "sub not found")
        sets, vals = [], []
        simple_cols = (
            "company", "naics", "status", "uei", "cage", "poc_name", "email",
            "phone", "awards_3yr", "awards_value_3yr", "notes", "location", "state",
            "sse_verified_date", "exclusions_checked_date", "coi_expiry",
        )
        for col in simple_cols:
            v = getattr(body, col)
            if v is not None:
                if col == "state":
                    v = (v or "").upper()[:2] or None
                sets.append(f"{col} = ?"); vals.append(v)
        if body.sse_verified is not None:
            sets.append("sse_verified = ?"); vals.append(1 if body.sse_verified else 0)
        if body.vetting is not None:
            merged = json.loads(row["vetting_json"] or "{}")
            merged.update(body.vetting)
            sets.append("vetting_json = ?"); vals.append(json.dumps(merged))
        if body.docs is not None:
            merged = json.loads(row["docs_json"] or "{}")
            merged.update(body.docs)
            sets.append("docs_json = ?"); vals.append(json.dumps(merged))
        if sets:
            vals.append(sub_id)
            db.execute(f"UPDATE subs SET {', '.join(sets)} WHERE id = ?", vals)
            db.commit()
        return sub_dict(db.execute("SELECT * FROM subs WHERE id = ?", (sub_id,)).fetchone())
    finally:
        db.close()


@app.delete("/api/subs/{sub_id}")
def delete_sub(sub_id: int):
    db = conn()
    try:
        row = db.execute("SELECT 1 FROM subs WHERE id = ?", (sub_id,)).fetchone()
        if not row:
            raise HTTPException(404, "sub not found")
        db.execute("DELETE FROM subs WHERE id = ?", (sub_id,))
        db.commit()
        return {"deleted": sub_id}
    finally:
        db.close()


class SubBulkBody(BaseModel):
    ids: list[int]
    action: str          # "delete" | "status"
    status: str | None = None


@app.post("/api/subs/bulk")
def bulk_subs(body: SubBulkBody):
    """Apply a mass action to many subs at once: delete them, or set status."""
    if not body.ids:
        raise HTTPException(400, "no subs selected")
    if body.action not in ("delete", "status"):
        raise HTTPException(400, "action must be 'delete' or 'status'")
    if body.action == "status" and body.status not in SUB_STATUSES:
        raise HTTPException(400, f"status must be one of {SUB_STATUSES}")
    placeholders = ",".join("?" * len(body.ids))
    db = conn()
    try:
        if body.action == "delete":
            cur = db.execute(f"DELETE FROM subs WHERE id IN ({placeholders})", body.ids)
        else:
            cur = db.execute(
                f"UPDATE subs SET status = ? WHERE id IN ({placeholders})",
                [body.status, *body.ids],
            )
        db.commit()
        return {"action": body.action, "affected": cur.rowcount, "status": body.status}
    finally:
        db.close()


def _apply_enrichment(db, sub_row, parsed: dict) -> None:
    """Fill empty fields from SAM data; never overwrite manual edits.
    A successful lookup IS an exclusions check (SAM's own flag), so we
    timestamp it. Registration details go into docs_json under 'sam'."""
    today = datetime.now(timezone.utc).date().isoformat()
    sets, vals = [], []
    for col in ("uei", "cage", "location", "state", "poc_name", "email", "phone"):
        if not sub_row[col] and parsed.get(col):
            sets.append(f"{col} = ?"); vals.append(parsed[col])
    sets.append("exclusions_checked_date = ?"); vals.append(today)
    vetting = json.loads(sub_row["vetting_json"] or "{}")
    vetting["exclusions"] = not parsed["excluded"]
    sets.append("vetting_json = ?"); vals.append(json.dumps(vetting))
    docs = json.loads(sub_row["docs_json"] or "{}")
    docs["sam"] = {
        "matched_name": parsed["matched_name"],
        "registration_status": parsed["registration_status"],
        "registration_expires": parsed["registration_expires"],
        "excluded": parsed["excluded"],
        "registered_naics": parsed["registered_naics"],
        "enriched_at": today,
    }
    sets.append("docs_json = ?"); vals.append(json.dumps(docs))
    vals.append(sub_row["id"])
    db.execute(f"UPDATE subs SET {', '.join(sets)} WHERE id = ?", vals)


@app.post("/api/subs/{sub_id}/enrich")
def enrich_sub(sub_id: int):
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key:
        raise HTTPException(500, "SAM_API_KEY not configured")
    db = conn()
    try:
        row = db.execute("SELECT * FROM subs WHERE id = ?", (sub_id,)).fetchone()
        if not row:
            raise HTTPException(404, "sub not found")
        try:
            result, parsed = entity_service.lookup(row["company"], row["uei"], api_key)
        except entity_service.QuotaExhausted:
            raise HTTPException(429, "SAM Entity API quota exhausted — retry tomorrow")
        if result != "found":
            return {"result": result, "sub": sub_dict(row)}
        _apply_enrichment(db, row, parsed)
        db.commit()
        updated = db.execute("SELECT * FROM subs WHERE id = ?", (sub_id,)).fetchone()
        return {"result": "found", "excluded": parsed["excluded"], "sub": sub_dict(updated)}
    finally:
        db.close()


@app.post("/api/subs/prefill-uei")
def prefill_ueis():
    """Fill missing UEIs from USAspending's recipient search (free, no quota).
    Makes subsequent SAM enrichment exact (UEI lookup) instead of name search."""
    db = conn()
    try:
        rows = db.execute("SELECT * FROM subs WHERE uei IS NULL OR uei = '' ORDER BY id").fetchall()
        summary = {"prefilled": 0, "no_match": [], "errors": []}
        for row in rows:
            try:
                uei = entity_service.prefill_uei(row["company"])
            except Exception as exc:
                summary["errors"].append(f"{row['company']}: {exc}")
                continue
            if uei:
                db.execute("UPDATE subs SET uei = ? WHERE id = ?", (uei, row["id"]))
                db.commit()
                summary["prefilled"] += 1
            else:
                summary["no_match"].append(row["company"])
        return summary
    finally:
        db.close()


@app.post("/api/subs/enrich-all")
def enrich_all_subs():
    """Enrich every sub without a SAM enrichment record (docs.sam). Sleeps
    between calls, stops cleanly if the API quota runs out (resume by calling
    again after the quota resets — enriched subs are skipped). Subs with a
    prefilled UEI are looked up exactly by UEI; the rest by name."""
    api_key = os.environ.get("SAM_API_KEY")
    if not api_key:
        raise HTTPException(500, "SAM_API_KEY not configured")
    db = conn()
    try:
        rows = db.execute(
            "SELECT * FROM subs WHERE json_extract(docs_json, '$.sam') IS NULL ORDER BY id"
        ).fetchall()
        summary = {"enriched": 0, "not_found": [], "ambiguous": [], "errors": [], "excluded": [],
                   "skipped_already_enriched": db.execute(
                       "SELECT COUNT(*) FROM subs WHERE json_extract(docs_json, '$.sam') IS NOT NULL"
                   ).fetchone()[0],
                   "quota_hit": False}
        for sub, result, parsed in entity_service.enrich_many([dict(r) for r in rows], api_key):
            row = db.execute("SELECT * FROM subs WHERE id = ?", (sub["id"],)).fetchone()
            if result == "found":
                _apply_enrichment(db, row, parsed)
                db.commit()
                summary["enriched"] += 1
                if parsed["excluded"]:
                    summary["excluded"].append(sub["company"])
            elif result == "not_found":
                summary["not_found"].append(sub["company"])
            elif result == "ambiguous":
                summary["ambiguous"].append(sub["company"])
            elif result == "quota":
                summary["quota_hit"] = True
            else:
                summary["errors"].append(f"{sub['company']}: {result}")
        return summary
    finally:
        db.close()


# ---------- Calendar ----------

@app.get("/api/calendar")
def calendar():
    db = conn()
    try:
        items = []
        rows = db.execute(
            "SELECT notice_id, title, agency, response_deadline, stage FROM opportunities "
            "WHERE stage IN (?, ?, ?) AND response_deadline IS NOT NULL "
            "ORDER BY response_deadline",
            ACTIVE_STAGES,
        ).fetchall()
        for row in rows:
            dl = parse_iso(row["response_deadline"])
            submit_by = (dl - timedelta(hours=24)).isoformat() if dl else None
            items.append({
                "kind": "deadline",
                "notice_id": row["notice_id"],
                "title": row["title"],
                "agency": row["agency"],
                "stage": row["stage"],
                "deadline": row["response_deadline"],
                "submit_by": submit_by,
            })

        # Submitted-bid expiry timers (sub price-hold + offer validity) as their
        # own dated calendar entries.
        now = datetime.now(timezone.utc)
        for o in db.execute(
            "SELECT o.notice_id, o.title, o.agency FROM opportunities o "
            "WHERE o.stage = 'submitted'"
        ).fetchall():
            bid = db.execute("SELECT * FROM bids WHERE notice_id = ?", (o["notice_id"],)).fetchone()
            if not bid:
                continue
            pricing_d = json.loads(bid["pricing_json"] or "{}")
            timers = bid_timer_service.compute_timers(pricing_d, bid["submitted_at"], now)
            for t in timers["timers"]:
                label = "Sub price-hold expires" if t["key"] == "sub_price_hold" else "Offer validity ends"
                items.append({
                    "kind": "bid_expiry",
                    "timer_key": t["key"],
                    "notice_id": o["notice_id"],
                    "title": f"{o['title']} — {label}",
                    "agency": o["agency"],
                    "stage": "submitted",
                    "deadline": f"{t['date']}T17:00:00-05:00",
                    "submit_by": None,
                    "status": t["status"],
                    "days_left": t["days_left"],
                })

        items.sort(key=lambda it: it["deadline"] or "")
        return items
    finally:
        db.close()


# ---------- Scheduler: daily Award Watch poll ----------
#
# APScheduler runs the award poll (1 SAM call per submitted bid) + expiry-warning
# notifications once a day in-process. Toggleable via the `award_poll_enabled`
# setting (default on) and the AWARD_POLL_HOUR env var (local hour, default 7).
# It no-ops gracefully when SAM_API_KEY is unset, and a failing run can never
# crash the API — exceptions are swallowed and recorded in settings.

_scheduler = None


def _scheduled_award_poll():
    from backend.award_job import run_award_poll
    db = conn()
    try:
        if get_setting(db, "award_poll_enabled", "1") != "1":
            return
        try:
            res = run_award_poll(db)
            print(f"[award-poll] {res}")
        except Exception as e:  # noqa: BLE001 — scheduler must never die
            set_setting(db, "last_award_job_result",
                        json.dumps({"ok": False, "error": str(e),
                                    "at": datetime.now(timezone.utc).isoformat()}))
            print(f"[award-poll] FAILED: {e}")
    finally:
        db.close()


def _scheduled_dq_cleanup():
    from backend.dq_cleanup_job import run_dq_cleanup
    db = conn()
    try:
        if get_setting(db, "dq_cleanup_enabled", "1") != "1":
            return
        try:
            res = run_dq_cleanup(db)
            print(f"[dq-cleanup] {res}")
        except Exception as e:  # noqa: BLE001 — scheduler must never die
            set_setting(db, "last_dq_cleanup_result",
                        json.dumps({"ok": False, "error": str(e),
                                    "at": datetime.now(timezone.utc).isoformat()}))
            print(f"[dq-cleanup] FAILED: {e}")
    finally:
        db.close()


def _start_scheduler():
    global _scheduler
    if os.environ.get("AWARD_POLL_DISABLE") == "1":
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
    except ImportError:
        print("[scheduler] APScheduler not installed — scheduled jobs disabled")
        return
    hour = int(os.environ.get("AWARD_POLL_HOUR", "7"))
    _scheduler = BackgroundScheduler(daemon=True)
    _scheduler.add_job(_scheduled_award_poll, CronTrigger(hour=hour, minute=30),
                       id="award_poll", replace_existing=True, max_instances=1)
    # DQ retention sweep every 6h, so a contract is purged within ~24-30h of DQ.
    _scheduler.add_job(_scheduled_dq_cleanup, CronTrigger(hour="*/6", minute=15),
                       id="dq_cleanup", replace_existing=True, max_instances=1)
    _scheduler.start()
    print(f"[scheduler] Award Watch poll {hour:02d}:30 local · DQ cleanup every 6h")


def _stop_scheduler():
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None


@app.get("/api/award-poll/status")
def award_poll_status():
    """Scheduler + last-run visibility for the dashboard/Bids page."""
    db = conn()
    try:
        last = get_setting(db, "last_award_job_result")
        return {
            "enabled": get_setting(db, "award_poll_enabled", "1") == "1",
            "scheduler_running": bool(_scheduler and _scheduler.running),
            "last_award_check_at": get_setting(db, "last_award_check_at"),
            "last_result": json.loads(last) if last else None,
        }
    finally:
        db.close()


@app.put("/api/award-poll/enabled")
def set_award_poll_enabled(body: dict):
    db = conn()
    try:
        set_setting(db, "award_poll_enabled", "1" if body.get("enabled") else "0")
        return {"enabled": get_setting(db, "award_poll_enabled") == "1"}
    finally:
        db.close()


# ---------- DQ retention cleanup ----------

@app.get("/api/maintenance/dq-cleanup/status")
def dq_cleanup_status():
    """Retention config + what's pending/last purged."""
    db = conn()
    try:
        buffer_hours = int(get_setting(db, "dq_buffer_hours", "24"))
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=buffer_hours)).isoformat()
        pending = db.execute(
            "SELECT COUNT(*) n FROM opportunities WHERE stage='dq' AND dq_at IS NOT NULL "
            "AND dq_cleaned_at IS NULL AND dq_at < ?", (cutoff,)).fetchone()["n"]
        waiting = db.execute(
            "SELECT COUNT(*) n FROM opportunities WHERE stage='dq' AND dq_at IS NOT NULL "
            "AND dq_cleaned_at IS NULL AND dq_at >= ?", (cutoff,)).fetchone()["n"]
        last = get_setting(db, "last_dq_cleanup_result")
        return {
            "enabled": get_setting(db, "dq_cleanup_enabled", "1") == "1",
            "buffer_hours": buffer_hours,
            "pending_now": pending,          # past buffer, will purge on next run
            "waiting_in_buffer": waiting,    # DQ'd but still inside the grace window
            "last_cleanup_at": get_setting(db, "last_dq_cleanup_at"),
            "last_result": json.loads(last) if last else None,
        }
    finally:
        db.close()


@app.post("/api/maintenance/dq-cleanup")
def run_dq_cleanup_now(dry_run: bool = False):
    """Run the retention sweep on demand (dry_run=true to preview without deleting)."""
    from backend.dq_cleanup_job import run_dq_cleanup
    db = conn()
    try:
        return run_dq_cleanup(db, dry_run=dry_run)
    finally:
        db.close()


@app.put("/api/maintenance/dq-cleanup/config")
def set_dq_cleanup_config(body: dict):
    db = conn()
    try:
        if "enabled" in body:
            set_setting(db, "dq_cleanup_enabled", "1" if body.get("enabled") else "0")
        if body.get("buffer_hours") is not None:
            hrs = max(1, int(body["buffer_hours"]))
            set_setting(db, "dq_buffer_hours", str(hrs))
        return {"enabled": get_setting(db, "dq_cleanup_enabled", "1") == "1",
                "buffer_hours": int(get_setting(db, "dq_buffer_hours", "24"))}
    finally:
        db.close()
