"""Notifications for Award Watch — poll-then-notify (SAM has no push/webhook).

Two optional channels, configured in the settings table and read at send time:
  - Discord webhook  (settings key: notify_discord_webhook)
  - Email via SMTP   (settings keys: notify_smtp_host/port/user/pass/from/to,
                      notify_email_enabled)

If neither is configured, send_notification() is a no-op that returns
{"sent": [], "skipped": "no channel configured"} — the dashboard remains the
only surface, which is the documented default. Every send is best-effort: a
failing channel is reported, never raised, so a bad webhook can't crash the poll.
"""
from __future__ import annotations

import json
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any

import requests

# settings keys this module reads
KEYS = [
    "notify_discord_webhook",
    "notify_email_enabled",
    "notify_smtp_host", "notify_smtp_port", "notify_smtp_user",
    "notify_smtp_pass", "notify_smtp_from", "notify_smtp_to",
]


def load_config(get_setting, db) -> dict[str, Any]:
    """Read notification settings into a plain dict (pass main.get_setting + db)."""
    cfg = {k: get_setting(db, k) for k in KEYS}
    cfg["discord_enabled"] = bool((cfg.get("notify_discord_webhook") or "").strip())
    cfg["email_enabled"] = (cfg.get("notify_email_enabled") == "1") and bool(
        (cfg.get("notify_smtp_host") or "").strip()
        and (cfg.get("notify_smtp_to") or "").strip()
    )
    cfg["any_enabled"] = cfg["discord_enabled"] or cfg["email_enabled"]
    return cfg


def _redact(cfg: dict) -> dict:
    """For the settings GET — never echo the SMTP password or the full webhook."""
    out = dict(cfg)
    if out.get("notify_smtp_pass"):
        out["notify_smtp_pass"] = "********"
    wh = out.get("notify_discord_webhook") or ""
    if wh:
        out["notify_discord_webhook"] = wh[:40] + "…" if len(wh) > 40 else wh
    return out


def _send_discord(webhook: str, title: str, body: str, timeout: int = 15) -> None:
    content = f"**{title}**\n{body}"
    resp = requests.post(webhook, json={"content": content[:1900]}, timeout=timeout)
    if resp.status_code >= 300:
        raise RuntimeError(f"discord HTTP {resp.status_code}: {resp.text[:120]}")


def _send_email(cfg: dict, title: str, body: str, timeout: int = 20) -> None:
    msg = EmailMessage()
    msg["Subject"] = title
    msg["From"] = cfg.get("notify_smtp_from") or cfg.get("notify_smtp_user")
    msg["To"] = cfg.get("notify_smtp_to")
    msg.set_content(body)
    host = cfg["notify_smtp_host"]
    port = int(cfg.get("notify_smtp_port") or 587)
    user = cfg.get("notify_smtp_user")
    pw = cfg.get("notify_smtp_pass")
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context()) as s:
            if user:
                s.login(user, pw or "")
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=timeout) as s:
            s.starttls(context=ssl.create_default_context())
            if user:
                s.login(user, pw or "")
            s.send_message(msg)


def send_notification(cfg: dict, title: str, body: str) -> dict:
    """Fan a message out to every configured channel. Returns
    {sent: [...], errors: [...], skipped: str|None}. Never raises."""
    if not cfg.get("any_enabled"):
        return {"sent": [], "errors": [], "skipped": "no channel configured"}
    sent: list[str] = []
    errors: list[str] = []
    if cfg.get("discord_enabled"):
        try:
            _send_discord(cfg["notify_discord_webhook"], title, body)
            sent.append("discord")
        except Exception as e:  # noqa: BLE001 — best effort
            errors.append(f"discord: {e}")
    if cfg.get("email_enabled"):
        try:
            _send_email(cfg, title, body)
            sent.append("email")
        except Exception as e:  # noqa: BLE001 — best effort
            errors.append(f"email: {e}")
    return {"sent": sent, "errors": errors, "skipped": None}
