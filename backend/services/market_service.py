"""Market-supply signal: how many small-business suppliers exist for a given
NAICS in a given state, from USAspending (free, no key, no quota).

Used as an automatic sub-readiness signal when the hand-built roster is thin —
"there are 40 small firms doing janitorial in WY, so this is recruitable" even
before you've added any of them to the roster. Results are cached in the
market_supply table with a TTL so the fit-score hot path never calls the API.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import requests

USASPENDING_URL = "https://api.usaspending.gov/api/v2/search/spending_by_award/"
TTL_DAYS = 30
_SAMPLE_CAP = 100  # we count distinct recipients in the most recent N awards


def count_suppliers(naics: str, state: str) -> int:
    """Distinct small-business recipients for NAICS in state over the last 3 FY
    (capped at _SAMPLE_CAP awards). A proxy for 'subs available to recruit'."""
    now = datetime.now(timezone.utc)
    fy = now.year + (1 if now.month >= 10 else 0)
    payload = {
        "filters": {
            "naics_codes": [naics],
            "award_type_codes": ["A", "B", "C", "D"],
            "time_period": [{"start_date": f"{fy - 3}-10-01", "end_date": f"{fy}-09-30"}],
            "place_of_performance_locations": [{"country": "USA", "state": state}],
            "award_amounts": [{"lower_bound": 2000, "upper_bound": 1_000_000}],
        },
        "fields": ["Recipient Name"],
        "limit": _SAMPLE_CAP,
        "page": 1,
    }
    resp = requests.post(USASPENDING_URL, json=payload, timeout=30)
    resp.raise_for_status()
    names = {
        (r.get("Recipient Name") or "").strip().upper()
        for r in resp.json().get("results", [])
        if r.get("Recipient Name")
    }
    return len(names)


def _is_stale(fetched_at: str | None) -> bool:
    if not fetched_at:
        return True
    try:
        dt = datetime.fromisoformat(fetched_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).days >= TTL_DAYS
    except ValueError:
        return True


def load_cache(conn: sqlite3.Connection) -> dict[tuple[str, str], int]:
    """All cached supplier counts keyed by (naics, state)."""
    return {
        (r["naics"], r["state"]): r["supplier_count"]
        for r in conn.execute("SELECT naics, state, supplier_count FROM market_supply")
    }


def refresh_pairs(conn: sqlite3.Connection, pairs: list[tuple[str, str]],
                  cap: int | None = None, force: bool = False) -> int:
    """Fetch + cache supplier counts for (naics, state) pairs that are missing
    or stale. Returns how many were refreshed. cap limits live API calls per
    call so a lazy top-up stays snappy."""
    existing = {
        (r["naics"], r["state"]): r["fetched_at"]
        for r in conn.execute("SELECT naics, state, fetched_at FROM market_supply")
    }
    todo = [
        (n, s) for (n, s) in dict.fromkeys(pairs)
        if n and s and (force or (n, s) not in existing or _is_stale(existing[(n, s)]))
    ]
    if cap is not None:
        todo = todo[:cap]
    now = datetime.now(timezone.utc).isoformat()
    refreshed = 0
    for naics, state in todo:
        try:
            cnt = count_suppliers(naics, state)
        except requests.RequestException:
            continue
        conn.execute(
            "INSERT INTO market_supply (naics, state, supplier_count, fetched_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(naics, state) DO UPDATE SET "
            "supplier_count = excluded.supplier_count, fetched_at = excluded.fetched_at",
            (naics, state, cnt, now),
        )
        refreshed += 1
    if refreshed:
        conn.commit()
    return refreshed
