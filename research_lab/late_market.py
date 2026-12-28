"""Buy-the-misses-at-market test for the Sharp Plays Kalshi orders (Dec 27, 2026). PAPER ONLY.

If a Kalshi limit order is still unfilled when it expires (normally an hour before the game), what if
we just paid the market price then? It never touches the live orders:
  1. SNAPSHOT: the first round after an order's expiry and before its game, read Kalshi's real order
     book and work out what our bet would cost right then (walking the offers, taker fee included).
     Sized like the live bets: risk $5 at 50% or less, bet to win $5 above it.
  2. DECIDE: once the live job confirms the real order's fate, a filled order is dropped
     ("not_needed") and an unfilled one becomes a paper bet at the snapshot price.
  3. SETTLE from Kalshi's official result.
Prices are only ever taken live, never filled in afterwards, so a missed snapshot is simply left out.
clv = Pinnacle's closing probability minus the price paid (before fees), at the alert's line. Kalshi's
line can be a half point better than the alert's, so this errs slightly against the test.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path

from research_lab import config
from research_lab.ledger import _atomic_write_text, iso, parse_dt
from research_lab.price_bump import ORDERS, _f, _read, _record
from research_lab.public_data import PublicDataError
from sharp_auto.core import size_for, taker_fee

DIR = "LATE_MARKET"
FIELDS = ["client_order_id", "play_id", "snapshot_at", "mins_to_start", "starts", "ticker", "side", "pick", "game",
          "league", "market", "fair", "limit_price", "price", "contracts", "cost", "clv", "status", "pl", "settled_at"]


def path(base: Path | None = None) -> Path:
    return Path(base or config.DATA_DIR) / DIR / "orders.csv"


def load(base: Path | None = None) -> list[dict]:
    return _read(path(base))


def save(rows: list[dict], base: Path | None = None) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in FIELDS})
    p = path(base)
    p.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(p, buf.getvalue())


def quote(asks: list[tuple[float, float]]) -> tuple[float, int, float] | None:
    """(average price, contracts, cost with fee) to buy our bet from these offers, or None if too few."""
    if not asks:
        return None
    n = size_for(asks[0][0])
    left, paid = float(n), 0.0
    for p, size in asks:
        take = min(left, size)
        paid += take * p
        left -= take
        if left <= 1e-9:
            break
    if n < 1 or left > 1e-9:
        return None
    avg = paid / n
    return round(avg, 4), n, round(paid + taker_fee(avg, n), 2)


def update(now: datetime, base: Path | None = None, *, kalshi, orders_path: Path | None = None) -> dict:
    base = Path(base or config.DATA_DIR)
    rows = load(base)
    before = [dict(r) for r in rows]
    orders = {o["client_order_id"]: o for o in _read(orders_path or ORDERS)}
    plays = {p["play_id"]: p for p in _read(base / "SHARP_PLAYS" / "plays.csv")}
    seen = {r["client_order_id"] for r in rows}
    info: dict = {"snapshots": 0, "settled": 0, "errors": []}
    for o in orders.values():
        exp, start = parse_dt(o.get("expires_at")), parse_dt(o.get("starts"))
        if (o["client_order_id"] in seen or o.get("mode") != "live" or o.get("style") == "now" or not o.get("order_id") or not o.get("ticker")
                or o.get("status") not in {"resting", "expired"} or (_f(o.get("filled"), 0.0) or 0) > 0
                or not exp or not start or not (exp <= now < start)):
            continue
        try:
            got = quote(kalshi.orderbook(o["ticker"]).asks(str(o["side"]).upper()))
        except PublicDataError as exc:                 # try again next round, if the game hasn't started
            info["errors"].append(str(exc)[:100])
            continue
        price, n, cost = got or ("", "", "")
        rows.append({"client_order_id": o["client_order_id"], "play_id": o["play_id"], "snapshot_at": iso(now),
                     "mins_to_start": round((start - now).total_seconds() / 60), "starts": o["starts"],
                     "ticker": o["ticker"], "side": str(o["side"]).upper(), "pick": o.get("kalshi_pick") or o["pick"],
                     "game": o["game"], "league": o["league"], "market": o["market"],
                     "fair": plays.get(o["play_id"], {}).get("fair_prob", ""), "limit_price": o["price"],
                     "price": price, "contracts": n, "cost": cost, "status": "pending" if got else "no_offer"})
        info["snapshots"] += 1
    for r in rows:
        o, p = orders.get(r["client_order_id"], {}), plays.get(r["play_id"], {})
        if r["status"] == "pending":
            if (_f(o.get("filled"), 0.0) or 0) > 0:
                r["status"] = "not_needed"
            elif o.get("status") == "expired":
                r["status"] = "open"
        close, price = _f(p.get("close_prob")), _f(r.get("price"))
        if close is not None and price is not None:
            r["clv"] = round(close - price, 4)
    due = [r for r in rows if r["status"] == "open" and (parse_dt(r["starts"]) or now) < now]
    markets = kalshi.markets(sorted({r["ticker"] for r in due})) if due else {}
    for r in due:
        result = str((markets.get(r["ticker"]) or {}).get("result") or "").lower()
        n, cost = _f(r["contracts"], 0.0), _f(r["cost"], 0.0)
        if result in {"yes", "no"}:
            won = result == r["side"].lower()
            r.update(status="won" if won else "lost", pl=round(n - cost if won else -cost, 2))
        elif result in {"void", "voided", "canceled", "cancelled"}:
            r.update(status="void", pl=0.0)
        else:
            continue
        r["settled_at"] = iso(now)
        info["settled"] += 1
    if rows != before:
        save(rows, base)
    info["summary"] = summary(rows)
    return info


def summary(rows: list[dict]) -> dict:
    bets = [r for r in rows if r.get("status") in {"open", "won", "lost", "void"}]
    over = [_f(r["price"]) - _f(r["fair"]) for r in bets if _f(r.get("price")) is not None and _f(r.get("fair")) is not None]
    return {**_record(bets, "pl"), "over_fair": round(sum(over) / len(over), 4) if over else None}
