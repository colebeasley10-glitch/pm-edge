"""+1c price-bump test for the Sharp Plays Kalshi orders (Dec 27, 2026). PAPER ONLY.

Why: Kalshi filled the orders the market moved against and left the ones it moved toward. The test:
if an order is still unfilled BUMP_AFTER after it was placed, would raising it 1 cent (never above the
play's fair price) have got it filled, and would those extra bets have made money?

It never touches the live orders. After each real order's life is over, this replays Kalshi's public
trade tape for that market and works out what a bumped order would have done:
  * filled live           -> the paper order fills too. It pays the bumped price unless the tape or a
                             taker fee proves the fill came before the bump (errs against the test).
  * fair price too close  -> no bump, so nothing changes ("no_room").
  * otherwise, after the bump and before the order's own expiry, it fills only on clear evidence:
      "through": someone sold our side BELOW our price, so our order had to be hit first;
      "offer":   our side was on sale at our price or less (a buyer paid it), so we'd have bought it.
    Trades exactly AT our price might or might not have reached us in the queue. They are recorded
    as "maybe" and left out of the record.
The same rule is also run at the REAL price of every order and compared with what Kalshi really did
(tape_check), so we can see how far to trust it.

Orders placed before START are a look back; only later ones count on the scorecard.
"""
from __future__ import annotations

import csv
import io
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

from research_lab import config
from research_lab.flow import trade_count, trade_price, trade_side
from research_lab.ledger import _atomic_write_text, iso, parse_dt
from research_lab.public_data import PublicDataError

DIR = "PRICE_BUMP"
ROOT = Path(__file__).resolve().parent.parent
ORDERS = ROOT / "sharp_auto" / "data" / "orders.csv"
START = datetime(2026, 12, 27, 19, 30, tzinfo=timezone.utc)
BUMP = 0.01
BUMP_AFTER = timedelta(minutes=15)      # the live job runs about every 15 minutes
GRACE = timedelta(minutes=5)
MAX_PER_ROUND = 60
PAGE_CAP = 20
MAKER_RATE, TAKER_RATE = 0.0175, 0.07
FIELDS = ["client_order_id", "play_id", "phase", "placed_at", "expires_at", "starts", "ticker", "side", "pick", "game",
          "league", "market", "contracts", "fair", "base_price", "bump_price", "live_filled", "live_pl",
          "outcome", "maybe", "price", "cost", "clv", "status", "pl", "settled_at", "tape_check"]


def _f(x, default=None):
    try:
        v = float(x)
        return default if math.isnan(v) else v
    except (TypeError, ValueError):
        return default


def path(base: Path | None = None) -> Path:
    return Path(base or config.DATA_DIR) / DIR / "orders.csv"


def _read(p: Path) -> list[dict]:
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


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


def fee(price: float, n: float, rate: float) -> float:
    return math.ceil(rate * n * price * (1 - price) * 100 - 1e-9) / 100


def bump_price(price: float, fair: float | None) -> float:
    """1 cent higher, unless that would be above the play's fair price."""
    up = round(price + BUMP, 2)
    return up if fair is not None and up <= fair + 1e-9 else price


def tape(kalshi, ticker: str, start: datetime, end: datetime) -> list[dict]:
    """Every public trade in one market between two times, oldest first."""
    out, cursor = [], None
    for _ in range(PAGE_CAP):
        params = {"ticker": ticker, "limit": 1000, "min_ts": int(start.timestamp()), "max_ts": int(end.timestamp()) + 1}
        if cursor:
            params["cursor"] = cursor
        data = kalshi._get("/markets/trades", params)
        batch = data.get("trades") or []
        out += batch
        cursor = data.get("cursor")
        if not cursor or not batch:
            return sorted(out, key=lambda t: str(t.get("created_time") or ""))
    raise PublicDataError(f"{ticker}: trade tape too long")


def evidence(trades: list[dict], side: str, price: float, n: float, start: datetime, end: datetime) -> str:
    """'through' / 'offer' (it fills), 'maybe' (traded at our price only) or '' for a buy order of `n`."""
    through = offer = at = 0.0
    for t in trades:
        ts, p, taker = parse_dt(t.get("created_time")), trade_price(t, side), trade_side(t)
        if ts is None or not (start <= ts < end) or p is None or taker is None or p > price + 1e-9:
            continue
        c = trade_count(t)
        if taker == side:
            offer += c
        elif p < price - 1e-9:
            through += c
        else:
            at += c
    if through + offer >= n:
        return "through" if through >= offer else "offer"
    return "maybe" if through + offer + at > 0 else ""


