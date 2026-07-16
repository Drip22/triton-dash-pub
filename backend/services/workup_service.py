"""One-button contract workup — a resumable, server-side step pipeline.

Chains the manual per-contract workflow into one background run:
  fetch_docs -> pick_doc -> parse_sow -> autofill_triage -> [GATE] -> comps -> find_subs

State lives in the workup_runs table (steps_json holds a per-step
{status, detail, at}). The pipeline is resumable: each step is skip-if-done, so a
re-POST after an error (or a partial run) picks up from the first non-terminal
step. One active run per notice — starting while a run is in-flight returns the
running state instead of forking a second thread.

This module owns:
  • the pure step bookkeeping (init/resume/gate helpers) — offline-tested,
  • the run-row persistence (load/save/claim),
  • the runner loop, which is handed a dict of step callables by main.py so the
    heavy logic (SAM/Claude/Places) stays in the route layer and isn't imported
    here (no circular import, and the metered work is exercised by the same code
    paths the manual buttons use).
"""
from __future__ import annotations

import json
import traceback
from datetime import datetime, timezone

STEP_ORDER = [
    "fetch_docs",
    "pick_doc",
    "parse_sow",
    "autofill_triage",
    "comps",
    "find_subs",
]

# Terminal step statuses (a resume never re-runs these).
_TERMINAL = ("done", "skipped", "gated")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------- pure step bookkeeping (offline-tested) ----------

def init_steps() -> list[dict]:
    return [{"name": n, "status": "pending", "detail": None, "at": None} for n in STEP_ORDER]


def first_pending_index(steps: list[dict]) -> int | None:
    """Index of the first step that still needs to run (pending, running, or
    error — an error is a retry point). None when every step is terminal."""
    for i, s in enumerate(steps):
        if s.get("status") not in _TERMINAL:
            return i
    return None


def is_running(run: dict | None) -> bool:
    """A run is 'running' while it has no finished_at (set only when the pipeline
    stops: done/error/gate). This also covers the just-claimed window before the
    first step flips to 'running', so a concurrent POST sees it as active."""
    if not run:
        return False
    return run.get("finished_at") is None


def summarize_gate(gate_reasons: list[str], failed_triage: list[str]) -> str:
    """One-line 'why gated' summary for the task feed."""
    parts: list[str] = []
    if gate_reasons:
        parts.append("; ".join(gate_reasons))
    if failed_triage:
        parts.append(f"triage fail: {', '.join(failed_triage)}")
    return "Workup gated: " + (" · ".join(parts) if parts else "disqualifier found")


# ---------- run-row persistence ----------

def load_run(db, notice_id: str) -> dict | None:
    row = db.execute("SELECT * FROM workup_runs WHERE notice_id = ?", (notice_id,)).fetchone()
    if not row:
        return None
    return _row_to_run(row)


def _row_to_run(row) -> dict:
    d = dict(row)
    d["steps"] = json.loads(d.pop("steps_json") or "[]")
    d["gated"] = bool(d.get("gated"))
    return d


def _save_steps(db, notice_id: str, steps: list[dict], *, gated: int | None = None,
                finished: bool = False) -> None:
    sets = ["steps_json = ?"]
    vals: list = [json.dumps(steps)]
    if gated is not None:
        sets.append("gated = ?"); vals.append(gated)
    if finished:
        sets.append("finished_at = ?"); vals.append(_now())
    vals.append(notice_id)
    db.execute(f"UPDATE workup_runs SET {', '.join(sets)} WHERE notice_id = ?", vals)
    db.commit()


def claim_or_get(db, notice_id: str, force: bool) -> tuple[dict, bool]:
    """Return (run, started). If a run is already in-flight, return it with
    started=False (the caller returns it and does NOT spawn a thread). Otherwise
    create/reset a fresh run row (steps reset per force) and return started=True.

    force=True resets every step to pending. force=False keeps terminal steps
    (resume): the runner re-does only pending/error steps, and a prior 'gated'
    run whose gate wasn't forced past stays gated unless the caller passes
    force_past_gate (handled in the runner, which re-opens the gate step).
    """
    # An "active" run is one with finished_at IS NULL — set the moment a claim
    # wins and cleared only when the run stops (done/error/gate). We claim
    # atomically so two near-simultaneous POSTs can't both start a thread: exactly
    # one UPDATE/INSERT flips finished_at to NULL, and changes() tells us who won.
    existing = load_run(db, notice_id)
    now = _now()

    if not existing:
        try:
            db.execute(
                "INSERT INTO workup_runs (notice_id, steps_json, started_at, finished_at, gated) "
                "VALUES (?,?,?,?,0)",
                (notice_id, json.dumps(init_steps()), now, None),
            )
            db.commit()
            return load_run(db, notice_id), True
        except Exception:  # noqa: BLE001 — lost the INSERT race (PK conflict); fall through
            db.rollback()
            existing = load_run(db, notice_id)

    if existing and existing.get("finished_at") is None:
        # Already active (running or just-claimed by a concurrent POST): don't fork.
        existing["running"] = True
        return existing, False

    # Re-run a finished (done / errored / gated) run.
    if force:
        steps = init_steps()
    else:
        steps = (existing["steps"] if existing else None) or init_steps()
        for s in steps:  # re-open error steps so resume retries them
            if s.get("status") == "error":
                s["status"] = "pending"; s["detail"] = None
    # Atomic claim: only succeeds if the row is still finished (finished_at NOT NULL).
    cur = db.execute(
        "UPDATE workup_runs SET steps_json = ?, started_at = ?, finished_at = NULL, gated = 0 "
        "WHERE notice_id = ? AND finished_at IS NOT NULL",
        (json.dumps(steps), now, notice_id),
    )
    db.commit()
    if cur.rowcount == 0:
        # A concurrent POST claimed it first — return its running state, don't fork.
        run = load_run(db, notice_id)
        if run:
            run["running"] = True
        return run, False
    return load_run(db, notice_id), True


