"""One gate for every phone alert SharpIQ sends (Nov 1, 2026).

Cole only wants his phone to buzz for the bets he'd actually put real money on. Since Nov 12, 2026
that's Cole's Plays, plus (Nov 13, 2026) his Clay's/Chappy's pool card changes:

  * coles_plays -- every new Cole's Plays pick (research_lab/coles_plays.py), both the pick'em
                   app plays and the best-of-SharpIQ plays it borrows from the top lanes
  * ncaa_pool   -- pool card changes (ncaa_pool/recheck.py): picks added/dropped, keys changed,
                   early-game heads-ups and the Saturday "not locked" reminder

  * sharp_plays -- (Dec 10, 2026) every Sharp Plays line-steam alert except NFL; the link opens
                   the Sharp Plays page to log "got it" (book, stake, odds) or "missed"

Muted (still tracked on paper): prop_board, bet_queue, btb_nfl.
(Nov 1 - Nov 4: huge-EV Bet Queue + BreakTheBank NFL. Nov 4 - Nov 12: Prop Board + Bet Queue.)

Everything else keeps logging and tracking on paper exactly as before; it just doesn't push.

How it's enforced: the workflows no longer hand PUSHOVER_USER_KEY / PUSHOVER_APP_TOKEN to any
job, so the old senders all hit their "no Pushover secrets -> skip" branch. The keys now arrive
as SHARPIQ_PUSH_USER / SHARPIQ_PUSH_TOKEN, which only this module reads, and it only sends for a
source on the allow list. To turn another lane's alerts back on later, add it to ALLOWED (or set
the SHARPIQ_ALERTS env var to a comma list) and route that sender through send().
"""
from __future__ import annotations

import os

import requests

PUSH_URL = "https://api.pushover.net/1/messages.json"
ALLOWED = frozenset({"sharp_plays"})   # Dec 10, 2026: Sharp Plays only (Cole's Plays + pool alerts off)


def allowed() -> frozenset:
    raw = os.getenv("SHARPIQ_ALERTS", "").strip()
    if not raw:
        return ALLOWED
    return frozenset(s.strip() for s in raw.split(",") if s.strip())


def keys() -> tuple[str, str]:
    return os.getenv("SHARPIQ_PUSH_USER", "").strip(), os.getenv("SHARPIQ_PUSH_TOKEN", "").strip()


RECEIPT_URL = "https://api.pushover.net/1/receipts/{}.json"


def send_ack(source: str, title: str, message: str, *, post=requests.post) -> str | None:
    """Dec 21, 2026: a buzz with Pushover's one-tap "Acknowledge" button (emergency priority, but
    set to never repeat: it expires before its first retry; Pushover rejects retry >= 3600).
    Returns the receipt id to poll, or None if it wasn't sent."""
    if source not in allowed():
        print(f"ALERT MUTED ({source}):", title)
        return None
    user, token = keys()
    if not user or not token:
        print(f"ALERT SKIPPED (no SHARPIQ_PUSH keys, {source}):", title)
        return None
    payload = {"token": token, "user": user, "title": title[:250], "message": message[:1024],
               "priority": "2", "retry": "3500", "expire": "3400", "sound": "pushover"}
    try:
        r = post(PUSH_URL, data=payload, timeout=15)
        if getattr(r, "status_code", 500) >= 400:
            print("Pushover ack error:", r.status_code, getattr(r, "text", "")[:300])
            return None
        return (r.json() or {}).get("receipt") or None
    except Exception as exc:
        print("Pushover ack error:", exc)
        return None


def acked(receipt: str, get=requests.get) -> str:
    """'yes' once he tapped Acknowledge, 'expired' when the window closed untapped, else ''."""
    _, token = keys()
    try:
        d = get(RECEIPT_URL.format(receipt), params={"token": token}, timeout=15).json() or {}
    except Exception:
        return ""
    if str(d.get("acknowledged")) == "1":
        return "yes"
    return "expired" if str(d.get("expired")) == "1" else ""


def send(source: str, title: str, message: str, url: str | None = None, *, url_title: str = "Open",
         priority: int = 1, post=requests.post, html: bool = False) -> bool:
    """Push one alert if `source` is allowed. Returns True only when Pushover accepted it."""
    if source not in allowed():
        print(f"ALERT MUTED ({source}):", title)
        return False
    user, token = keys()
    if not user or not token:
        print(f"ALERT SKIPPED (no SHARPIQ_PUSH keys, {source}):", title, "|", message.replace("\n", " | "))
        return False
    payload = {"token": token, "user": user, "title": title[:250], "message": message[:1024],
               "priority": str(priority)}
    if url:
        payload["url"], payload["url_title"] = url, url_title
    if html:   # Dec 21, 2026: Pushover renders <a href> links in the message (one-tap answers)
        payload["html"] = "1"
    try:
        r = post(PUSH_URL, data=payload, timeout=15)
    except requests.RequestException as exc:
        print("Pushover error:", exc)
        return False
    if getattr(r, "status_code", 500) >= 400:
        print("Pushover error:", r.status_code, getattr(r, "text", "")[:300])
        return False
    return True
