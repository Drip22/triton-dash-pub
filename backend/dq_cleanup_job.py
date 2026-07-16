"""DQ retention cleanup — purge data + docs for contracts that have sat in the
DQ stage past the buffer window (default 24h).

Called two ways:
  - in-process by the APScheduler job wired in backend.main (every few hours)
  - standalone / cron:  venv/bin/python -m backend.dq_cleanup_job [--hours 24] [--dry-run]

For each opportunity with stage='dq', dq_at older than the buffer, and not yet
cleaned (dq_cleaned_at IS NULL), it:
  - deletes the contract's downloaded files from local/local storage (and the
    now-empty contract folder),
  - deletes its contract_files + sow_parses rows,
  - strips the heavy data off the opportunity (raw_json, description),
  - stamps dq_cleaned_at so it's never reprocessed.

The lightweight opportunity stub (title, agency, dq_reason, stage) is kept so a
later scan won't re-add the same notice as 'new' and re-DQ it. Restoring a
contract out of DQ clears dq_at/dq_cleaned_at (see patch_opportunity), so its
data simply stops being eligible for purge.

Stub retention is not forever: once a DQ'd opp's response deadline is more than
dq_stub_grace_days (default 7) in the past, SAM no longer returns the notice in
scans, so the tombstone has no job left and the row is hard-deleted (child rows
included). The grace window keeps a short amendment extension from resurrecting
a just-purged notice as 'new'. Rows with bid or sub-contract history are never
purged — those are business records.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.db import get_setting, init_db, set_setting

DEFAULT_BUFFER_HOURS = 24
DEFAULT_STUB_GRACE_DAYS = 7

# Where per-contract folders live (contracts/<slug>-<notice_id[:8]>). Defined
# here rather than backend.main so the standalone job doesn't import FastAPI;
# main imports this constant.
CONTRACTS_DIR = Path(
    os.environ.get("TRITON_CONTRACTS_DIR",
                   str(Path(__file__).resolve().parent.parent / "contracts"))
)


def _delete_file(path_str: str) -> int:
    """Delete one file, return bytes freed (0 on miss/error). Best-effort."""
    try:
        p = Path(path_str)
        if p.is_file():
            size = p.stat().st_size
            p.unlink()
            # Remove the per-contract folder if it's now empty. Finder drops
            # .DS_Store into browsed folders; that alone shouldn't keep a
            # purged folder alive.
            try:
                parent = p.parent
                if parent.is_dir():
                    leftovers = list(parent.iterdir())
                    if leftovers and all(x.name == ".DS_Store" for x in leftovers):
                        for x in leftovers:
                            x.unlink()
                        leftovers = []
                    if not leftovers and not any(parent.iterdir()):
                        parent.rmdir()
            except OSError:
                pass
            return size
    except OSError:
        return 0
    return 0


def _contract_folders(notice_id: str, protected: set[str] | None = None) -> list[Path]:
    """Derived contracts folders for a notice (contracts/*-<id8>). Manually named
    folders don't carry the id suffix and are never matched. Folders serving
    as any opportunity's contract_dir override are excluded even if their
    name happens to match the derived pattern."""
    suffix = notice_id[:8]
    if len(suffix) < 8 or not CONTRACTS_DIR.is_dir():
        return []
    out = []
    for d in CONTRACTS_DIR.glob(f"*-{suffix}"):
        if not d.is_dir():
            continue
        if protected and str(d.resolve()) in protected:
            continue
        out.append(d)
    return out


def _protected_dirs(db) -> set[str]:
    """Resolved contract_dir overrides across ALL opportunities — hand-named
    workspace folders the cleanup must never rmtree."""
    out = set()
    for r in db.execute(
        "SELECT contract_dir FROM opportunities WHERE contract_dir IS NOT NULL"
    ).fetchall():
        try:
            out.add(str(Path(r["contract_dir"]).resolve()))
        except OSError:
            pass
    return out


def _delete_contract_folder(notice_id: str, protected: set[str] | None = None) -> int:
    """Remove the contract's derived contracts folder(s) wholesale, including
    untracked leftovers (workup notes, amendment re-fetch duplicates,
    .DS_Store). DQ'd past the buffer means the whole package is dead weight.
    contract_dir override folders are never removed."""
    removed = 0
    try:
        for d in _contract_folders(notice_id, protected):
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    except OSError:
        pass
    return removed


def run_dq_cleanup(db=None, buffer_hours: int | None = None, dry_run: bool = False) -> dict:
    """Purge data/docs for opps DQ'd longer than the buffer. Returns a summary."""
    own = db is None
    db = db or init_db()
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        if buffer_hours is None:
            buffer_hours = int(get_setting(db, "dq_buffer_hours", str(DEFAULT_BUFFER_HOURS)))
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=buffer_hours)).isoformat()

        rows = db.execute(
            "SELECT notice_id, title, dq_at FROM opportunities "
            "WHERE stage = 'dq' AND dq_at IS NOT NULL AND dq_cleaned_at IS NULL "
            "AND dq_at < ?",
            (cutoff,),
        ).fetchall()

        cleaned = files_deleted = parses_deleted = folders_deleted = 0
        bytes_freed = 0
        protected = _protected_dirs(db)
        for r in rows:
            nid = r["notice_id"]
            file_rows = db.execute(
                "SELECT id, path FROM contract_files WHERE notice_id = ?", (nid,)
            ).fetchall()
            if not dry_run:
                for f in file_rows:
                    bytes_freed += _delete_file(f["path"])
                    files_deleted += 1
                folders_deleted += _delete_contract_folder(nid, protected)
                cur = db.execute("DELETE FROM sow_parses WHERE notice_id = ?", (nid,))
                parses_deleted += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
                db.execute("DELETE FROM contract_files WHERE notice_id = ?", (nid,))
                # Strip the heavy data but keep the stub so it won't be re-scanned in.
                db.execute(
                    "UPDATE opportunities SET raw_json = NULL, description = NULL, "
                    "dq_cleaned_at = ? WHERE notice_id = ?",
                    (stamp, nid),
                )
                cleaned += 1
            else:
                files_deleted += len(file_rows)
                folders_deleted += len(_contract_folders(nid, protected))
        # Phase 2: hard-delete DQ stubs whose response deadline is long past.
        # SAM stops returning expired notices, so the re-scan tombstone has no
        # job left. Grace window guards against short amendment extensions;
        # anything with bid/sub-contract history is a business record — kept.
        grace_days = int(get_setting(db, "dq_stub_grace_days", str(DEFAULT_STUB_GRACE_DAYS)))
        deadline_cutoff = (datetime.now(timezone.utc) - timedelta(days=grace_days)).isoformat()
        stub_rows = db.execute(
            "SELECT notice_id FROM opportunities WHERE stage = 'dq' "
            "AND dq_at IS NOT NULL AND dq_at < ? "
            "AND response_deadline IS NOT NULL AND response_deadline < ? "
            "AND notice_id NOT IN (SELECT notice_id FROM bids) "
            "AND notice_id NOT IN (SELECT notice_id FROM sub_contracts)",
            (cutoff, deadline_cutoff),
        ).fetchall()
        stubs_purged = 0
        for r in stub_rows:
            nid = r["notice_id"]
            if not dry_run:
                for f in db.execute(
                    "SELECT path FROM contract_files WHERE notice_id = ?", (nid,)
                ).fetchall():
                    bytes_freed += _delete_file(f["path"])
                    files_deleted += 1
                folders_deleted += _delete_contract_folder(nid, protected)
                for t in ("contract_files", "sow_parses", "workup_runs", "sub_candidates"):
                    db.execute(f"DELETE FROM {t} WHERE notice_id = ?", (nid,))
                db.execute("DELETE FROM opportunities WHERE notice_id = ?", (nid,))
            stubs_purged += 1

        if not dry_run:
            db.commit()
            set_setting(db, "last_dq_cleanup_at", stamp)

        result = {
            "ok": True, "at": stamp, "dry_run": dry_run, "buffer_hours": buffer_hours,
            "eligible": len(rows), "cleaned": cleaned, "files_deleted": files_deleted,
            "folders_deleted": folders_deleted, "stubs_purged": stubs_purged,
            "stub_grace_days": grace_days,
            "parses_deleted": parses_deleted, "bytes_freed": bytes_freed,
        }
        if not dry_run:
            set_setting(db, "last_dq_cleanup_result", json.dumps(result))
        return result
    finally:
        if own:
            db.close()


def main(argv: list[str]) -> int:
    hours = DEFAULT_BUFFER_HOURS
    dry = False
    if "--dry-run" in argv:
        dry = True
    if "--hours" in argv:
        try:
            hours = int(argv[argv.index("--hours") + 1])
        except (ValueError, IndexError):
            print("--hours requires an integer")
            return 1
    res = run_dq_cleanup(buffer_hours=hours, dry_run=dry)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
