"""Verify Claude-subscription OAuth works for SOW parsing.

Run AFTER you've put CLAUDE_CODE_OAUTH_TOKEN in .env:
    venv/bin/python -m backend.check_oauth

Step 1 makes a tiny bearer-auth call (proves the token + identity + beta header
are accepted). Step 2 runs a real SOW parse via the OAuth tool-use path on a
sample file if one is available. Prints PASS/FAIL with the exact error so a
401/403 (token/identity problem) is distinguishable from a 400 (request shape).
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from dotenv import load_dotenv

from backend.db import APP_DIR
from backend.services import sow_service


def main() -> int:
    load_dotenv(APP_DIR / ".env")
    token = sow_service.oauth_token()
    if not token:
        print("FAIL — no CLAUDE_CODE_OAUTH_TOKEN (or ANTHROPIC_OAUTH_TOKEN) in .env")
        print("       Generate one with:  claude setup-token   (needs the claude CLI + a Max/Pro plan)")
        return 1
    print(f"OAuth token found: {token[:16]}… ({len(token)} chars)")

    import anthropic

    # --- Step 1: minimal bearer call ---
    print("\n[1/2] minimal OAuth call …")
    client = anthropic.Anthropic(
        api_key=None, auth_token=token,
        base_url="https://api.anthropic.com",
        default_headers={"anthropic-beta": "oauth-2025-04-20"},
    )
    try:
        r = client.messages.create(
            model=sow_service.MODEL, max_tokens=8,
            system=[{"type": "text", "text": sow_service.CLAUDE_CODE_IDENTITY}],
            messages=[{"role": "user", "content": "Reply with the single word: ok"}],
        )
        print("   PASS — auth accepted. reply:", "".join(
            b.text for b in r.content if getattr(b, "type", None) == "text").strip())
    except anthropic.APIStatusError as e:
        print(f"   FAIL — HTTP {e.status_code}: {str(e)[:280]}")
        if e.status_code in (401, 403):
            print("   → token/identity rejected. Re-run `claude setup-token`; confirm an active Max/Pro plan.")
        return 2
    except Exception as e:  # noqa: BLE001
        print(f"   FAIL — {type(e).__name__}: {str(e)[:280]}")
        return 2

    # --- Step 2: full SOW parse via the OAuth tool-use path ---
    print("\n[2/2] full SOW parse via OAuth …")
    db = sqlite3.connect(APP_DIR / "triton.db")
    db.row_factory = sqlite3.Row
    row = db.execute(
        "SELECT cf.path, o.title, o.agency, o.naics, o.place_of_performance, o.set_aside "
        "FROM contract_files cf JOIN opportunities o ON o.notice_id = cf.notice_id "
        "WHERE lower(cf.path) LIKE '%.pdf' ORDER BY cf.id DESC LIMIT 1"
    ).fetchone()
    db.close()
    if not row or not Path(row["path"]).exists():
        print("   SKIP — no sample PDF on disk to parse (auth already proven in step 1).")
        return 0
    ctx = {k: row[k] for k in ("title", "agency", "naics", "place_of_performance", "set_aside")}
    try:
        res = sow_service.parse_sow([Path(row["path"])], None, ctx)
        print(f"   PASS — parsed '{row['title'][:40]}'")
        print("   phone_pitch:", (res.get("phone_pitch") or "")[:90], "…")
        print("   questions:", len(res.get("capability_questions") or []),
              "| red_flags:", len(res.get("red_flags") or []))
        print("\n✅ OAuth SOW parsing works. Triton will now bill against your Claude subscription.")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"   FAIL — {type(e).__name__}: {str(e)[:280]}")
        print("   → auth works (step 1 passed) but the parse request shape was rejected over OAuth.")
        print("     Tell Claude Code this error; the tool-use path may need an adjustment.")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
