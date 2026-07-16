"""SQLite connection + schema for the Triton Platform.

Plain sqlite3, no ORM — single-user local tool. All JSON-ish columns are
TEXT holding JSON strings; helpers in main.py (de)serialize at the edge.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
DB_PATH = APP_DIR / "triton.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS opportunities (
    notice_id            TEXT PRIMARY KEY,
    title                TEXT,
    agency               TEXT,
    naics                TEXT,
    psc                  TEXT,
    set_aside            TEXT,
    notice_type          TEXT,
    posted_date          TEXT,
    response_deadline    TEXT,
    place_of_performance TEXT,
    sam_url              TEXT,
    description          TEXT,
    tier                 TEXT NOT NULL DEFAULT 'unknown',   -- tier1/tier2/unknown
    instrument_type      TEXT NOT NULL DEFAULT 'unknown',   -- rfq/rfp/combined/unknown
    stage                TEXT NOT NULL DEFAULT 'new',       -- new/triage/bid/drafting/submitted/won/lost/dq
    dq_reason            TEXT,
    raw_json             TEXT,
    first_seen           TEXT,
    last_seen            TEXT,
    flags_json           TEXT NOT NULL DEFAULT '{}',
    notice_body_raw      TEXT,                        -- immutable raw SAM notice description; never overwritten by a summary
    site_visit_json      TEXT NOT NULL DEFAULT '{}'   -- unified site-visit record {status,source,date,rsvp_by,mandatory,text}
);
CREATE INDEX IF NOT EXISTS idx_opp_stage ON opportunities(stage);
CREATE INDEX IF NOT EXISTS idx_opp_deadline ON opportunities(response_deadline);

CREATE TABLE IF NOT EXISTS bids (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    notice_id     TEXT UNIQUE NOT NULL REFERENCES opportunities(notice_id),
    triage_json   TEXT NOT NULL DEFAULT '{}',
    pricing_json  TEXT NOT NULL DEFAULT '{}',
    comps_json    TEXT NOT NULL DEFAULT '[]',
    proposal_path TEXT,
    submitted_at  TEXT,
    outcome       TEXT,
    debrief_notes TEXT
);

CREATE TABLE IF NOT EXISTS subs (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    company                 TEXT NOT NULL,
    naics                   TEXT,            -- comma list
    status                  TEXT NOT NULL DEFAULT 'identified',  -- identified/contacted/engaged/active
    uei                     TEXT,
    cage                    TEXT,
    poc_name                TEXT,
    email                   TEXT,
    phone                   TEXT,
    awards_3yr              INTEGER,
    awards_value_3yr        REAL,
    notes                   TEXT,
    location                TEXT,
    sse_verified            INTEGER NOT NULL DEFAULT 0,
    sse_verified_date       TEXT,
    exclusions_checked_date TEXT,
    vetting_json            TEXT NOT NULL DEFAULT '{}',
    coi_expiry              TEXT,
    docs_json               TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS comps (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    naics        TEXT,
    psc          TEXT,
    agency       TEXT,
    place        TEXT,
    recipient    TEXT,
    amount       REAL,
    period_start TEXT,
    period_end   TEXT,
    source       TEXT,    -- usaspending / fpds
    award_id     TEXT,
    url          TEXT,    -- deep link to the award record
    fetched_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_comps_naics ON comps(naics);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS saved_searches (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT UNIQUE NOT NULL,
    config_json TEXT NOT NULL,
    created_at  TEXT,
    updated_at  TEXT
);

-- Many-to-many: which subs are linked to which opportunities (a bid's team)
CREATE TABLE IF NOT EXISTS sub_contracts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    sub_id     INTEGER NOT NULL,
    notice_id  TEXT NOT NULL,
    role       TEXT,            -- optional free text (e.g. "primary crew", "backup")
    created_at TEXT,
    UNIQUE(sub_id, notice_id)
);
CREATE INDEX IF NOT EXISTS idx_sub_contracts_notice ON sub_contracts(notice_id);
CREATE INDEX IF NOT EXISTS idx_sub_contracts_sub ON sub_contracts(sub_id);

-- Cache of "how many small-biz suppliers exist" per NAICS+state (USAspending),
-- used as an automatic sub-readiness signal when the roster is thin.
CREATE TABLE IF NOT EXISTS market_supply (
    naics          TEXT NOT NULL,
    state          TEXT NOT NULL,
    supplier_count INTEGER NOT NULL DEFAULT 0,
    fetched_at     TEXT,
    PRIMARY KEY (naics, state)
);

-- Files attached to a contract (SOW + attachments). Stored on disk under the
-- contracts folder, organized per contract; this table is the index.
CREATE TABLE IF NOT EXISTS contract_files (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    notice_id   TEXT NOT NULL,
    filename    TEXT NOT NULL,
    path        TEXT NOT NULL,       -- absolute path in the contracts folder
    size_bytes  INTEGER,
    kind        TEXT,                -- sow / attachment / other
    source      TEXT,                -- manual / sam
    uploaded_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_contract_files_notice ON contract_files(notice_id);

-- Cached SOW parse result per contract (sub-outreach packet + red flags)
CREATE TABLE IF NOT EXISTS sow_parses (
    notice_id   TEXT PRIMARY KEY,
    result_json TEXT NOT NULL,
    source_file TEXT,
    parsed_at   TEXT
);

-- AI subcontractor finder results per contract (Google Places + Claude rank +
-- SAM vet). Cached so re-opening a bid doesn't re-spend Places/Claude/SAM calls.
CREATE TABLE IF NOT EXISTS sub_candidates (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    notice_id    TEXT NOT NULL,
    rank         INTEGER,
    name         TEXT,
    city         TEXT,
    state        TEXT,
    phone        TEXT,
    website      TEXT,
    why_fit      TEXT,
    in_sam       INTEGER,   -- 1 / 0 / NULL(unknown)
    excluded     INTEGER,   -- 1 / 0 / NULL(unknown)
    rating       REAL,
    rating_count INTEGER,
    created_at   TEXT,
    contacted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sub_candidates_notice ON sub_candidates(notice_id);

-- In-app activity feed: every slow task (in-browser or autonomous) tracked from
-- running -> done/error. Powers the header notification bell: running tasks show
-- a spinner, completed ones a red unread counter + a transient toast.
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT,                              -- scan / amendment / award / dq / sow_parse / sam_docs / find_subs / ...
    label       TEXT NOT NULL,                     -- "Parse SOW — Cape Fear Locks & Dams"
    link        TEXT,                              -- e.g. /bid/{notice_id}
    status      TEXT NOT NULL DEFAULT 'running',   -- running / done / error
    summary     TEXT,                              -- completion detail: "8 red flags" / "27 new contracts"
    started_at  TEXT,
    finished_at TEXT,
    read_at     TEXT                               -- when the user saw the completion
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_id ON tasks(id DESC);
"""