def replay(order: dict, play: dict, trades: list[dict]) -> dict:
    """One real order -> its paper row (not settled yet)."""
    placed, expires = parse_dt(order["placed_at"]), parse_dt(order["expires_at"])
    base, n, side = _f(order["price"]), _f(order["contracts"]), str(order["side"]).upper()
    got = _f(order.get("filled"), 0.0) or 0.0
    fair = _f(play.get("fair_prob"))
    up = bump_price(base, fair)
    bump_at = placed + BUMP_AFTER
    out, price, maybe, how = "", None, "", ""
    if got > 0:
        n = got
        took = (_f(order.get("fee"), 0.0) or 0.0) > fee(base, got, MAKER_RATE) + 0.011   # taker fee: filled on arrival
        early = took or evidence(trades, side, base, got, placed, min(bump_at, expires)) in {"through", "offer"}
        out, price = "filled_live", base if early else up
        cost = price * got + (_f(order.get("fee"), 0.0) or 0.0)
    elif up <= base:
        out, cost = "no_room", 0.0
    elif bump_at >= expires:
        out, cost = "no_time", 0.0
    else:
        how = evidence(trades, side, up, n, bump_at, expires)
        if how in {"through", "offer"}:
            out, price = f"bump_{how}", up
            cost = up * n + fee(up, n, MAKER_RATE if how == "through" else TAKER_RATE)
        else:
            out, cost, maybe = "unfilled", 0.0, "1" if how == "maybe" else ""
    real = evidence(trades, side, base, n, placed, expires)
    return {"client_order_id": order["client_order_id"], "play_id": order["play_id"],
            "phase": "test" if placed >= START else "look_back", "placed_at": order["placed_at"],
            "expires_at": order["expires_at"], "starts": order["starts"], "ticker": order["ticker"], "side": side,
            "pick": order.get("kalshi_pick") or order.get("pick"), "game": order["game"], "league": order["league"],
            "market": order["market"], "contracts": f"{n:g}", "fair": "" if fair is None else fair, "base_price": base,
            "bump_price": up, "live_filled": f"{got:g}", "outcome": out, "maybe": maybe,
            "price": "" if price is None else price, "cost": round(cost, 2),
            "status": "open" if price is not None else "no_fill", "pl": "",
            "tape_check": f"{'filled' if got > 0 else 'unfilled'}/{real or 'none'}"}


def settle(rows: list[dict], markets: dict, now: datetime) -> int:
    done = 0
    for r in rows:
        if r.get("status") != "open":
            continue
        result = str((markets.get(r["ticker"]) or {}).get("result") or "").lower()
        if result in {"yes", "no"}:
            won, n, cost = result == r["side"].lower(), _f(r["contracts"], 0.0), _f(r["cost"], 0.0)
            r.update(status="won" if won else "lost", pl=round(n - cost if won else -cost, 2))
        elif result in {"void", "voided", "canceled", "cancelled"}:
            r.update(status="void", pl=0.0)
        else:
            continue
        r["settled_at"] = iso(now)
        done += 1
    return done


def update(now: datetime, base: Path | None = None, *, kalshi, orders_path: Path | None = None) -> dict:
    base = Path(base or config.DATA_DIR)
    rows = load(base)
    before = [dict(r) for r in rows]
    orders = {o["client_order_id"]: o for o in _read(orders_path or ORDERS)}
    plays = {p["play_id"]: p for p in _read(base / "SHARP_PLAYS" / "plays.csv")}
    seen, info = {r["client_order_id"] for r in rows}, {"added": 0, "errors": []}
    for o in orders.values():
        if info["added"] >= MAX_PER_ROUND:
            break
        exp, placed = parse_dt(o.get("expires_at")), parse_dt(o.get("placed_at"))
        if (o["client_order_id"] in seen or o.get("mode") != "live" or o.get("style") == "now" or not o.get("order_id") or not o.get("ticker")
                or o.get("status") in {"resting", "rejected", "skipped"} or not exp or not placed
                or now < exp + GRACE or o.get("play_id") not in plays or not _f(o.get("price"))):
            continue
        try:
            trades = tape(kalshi, o["ticker"], placed, exp)
        except PublicDataError as exc:       # try again next round
            info["errors"].append(str(exc)[:100])
            if len(info["errors"]) >= 3:
                break
            continue
        rows.append(replay(o, plays[o["play_id"]], trades))
        info["added"] += 1
    for r in rows:                           # keep the real order's result and the closing line beside it
        o, p = orders.get(r["client_order_id"], {}), plays.get(r["play_id"], {})
        if o.get("status") in {"won", "lost", "void"}:
            r["live_pl"] = o.get("pl", "")
        if p.get("clv") not in (None, ""):
            r["clv"] = p["clv"]
    due = sorted({r["ticker"] for r in rows if r.get("status") == "open" and (parse_dt(r["starts"]) or now) < now})
    info["settled"] = settle(rows, kalshi.markets(due), now) if due else 0
    if rows != before:
        save(rows, base)
    info["summary"] = {p: summary([r for r in rows if r["phase"] == p]) for p in ("look_back", "test")}
    info["errors"] = info["errors"][:5]
    return info


def _record(rows: list[dict], pl: str) -> dict:
    done = [r for r in rows if _f(r.get(pl)) is not None]
    clv = [c for r in rows if (c := _f(r.get("clv"))) is not None]
    return {"bets": len(rows), "won": sum(_f(r[pl]) > 0 for r in done), "lost": sum(_f(r[pl]) < 0 for r in done),
            "pl": round(sum(_f(r[pl]) for r in done), 2), "clv": round(sum(clv) / len(clv), 4) if clv else None}


def summary(rows: list[dict]) -> dict:
    """The real orders, the same orders with the bump, and just the extra bets the bump adds."""
    real = [r for r in rows if (_f(r.get("live_filled"), 0.0) or 0) > 0]
    paper = [r for r in rows if r.get("price") not in (None, "")]
    checks = [str(r.get("tape_check") or "").split("/") for r in rows if "/" in str(r.get("tape_check") or "")]
    sure = [c for c in checks if c[1] in {"through", "offer"}]
    return {"orders": len(rows), "live": _record(real, "live_pl"), "bump": _record(paper, "pl"),
            "extra": _record([r for r in paper if str(r.get("outcome")).startswith("bump_")], "pl"),
            "maybe": sum(r.get("maybe") == "1" for r in rows),
            "check_filled_when_sure": f"{sum(c[0] == 'filled' for c in sure)}/{len(sure)}",
            "check_real_fills_seen": f"{sum(c[0] == 'filled' for c in sure)}/{sum(c[0] == 'filled' for c in checks)}"}
