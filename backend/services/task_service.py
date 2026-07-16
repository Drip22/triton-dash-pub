"""In-app activity/notification feed.

Every slow task — in-browser (parse SOW, fetch SAM docs, find subs) or autonomous
(daily scan, amendment poll, award poll, dq cleanup) — brackets its work with
start()/done() (or error()). The header notification bell polls these: running
rows show a spinner + "N running", completed rows drive the red unread counter
and a transient toast. Shared by the API and the standalone job scripts.

All helpers take an open sqlite3 connection and commit themselves, so they work
the same from a request handler or a cron job.
"""
from __future__ import annotations

from datetime import datetime, timezone

KEEP_TERMINAL = 100  # prune done/error rows beyond the most recent N


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def start(db, kind: str, label: str, link: str | None = None) -> int:
    """Record a task as running. Returns its id (pass to done()/error())."""
    cur = db.execute(
        "INSERT INTO tasks (kind, label, link, status, started_at) "
        "VALUES (?,?,?, 'running', ?)",
        (kind, label, link, _now()),
    )
    db.commit()
    return cur.lastrowid


def done(db, task_id: int, summary: str | None = None, link: str | None = None) -> None:
    """Mark a running task complete (this is what fires the notification)."""
    if link is None:
        db.execute(
            "UPDATE tasks SET status='done', summary=?, finished_at=? WHERE id=?",
            (summary, _now(), task_id),
        )
    else:
        db.execute(
            "UPDATE tasks SET status='done', summary=?, link=?, finished_at=? WHERE id=?",
            (summary, link, _now(), task_id),
        )
    db.commit()
    _prune(db)


def error(db, task_id: int, message: str | None = None) -> None:
    db.execute(
        "UPDATE tasks SET status='error', summary=?, finished_at=? WHERE id=?",
        (message, _now(), task_id),
    )
    db.commit()
    _prune(db)


def record(db, kind: str, label: str, summary: str | None = None,
           link: str | None = None) -> int:
    """One-shot completed task — for events that finish instantly (no running state)."""
    now = _now()
    cur = db.execute(
        "INSERT INTO tasks (kind, label, link, status, summary, started_at, finished_at) "
        "VALUES (?,?,?, 'done', ?,?,?)",
        (kind, label, link, summary, now, now),
    )
    db.commit()
    _prune(db)
    return cur.lastrowid


def _prune(db) -> None:
    """Keep the table small: drop terminal rows beyond the most recent KEEP_TERMINAL."""
    db.execute(
        "DELETE FROM tasks WHERE status != 'running' AND id NOT IN "
        "(SELECT id FROM tasks WHERE status != 'running' ORDER BY id DESC LIMIT ?)",
        (KEEP_TERMINAL,),
    )
    db.commit()