def get_conn(db_path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path | None = None) -> sqlite3.Connection:
    conn = get_conn(db_path)
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive migrations for DBs created before a column existed."""
    sub_cols = {r["name"] for r in conn.execute("PRAGMA table_info(subs)")}
    if "location" not in sub_cols:
        conn.execute("ALTER TABLE subs ADD COLUMN location TEXT")
    if "state" not in sub_cols:
        conn.execute("ALTER TABLE subs ADD COLUMN state TEXT")  # standardized 2-letter
    comp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(comps)")}
    if "url" not in comp_cols:
        conn.execute("ALTER TABLE comps ADD COLUMN url TEXT")
    # source_url: which SAM resourceLink a file was auto-downloaded from (dedupe key)
    cf_cols = {r["name"] for r in conn.execute("PRAGMA table_info(contract_files)")}
    if "source_url" not in cf_cols:
        conn.execute("ALTER TABLE contract_files ADD COLUMN source_url TEXT")
    # Amendment (SF30) watch fields on opportunities
    opp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(opportunities)")}
    if "amendment_flag" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN amendment_flag INTEGER NOT NULL DEFAULT 0")
    if "amendment_note" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN amendment_note TEXT")
    if "amendment_checked_at" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN amendment_checked_at TEXT")
    # Last amendment note we sent a notification for — dedupes the Discord alert
    # so a standing change isn't re-pinged every daily poll (re-pings on a NEW change).
    if "amendment_notified_note" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN amendment_notified_note TEXT")
    # Solicitation number — needed to poll SAM for an Award Notice by solnum.
    # Not always present in the scanned raw_json, so it gets its own column.
    if "solicitation_number" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN solicitation_number TEXT")
    # Award Watch fields on bids (the daily award poll writes here)
    bid_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bids)")}
    if "award_detected" not in bid_cols:
        conn.execute("ALTER TABLE bids ADD COLUMN award_detected INTEGER NOT NULL DEFAULT 0")
    if "award_json" not in bid_cols:
        # Captured award data: awardee, amount, date, link, source, detected_at
        conn.execute("ALTER TABLE bids ADD COLUMN award_json TEXT NOT NULL DEFAULT '{}'")
    if "award_checked_at" not in bid_cols:
        conn.execute("ALTER TABLE bids ADD COLUMN award_checked_at TEXT")
    if "award_notified_at" not in bid_cols:
        # Set once we've fired a notification for this award, so we don't re-spam.
        conn.execute("ALTER TABLE bids ADD COLUMN award_notified_at TEXT")
    if "expiry_notified_json" not in bid_cols:
        # Map of timer-key -> ISO date last notified, to dedupe expiry alerts.
        conn.execute("ALTER TABLE bids ADD COLUMN expiry_notified_json TEXT NOT NULL DEFAULT '{}'")
    # DQ retention: when an opp entered the DQ stage, and when its data/docs were
    # purged. The cleanup job deletes docs + heavy data 24h after dq_at.
    if "dq_at" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN dq_at TEXT")
        # Backfill existing DQ rows to 'now' so nothing is purged instantly on the
        # first run — every currently-DQ'd contract gets the full 24h grace window
        # from the moment this migration applies.
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("UPDATE opportunities SET dq_at = ? WHERE stage = 'dq' AND dq_at IS NULL", (now,))
    if "dq_cleaned_at" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN dq_cleaned_at TEXT")
    # Site visit: preserve the raw notice body separately so a later summary can't
    # wipe it, and hold the extracted structured site-visit record.
    if "notice_body_raw" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN notice_body_raw TEXT")
    if "site_visit_json" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN site_visit_json TEXT NOT NULL DEFAULT '{}'")
    # Star/favorite — user-pinned opportunities, sorted to the top of their
    # pipeline column regardless of sort mode.
    if "starred" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN starred INTEGER NOT NULL DEFAULT 0")
    # Per-contract folder override: absolute path of a hand-named workspace
    # folder. When set, doc fetches/uploads land there instead of the derived
    # contracts/<slug>-<id8> folder, and DQ cleanup never rmtrees it.
    if "contract_dir" not in opp_cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN contract_dir TEXT")
    # Sub candidate "contacted" check-off — when the operator has called/emailed a
    # candidate, so re-opening the finder never suggests double-contacting.
    sc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sub_candidates)")}
    if "contacted_at" not in sc_cols:
        conn.execute("ALTER TABLE sub_candidates ADD COLUMN contacted_at TEXT")
    # One-button workup pipeline: one run row per notice, resumable. steps_json
    # holds the per-step state array [{name,status,detail,at}], gated flags a
    # gate stop. Additive table (CREATE IF NOT EXISTS is safe to run every boot).
    conn.execute(
        "CREATE TABLE IF NOT EXISTS workup_runs ("
        "  notice_id   TEXT PRIMARY KEY,"
        "  steps_json  TEXT NOT NULL DEFAULT '[]',"
        "  started_at  TEXT,"
        "  finished_at TEXT,"
        "  gated       INTEGER NOT NULL DEFAULT 0"
        ")"
    )


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
