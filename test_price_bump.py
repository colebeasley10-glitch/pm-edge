"""+1c price-bump paper test (Dec 27, 2026)."""
import csv
from datetime import datetime, timedelta, timezone

from research_lab import price_bump as pb
from research_lab.ledger import iso
from research_lab.public_data import PublicDataError

T0 = datetime(2026, 12, 28, 15, 0, tzinfo=timezone.utc)
EXP = T0 + timedelta(hours=5)
START = EXP + timedelta(hours=1)


def order(**kw):
    o = {"client_order_id": "c1", "order_id": "k1", "placed_at": iso(T0), "mode": "live", "play_id": "p1", "ticker": "T",
         "side": "NO", "pick": "Under 224", "kalshi_pick": "Under 224.5", "game": "A at B", "league": "NBA",
         "market": "total", "starts": iso(START), "expires_at": iso(EXP), "price": "0.48", "contracts": "10",
         "status": "expired", "filled": "0", "fee": "0", "pl": "0.0"}
    return {**o, **kw}


def trade(minute, no_price, taker, n=50):
    return {"ticker": "T", "created_time": iso(T0 + timedelta(minutes=minute)), "taker_side": taker, "count_fp": str(n),
            "no_price_dollars": f"{no_price:.4f}", "yes_price_dollars": f"{1 - no_price:.4f}"}


PLAY = {"play_id": "p1", "fair_prob": "0.4977", "clv": "0.02"}


def test_bump_never_above_fair():
    assert pb.bump_price(0.48, 0.4977) == 0.49
    assert pb.bump_price(0.49, 0.50) == 0.50
    assert pb.bump_price(0.49, 0.4999) == 0.49
    assert pb.bump_price(0.49, None) == 0.49


def test_unfilled_order_fills_only_on_clear_evidence_after_the_bump():
    go = lambda *t, **kw: pb.replay(order(**kw), PLAY, list(t))  # noqa: E731
    assert go(trade(60, 0.48, "yes"))["outcome"] == "bump_through"        # sold under our 49c
    r = go(trade(60, 0.49, "no"))                                          # 49c was on offer
    assert r["outcome"] == "bump_offer" and r["cost"] == round(4.9 + pb.fee(0.49, 10, 0.07), 2)
    r = go(trade(60, 0.49, "yes"))                                         # at our price: queue unknown
    assert r["outcome"] == "unfilled" and r["maybe"] == "1" and r["status"] == "no_fill"
    assert go(trade(5, 0.47, "yes"))["outcome"] == "unfilled"             # before the bump
    assert go(trade(301, 0.47, "yes"))["outcome"] == "unfilled"           # after the order expired
    assert go(trade(60, 0.48, "yes", n=3))["outcome"] == "unfilled"       # not enough contracts
    assert go(trade(60, 0.55, "yes"))["maybe"] == ""
    assert pb.replay(order(), {**PLAY, "fair_prob": "0.485"}, [trade(60, 0.4, "yes")])["outcome"] == "no_room"
    assert go(trade(12, 0.4, "yes"), expires_at=iso(T0 + timedelta(minutes=10)))["outcome"] == "no_time"


def test_yes_side_uses_yes_prices():
    r = pb.replay(order(side="YES"), PLAY, [trade(60, 0.52, "no")])        # YES sold at 48c
    assert r["outcome"] == "bump_through"


def test_live_fill_pays_the_bumped_price_unless_proven_early():
    live = dict(status="won", filled="10.0", fee="0.04", pl="5.16")
    assert pb.replay(order(**live), PLAY, [trade(60, 0.48, "yes")])["price"] == 0.49
    assert pb.replay(order(**live), PLAY, [trade(5, 0.47, "yes")])["price"] == 0.48
    assert pb.replay(order(**{**live, "fee": "0.18"}), PLAY, [])["price"] == 0.48


class Kalshi:
    def __init__(self, trades, result="", fail=False):
        self.trades, self.result, self.fail, self.calls = trades, result, fail, 0

    def _get(self, path, params):
        self.calls += 1
        if self.fail:
            raise PublicDataError("down")
        assert path == "/markets/trades" and params["ticker"] == "T"
        return {"trades": self.trades, "cursor": ""}

    def markets(self, tickers):
        return {t: {"result": self.result} for t in tickers}


def _setup(tmp_path, *orders):
    p = tmp_path / "orders.csv"
    (tmp_path / "SHARP_PLAYS").mkdir()
    for path, rows in ((p, list(orders)), (tmp_path / "SHARP_PLAYS" / "plays.csv", [PLAY])):
        with path.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    return p


def test_round_trip_settles_and_never_repeats(tmp_path):
    p = _setup(tmp_path, order(), order(client_order_id="c2", status="resting"),
               order(client_order_id="c3", status="rejected", order_id=""))
    k = Kalshi([trade(60, 0.48, "yes")])
    kw = dict(kalshi=k, orders_path=p)
    assert pb.update(EXP, tmp_path, **kw)["added"] == 0                    # order may still be alive
    assert pb.update(EXP + timedelta(minutes=6), tmp_path, **kw)["added"] == 1
    k.result = "no"
    out = pb.update(START + timedelta(hours=3), tmp_path, **kw)
    assert out["added"] == 0 and out["settled"] == 1 and k.calls == 1
    r = pb.load(tmp_path)[0]
    assert (r["status"], r["phase"], r["clv"], r["tape_check"]) == ("won", "test", "0.02", "unfilled/maybe")
    s = out["summary"]["test"]
    assert s["live"]["bets"] == 0 and s["extra"]["won"] == 1 and s["extra"]["pl"] == round(10 - float(r["cost"]), 2)


def test_tape_outage_is_retried(tmp_path):
    p = _setup(tmp_path, order())
    later = EXP + timedelta(hours=1)
    assert pb.update(later, tmp_path, kalshi=Kalshi([], fail=True), orders_path=p)["errors"]
    assert pb.load(tmp_path) == []
    assert pb.update(later, tmp_path, kalshi=Kalshi([]), orders_path=p)["added"] == 1
