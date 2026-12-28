"""The old way, on paper (Dec 28, 2026): what if the order had been left sitting on Kalshi?

Live orders now buy right away or not at all. For comparison this keeps the pre-Dec 28 rule on paper:
a limit order at the alert's max price (no fee adjustment) that waits until an hour before the game.
Kalshi's public trade tape decides whether it would have filled, on clear evidence only (same rule as
research_lab/price_bump.py: trades exactly at our price count as unfilled). Never places anything.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta
from pathlib import Path

from sharp_auto import core

LEDGER = core.DATA_DIR / "old_way.csv"
FIELDS = ["play_id", "placed_at", "expires_at", "starts", "ticker", "side", "pick", "game", "league", "market",
          "price", "contracts", "status", "cost", "pl", "settled_at"]


def load(path: Path | None = None) -> list[dict]:
    return core.load(path or LEDGER)


def save(rows: list[dict], path: Path | None = None) -> None:
    p = path or LEDGER
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows({k: r.get(k, "") for k in FIELDS} for r in rows)


def record(rows: list[dict], new: list[dict], now: datetime) -> int:
    """One paper order for every new play that had a Kalshi market."""
    seen, n = {r["play_id"] for r in rows}, 0
    for r in new:
        price = core.limit_price(core.f(r.get("target_prob"), 0.0))
        expires = core.order_expiry(core.parse_dt(r["starts"]), now)
        if not r.get("ticker") or r["play_id"] in seen or not price or not expires:
            continue
        rows.append({"play_id": r["play_id"], "placed_at": core.iso(now), "expires_at": core.iso(expires),
                     "starts": r["starts"], "ticker": r["ticker"], "side": r["side"], "pick": r["kalshi_pick"],
                     "game": r["game"], "league": r["league"], "market": r["market"], "price": price,
                     "contracts": core.size_for(price), "status": "waiting"})
        n += 1
    return n


def update(rows: list[dict], kalshi, now: datetime) -> None:
    from research_lab.price_bump import MAKER_RATE, TAKER_RATE, evidence, fee, tape
    for r in rows:
        exp = core.parse_dt(r.get("expires_at"))
        if r.get("status") != "waiting" or not exp or now < exp + timedelta(minutes=5):
            continue
        placed, p, n = core.parse_dt(r["placed_at"]), core.f(r["price"]), core.f(r["contracts"])
        how = evidence(tape(kalshi, r["ticker"], placed, exp), r["side"], p, n, placed, exp)
        if how in {"through", "offer"}:
            r.update(status="open", cost=round(p * n + fee(p, n, MAKER_RATE if how == "through" else TAKER_RATE), 2))
        else:
            r["status"] = "unfilled"
    due = [r for r in rows if r.get("status") == "open" and (core.parse_dt(r["starts"]) or now) < now]
    markets = kalshi.markets(sorted({r["ticker"] for r in due})) if due else {}
    for r in due:
        result = str((markets.get(r["ticker"]) or {}).get("result") or "").lower()
        n, cost = core.f(r["contracts"]), core.f(r["cost"])
        if result in {"yes", "no"}:
            won = result == r["side"].lower()
            r.update(status="won" if won else "lost", pl=round(n - cost if won else -cost, 2), settled_at=core.iso(now))
        elif result in {"void", "voided", "canceled", "cancelled"}:
            r.update(status="void", pl=0.0, settled_at=core.iso(now))


def summary(rows: list[dict]) -> dict:
    done = [r for r in rows if r.get("status") in {"won", "lost"}]
    return {"orders": len(rows), "filled": sum(r.get("status") in {"open", "won", "lost", "void"} for r in rows),
            "won": sum(r["status"] == "won" for r in done), "lost": sum(r["status"] == "lost" for r in done),
            "pl": round(sum(core.f(r.get("pl"), 0.0) for r in done), 2)}
