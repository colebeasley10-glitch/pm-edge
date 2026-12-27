"""Buy-the-misses-at-market paper test (Dec 27, 2026)."""
from datetime import timedelta

from research_lab import late_market as lm
from research_lab.ledger import iso
from research_lab.public_data import Book, PublicDataError
from test_price_bump import EXP, START, _setup, order


class Kalshi:
    def __init__(self, yes_bids, result="", fail=False):
        self.bids, self.result, self.fail, self.books = yes_bids, result, fail, 0

    def orderbook(self, ticker):
        self.books += 1
        if self.fail:
            raise PublicDataError("down")
        return Book(self.bids, [], EXP)

    def markets(self, tickers):
        return {t: {"result": self.result} for t in tickers}


def test_quote_walks_the_offers_and_adds_the_fee():
    p, n, cost = lm.quote([(0.52, 4), (0.53, 100)])
    assert n == lm.size_for(0.52) and p == round((4 * 0.52 + (n - 4) * 0.53) / n, 4)
    assert cost > n * p and n - cost > 4.5                  # bet to win about $5
    assert lm.quote([]) is None and lm.quote([(0.52, 2)]) is None


def test_snapshot_only_between_expiry_and_start(tmp_path):
    p, k = _setup(tmp_path, order(status="resting")), Kalshi([(0.48, 500)])
    assert lm.update(EXP - timedelta(minutes=1), tmp_path, kalshi=k, orders_path=p)["snapshots"] == 0
    assert lm.update(START, tmp_path, kalshi=k, orders_path=p)["snapshots"] == 0
    assert k.books == 0
    assert lm.update(EXP + timedelta(minutes=4), tmp_path, kalshi=k, orders_path=p)["snapshots"] == 1
    r = lm.load(tmp_path)[0]
    assert (r["status"], r["price"], r["mins_to_start"]) == ("pending", "0.52", "56")   # NO ask = 1 - 0.48


def _rewrite(tmp_path, p, *orders):
    import csv
    with p.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(orders[0]))
        w.writeheader()
        w.writerows(orders)


def test_unfilled_becomes_a_bet_and_settles_once(tmp_path):
    p, k = _setup(tmp_path, order(status="resting")), Kalshi([(0.48, 500)])
    kw = dict(kalshi=k, orders_path=p)
    lm.update(EXP + timedelta(minutes=4), tmp_path, **kw)
    _rewrite(tmp_path, p, order(status="expired"))
    k.bids, k.result = [(0.30, 500)], "no"
    out = lm.update(START + timedelta(hours=3), tmp_path, **kw)
    r = lm.load(tmp_path)[0]
    assert out["settled"] == 1 and k.books == 1 and r["price"] == "0.52" and r["status"] == "won"
    assert out["summary"]["won"] == 1 and float(r["pl"]) == round(float(r["contracts"]) - float(r["cost"]), 2)
    assert lm.update(START + timedelta(hours=4), tmp_path, **kw)["settled"] == 0


def test_filled_order_is_dropped(tmp_path):
    p, k = _setup(tmp_path, order(status="resting")), Kalshi([(0.48, 500)], result="no")
    lm.update(EXP + timedelta(minutes=4), tmp_path, kalshi=k, orders_path=p)
    _rewrite(tmp_path, p, order(status="won", filled="10.0"))
    out = lm.update(START + timedelta(hours=3), tmp_path, kalshi=k, orders_path=p)
    assert lm.load(tmp_path)[0]["status"] == "not_needed" and out["summary"]["bets"] == 0


def test_outage_retries_and_empty_book_is_no_offer(tmp_path):
    p, t = _setup(tmp_path, order()), EXP + timedelta(minutes=4)
    assert lm.update(t, tmp_path, kalshi=Kalshi([], fail=True), orders_path=p)["errors"] and lm.load(tmp_path) == []
    lm.update(t, tmp_path, kalshi=Kalshi([]), orders_path=p)
    assert lm.load(tmp_path)[0]["status"] == "no_offer"
