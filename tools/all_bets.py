"""Every Sharp Plays alert since Dec 21, 2026 with what happened to it -- for the tracker's "All Bets" tab.

python3 tools/all_bets.py            -> JSON list of rows (one per alert), oldest first

One row per alert: the alert itself (time, sport, type, play, tier, max price, fair, line move), what
Kalshi did (status, line, price, stake, P/L), what Cole did by hand (book, status, price, stake, P/L
as logged in SharpIQ), the paper result, CLV, and why Kalshi skipped it. Nothing is bet or written here.
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
ET = ZoneInfo("America/New_York")
START_DAY = "2026-12-21"
LEAGUE = {"NCAA": "NCAAF"}
MARKET = {"total": "Total", "spread": "Spread", "ml": "Moneyline"}


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _dt(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(ET)
    except (TypeError, ValueError):
        return None


def _pct(p):
    return None if p is None else round(p, 4)


def kalshi_view(orders: list[dict]) -> dict:
    """Summarize every Kalshi row for one play."""
    if not orders:
        return {"status": "Not tried", "note": ""}
    live = [o for o in orders if o.get("mode") == "live"]
    rows = live or orders
    placed = [o for o in rows if o.get("status") not in {"skipped", "rejected"}]
    if placed:
        o = placed[-1]
        filled, n = _f(o.get("filled")) or 0, _f(o.get("contracts")) or 0
        cost, fee = _f(o.get("cost")) or 0, _f(o.get("fee")) or 0
        st = o.get("status")
        if filled > 0:
            status = "Filled" if filled >= n else f"Partial ({filled:g}/{n:g})"
        elif st == "resting":
            status = "Order open"
        else:
            status = "Unfilled"
        return {"status": status, "line": o.get("kalshi_pick") or "", "price": _pct(cost / filled if filled else _f(o.get("price"))),
                "stake": round(cost + fee, 2) if filled else None,
                "pl": _f(o.get("pl")) if st in {"won", "lost", "void"} else None,
                "result": {"won": "Win", "lost": "Loss", "void": "Push"}.get(st, "Pending" if filled else ""),
                "note": "" if filled or st == "resting" else "order expired unfilled"}
    o = rows[-1]
    note = str(o.get("note") or "")
    status = "Rejected" if o.get("status") == "rejected" else ("Not on Kalshi" if "not on Kalshi" in note or
                                                                "no Kalshi line" in note else "Price too high" if "price was too high" in note else
                                                                "B play (no bet)" if note.startswith("B play") else "Skipped")
    return {"status": status, "note": note[:80]}


def main() -> list[dict]:
    from research_lab import sharp_plays as sp
    from research_lab import sharp_bets as sb
    plays = [p for p in sp.load() if (_dt(p.get("alert_time")) or datetime.min.replace(tzinfo=ET)).strftime("%Y-%m-%d") >= START_DAY]
    orders: dict[str, list[dict]] = {}
    auto = ROOT / "sharp_auto" / "data" / "orders.csv"
    if auto.exists():
        for o in csv.DictReader(auto.open(newline="", encoding="utf-8")):
            if o.get("play_id"):
                orders.setdefault(o["play_id"], []).append(o)
    hand = {b["play_id"]: b for b in sb.latest(sb.load_bets()).values() if not b.get("auto")}
    results = sb.load_results()
    out = []
    for p in sorted(plays, key=lambda r: r.get("alert_time") or ""):
        a, start = _dt(p["alert_time"]), _dt(p.get("game_start"))
        k = kalshi_view(orders.get(p["play_id"], []))
        h = hand.get(p["play_id"])
        hr = results.get(h["bet_id"]) if h else None
        hand_status = "" if not h else ("Got it" if h.get("action") == "took" else "Tried, missed")
        hand_pl = hr.get("pl") if hr else None
        bets = [x for x in (k.get("pl"), hand_pl) if x is not None]
        any_bet = k["status"].startswith(("Filled", "Partial")) or hand_status == "Got it"
        if hr:
            result = {"won": "Win", "lost": "Loss", "void": "Push"}.get(hr.get("status"), "Pending")
        else:
            result = k.get("result") or ("Pending" if any_bet else "")
        out.append({
            "date": a.strftime("%Y-%m-%d"), "alert": a.strftime("%-I:%M %p"),
            "start": start.strftime("%-I:%M %p") if start else "", "sport": LEAGUE.get(p["league"], p["league"]),
            "type": MARKET.get(p["market"], p["market"]), "play": p["pick"], "game": p["game"], "tier": sp.tier(p),
            "max_price": _pct(1 / _f(p["target_decimal"])) if _f(p.get("target_decimal")) else None,
            "fair": _f(p.get("fair_prob")), "move": p.get("move", ""),
            "kalshi_status": k["status"], "kalshi_line": k.get("line", ""), "kalshi_price": k.get("price"),
            "kalshi_stake": k.get("stake"),
            "hand_book": (h.get("book") or "") if h and h.get("action") == "took" else ("" if not h else "Novig"),
            "hand_status": hand_status,
            "hand_price": _pct(1 / _f(h["decimal"])) if h and _f(h.get("decimal")) else None,
            "hand_stake": _f(h.get("stake")) if h and h.get("action") == "took" else None,
            "result": result, "profit": round(sum(bets), 2) if bets else None,
            "paper_result": {"won": "Win", "lost": "Loss", "void": "Push", "open": "Pending"}.get(p["status"], p["status"]),
            "clv_pts": None if _f(p.get("clv")) is None else round(_f(p["clv"]) * 100, 1),
            "late_novig": any(o.get("late_novig") == "1" for o in orders.get(p["play_id"], [])),
            "notes": k.get("note", ""), "play_id": p["play_id"]})
    return out


if __name__ == "__main__":
    print(json.dumps(main(), indent=1))