# ---------- the runner ----------

def run_pipeline(db_factory, notice_id: str, step_fns: dict, *,
                 force: bool, force_past_gate: bool,
                 task_api, gate_check) -> None:
    """Execute the pipeline to completion (or error/gate). Runs on a background
    thread, so it opens its OWN db connection via db_factory() and closes it.

    step_fns: name -> callable(db, notice_id, force) -> dict. Each returns a
      result dict; a key "skip"=True/"reason" marks the step skipped, "blocked"
      marks it blocked (records error-with-reason and stops). "detail" is a short
      status line stored on the step.
    gate_check: callable(db, notice_id) -> {"gated": bool, "reasons": [...],
      "failed_triage": [...]}. Consulted after autofill_triage.
    task_api: the task_service module (record/error via a 'workup' task row).
    """
    db = db_factory()
    task_row_id = None
    try:
        opp = db.execute("SELECT title FROM opportunities WHERE notice_id = ?",
                         (notice_id,)).fetchone()
        label = f"Workup — {((opp['title'] if opp else None) or 'contract')[:44]}"
        task_row_id = task_api.start(db, "workup", label, f"/bid/{notice_id}")

        run = load_run(db, notice_id)
        steps = run["steps"]
        summary_bits: dict = {}

        while True:
            idx = first_pending_index(steps)
            if idx is None:
                break
            step = steps[idx]
            name = step["name"]

            # GATE lives between autofill_triage and comps.
            if name == "comps" and not force_past_gate:
                gate = gate_check(db, notice_id)
                if gate.get("gated"):
                    # mark comps + find_subs as gated (not run)
                    for s in steps[idx:]:
                        s["status"] = "gated"
                        s["detail"] = "blocked by gate"
                        s["at"] = _now()
                    _save_steps(db, notice_id, steps, gated=1, finished=True)
                    msg = summarize_gate(gate.get("reasons", []), gate.get("failed_triage", []))
                    task_api.done(db, task_row_id, msg, f"/bid/{notice_id}")
                    return

            step["status"] = "running"; step["at"] = _now(); step["detail"] = None
            _save_steps(db, notice_id, steps)
            try:
                res = step_fns[name](db, notice_id, force) or {}
            except Exception as e:  # noqa: BLE001 — record + stop, resumable later
                step["status"] = "error"
                step["detail"] = f"{type(e).__name__}: {e}"[:300]
                step["at"] = _now()
                _save_steps(db, notice_id, steps, finished=True)
                task_api.error(db, task_row_id,
                               f"Workup failed at {name}: {step['detail']}")
                traceback.print_exc()
                return

            if res.get("blocked"):
                step["status"] = "error"
                step["detail"] = f"blocked: {res.get('reason', 'cannot proceed')}"[:300]
                step["at"] = _now()
                _save_steps(db, notice_id, steps, finished=True)
                task_api.error(db, task_row_id,
                               f"Workup blocked at {name}: {res.get('reason', '')}")
                return

            step["status"] = "skipped" if res.get("skip") else "done"
            step["detail"] = res.get("detail")
            step["at"] = _now()
            for k, v in (res.get("summary") or {}).items():
                summary_bits[k] = v
            _save_steps(db, notice_id, steps)

        _save_steps(db, notice_id, steps, finished=True)
        task_api.done(db, task_row_id, _final_summary(summary_bits), f"/bid/{notice_id}")
    except Exception as e:  # noqa: BLE001 — never let the thread die silently
        traceback.print_exc()
        if task_row_id is not None:
            try:
                task_api.error(db, task_row_id, f"Workup crashed: {e}")
            except Exception:  # noqa: BLE001
                pass
    finally:
        # ALWAYS clear the active flag (finished_at) so a crash can't wedge the
        # button — a future POST can then resume/re-run. No-op if already finished.
        try:
            row = db.execute(
                "SELECT finished_at FROM workup_runs WHERE notice_id = ?", (notice_id,)).fetchone()
            if row is not None and row["finished_at"] is None:
                db.execute("UPDATE workup_runs SET finished_at = ? WHERE notice_id = ?",
                           (_now(), notice_id))
                db.commit()
        except Exception:  # noqa: BLE001
            pass
        db.close()


def _final_summary(bits: dict) -> str:
    parts = ["Workup:"]
    if bits.get("parsed"):
        parts.append("parsed,")
    if "triage_auto" in bits:
        parts.append(f"triage {bits['triage_auto']}/8 auto,")
    if "comps" in bits:
        parts.append(f"{bits['comps']} comps,")
    if "subs" in bits:
        parts.append(f"{bits['subs']} subs")
    text = " ".join(parts).rstrip(",")
    return text if text != "Workup:" else "Workup complete"
