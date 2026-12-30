"""Sharp Plays Kalshi auto-bet (Dec 21, 2026)."""
from datetime import datetime, timedelta, timezone

import pytest

from sharp_auto import core

NOW = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)   # 3 PM ET, after GO_LIVE
START = NOW + timedelta(hours=4)


def play(**kw):
    p = {"play_id": "111-total", "alert_time": core.iso(NOW - timedelta(minutes=10)), "league": "NBA",
         "game": "Detroit Pistons at Philadelphia 76ers", "home": "Philadelphia 76ers", "away": "Detroit Pistons",
         "game_start": core.iso(START), "market": "total", "pick": "Over 227", "side": "over", "line": "227.0", "open_line": "225.0",
         "target_decimal": "2.04", "status": "open", "clv": ""}
    p.update(kw)
    return p


def mkt(ticker, title, yes_ask=0.45, no_ask=0.45, status="active"):
    return {"ticker": ticker, "title": title, "status": status, "yes_ask": yes_ask, "no_ask": no_ask}


def event(markets, ticker="KXNBATOTAL-26DEC21DETPHI", title="Detroit vs Philadelphia"):
    return {"event_ticker": ticker, "title": title, "markets": markets}


TOTALS = event([mkt("T-226", "Detroit vs Philadelphia: Total: Over 226.5 points scored"),
                mkt("T-228", "Detroit vs Philadelphia: Total: Over 227.5 points scored"),
                mkt("T-230", "Detroit vs Philadelphia: Total: Over 229.5 points scored")])
SPREADS = event([mkt("S-PHI4", "Detroit vs Philadelphia: Spread: Philadelphia wins by over 3.5 points"),
                 mkt("S-PHI3", "Detroit vs Philadelphia: Spread: Philadelphia wins by over 2.5 points"),
                 mkt("S-DET2", "Detroit vs Philadelphia: Spread: Detroit wins by over 1.5 points")],
                ticker="KXNBASPREAD-26DEC21DETPHI")


@pytest.fixture
def aliases():
    from research_lab.pinnacle import lab_aliases
    return lab_aliases()


def test_price_is_alert_max_rounded_down():
    p = core.limit_price(1 / 2.04)          # target 49.02%
    assert p == 0.49
    assert core.limit_price(0.4899) == 0.48
    assert core.limit_price(0.99) is None   # out of band


def test_contracts_fit_five_dollars():
    n = core.contracts_for(0.47, 5.0)
    assert n * 0.47 + core.taker_fee(0.47, n) <= 5.0
    assert (n + 1) * 0.47 + core.taker_fee(0.47, n + 1) > 5.0


def test_total_over_takes_same_or_lower_line(aliases):
    mk, why = core.find_market(play(), [TOTALS], aliases)
    assert mk["ticker"] == "T-226" and mk["side"] == "YES" and mk["kalshi_pick"] == "Over 226.5"


def test_total_under_buys_no_on_higher_line(aliases):
    mk, _ = core.find_market(play(side="under", pick="Under 227"), [TOTALS], aliases)
    assert mk["ticker"] == "T-228" and mk["side"] == "NO" and mk["kalshi_pick"] == "Under 227.5"


def test_total_never_worse_line(aliases):
    mk, why = core.find_market(play(line="225.0"), [TOTALS], aliases)   # Over 225: only 226.5+ on Kalshi
    assert mk is None and "better" in why


def test_spread_favorite_buys_yes(aliases):
    p = play(play_id="111-spread", market="spread", side="home", line="-3.0", pick="Philadelphia 76ers -3")
    mk, _ = core.find_market(p, [SPREADS], aliases)
    assert mk["ticker"] == "S-PHI3" and mk["side"] == "YES" and mk["line_taken"] == -2.5


def test_spread_dog_buys_no_on_favorite(aliases):
    p = play(play_id="111-spread", market="spread", side="away", line="-3.0", pick="Detroit Pistons +3")
    mk, _ = core.find_market(p, [SPREADS], aliases)
    assert mk["ticker"] == "S-PHI4" and mk["side"] == "NO" and mk["kalshi_pick"] == "Detroit Pistons +3.5"


def test_wrong_game_or_date_not_matched(aliases):
    # 7 PM ET game on Dec 21 (Dec 22 in UTC): Kalshi's ticker uses the ET date
    assert core.find_market(play(), [event(TOTALS["markets"], ticker="KXNBATOTAL-26DEC22DETPHI")], aliases)[0] is None
    assert core.find_market(play(home="Boston Celtics"), [TOTALS], aliases)[0] is None


def test_moneyline_stays_manual(aliases):
    assert core.find_market(play(market="ml"), [TOTALS], aliases) == (None, "moneyline stays manual")


def test_plan_limits(aliases, monkeypatch):
    events = {"KXNBATOTAL": [TOTALS]}
    plays = [play(play_id=f"{i}-total") for i in range(25)]
    rows = core.plan(plays, [], events, aliases, NOW, "dry")
    ordered = [r for r in rows if r["status"] == core.RESTING]
    assert len(ordered) == 20                                       # 20 plays a day
    assert sum(core.max_cost(r) for r in ordered) <= 100.0
    assert all(core.max_cost(r) <= 5.0 for r in ordered)
    assert rows[-1]["note"].startswith("daily limit")


def test_budget_room_respected(aliases):
    rows = core.plan([play()], [], {"KXNBATOTAL": [TOTALS]}, aliases, NOW, "live", room=0.0)
    assert rows[0]["status"] == core.SKIPPED


def test_stale_or_started_or_nfl_plays_skipped():
    old = play(alert_time=core.iso(NOW - timedelta(hours=3)))
    soon = play(game_start=core.iso(NOW + timedelta(minutes=4)))
    nfl = play(league="NFL")
    assert core.new_plays([old, soon, nfl], [], NOW) == []
    assert core.new_plays([play()], [{"play_id": "111-total"}], NOW) == []


def test_env_cannot_raise_ceilings(monkeypatch):
    monkeypatch.setenv("SHARP_AUTO_STAKE", "50")
    monkeypatch.setenv("SHARP_AUTO_DAILY_BUDGET", "1000")
    monkeypatch.setenv("SHARP_AUTO_MAX_PLAYS", "99")
    assert core.stake() == 5.0 and core.daily_budget() == 150.0 and core.max_plays() == 20


def test_reconcile_and_settle():
    row = {"client_order_id": "c1", "mode": "live", "status": core.RESTING, "price": 0.47, "contracts": 10,
           "side": "YES", "ticker": "T-226", "expires_at": core.iso(START)}
    first = core.reconcile([row], [{"client_order_id": "c1", "status": "resting", "fill_count_fp": "4",
                                    "taker_fill_cost_dollars": "1.88", "taker_fees_dollars": "0.07"}], NOW)
    assert first == [row] and row["status"] == core.RESTING and row["cost"] == 1.88
    core.reconcile([row], [], START + timedelta(minutes=5))
    assert row["status"] == core.FILLED
    core.settle([row], {"T-226": {"result": "yes"}}, START + timedelta(hours=3))
    assert row["status"] == "won" and row["pl"] == round(4 - 1.88 - 0.07, 2)


def test_unfilled_order_expires_free():
    row = {"client_order_id": "c1", "mode": "live", "status": core.RESTING, "price": 0.47, "contracts": 10,
           "expires_at": core.iso(START)}
    core.reconcile([row], [{"client_order_id": "c1", "status": "canceled", "fill_count_fp": "0"}], START)
    assert row["status"] == core.EXPIRED and row["cost"] == 0.0


def test_autopause_on_negative_clv():
    rows = [{"play_id": str(i), "filled": 3} for i in range(100)]
    plays = [{"play_id": str(i), "clv": "-0.01"} for i in range(100)]
    assert core.paused(rows, plays)[0] is True
    assert core.paused(rows[:50], plays)[0] is False


def test_limit_order_payload(monkeypatch):
    import kalshi_submit
    sent = {}
    c = kalshi_submit.KalshiSubmitClient.__new__(kalshi_submit.KalshiSubmitClient)
    c._request = lambda m, p, json_body=None, **k: sent.update(json_body) or {"order": {}}
    exp = int(datetime.now(timezone.utc).timestamp()) + 3600
    c.create_buy_order(ticker="T", outcome_side="NO", count=3, max_price=0.47, execution="LIMIT",
                       client_order_id="x", expires_at=exp)
    assert sent["time_in_force"] == "good_till_canceled" and "post_only" not in sent
    assert sent["expiration_time"] == exp and sent["side"] == "ask" and sent["price"] == "0.5300"
    with pytest.raises(ValueError):
        c.create_buy_order(ticker="T", outcome_side="NO", count=3, max_price=0.47, execution="LIMIT",
                           client_order_id="x")


def test_auto_bets_show_as_real_bets(tmp_path):
    from research_lab import sharp_bets as sb
    p = tmp_path / "orders.csv"
    core.save([{"client_order_id": "c1", "mode": "live", "play_id": "111-total", "kalshi_pick": "Over 226.5",
                "game": "g", "league": "NBA", "placed_at": core.iso(NOW), "filled": 10, "cost": 4.7, "fee": 0.18,
                "status": "won", "pl": 5.12, "line_taken": "226.5"},
               {"client_order_id": "c2", "mode": "live", "play_id": "222-total", "filled": 0, "status": "expired"}], p)
    bets, res = sb.auto_bets(p)
    assert len(bets) == 1 and bets[0]["book"] == "Kalshi (auto)" and bets[0]["stake"] == 4.88
    assert res["auto-c1"]["pl"] == 5.12
    s = sb.summary([play()], bets, res)
    assert s["took"] == 1 and s["pl"] == 5.12 and s["unconfirmed"] == []


def test_kalshi_outage_retries_next_round(aliases):
    assert core.plan([play()], [], {}, aliases, NOW, "dry") == []      # no row: not marked skipped


def test_hand_bets_and_pre_golive_alerts_left_alone():
    assert core.new_plays([play()], [], NOW, {"111-total"}) == []
    early = play(alert_time=core.iso(core.GO_LIVE - timedelta(minutes=1)))
    assert core.new_plays([early], [], core.GO_LIVE + timedelta(minutes=5)) == []


def test_forced_plays_skip_age_rules():
    early = play(play_id="1642231961-total", alert_time=core.iso(core.GO_LIVE - timedelta(hours=3)))
    assert [p["play_id"] for p in core.new_plays([early], [], NOW)] == ["1642231961-total"]


def test_low_cash_rejection_retries_with_new_id():
    rej = {"play_id": "111-total", "status": core.REJECTED, "note": "{'code': 'insufficient_balance'}",
           "client_order_id": core.client_id("111-total", "2026-12-21")}
    assert [p["play_id"] for p in core.new_plays([play()], [rej], NOW)] == ["111-total"]
    other = dict(rej, note="Washington")
    assert core.new_plays([play()], [other], NOW) == []


def test_not_on_kalshi_retries():
    skip = {"play_id": "111-total", "status": core.SKIPPED, "note": "game not on Kalshi"}
    assert [p["play_id"] for p in core.new_plays([play()], [skip], NOW)] == ["111-total"]
    final = dict(skip, note="moneyline stays manual")
    assert core.new_plays([play()], [final], NOW) == []


def test_kalshi_short_names_match(aliases):
    p = play(home="UMKC", away="SIU Edwardsville", game="SIU Edwardsville at UMKC", pick="Over 140.5",
             line="140.5", league="NCAAB")
    ev = event([mkt("T-141", "SIUE vs Kansas City: Total: Over 140.5 points scored")],
               ticker="KXNCAAMBTOTAL-26DEC21SIUEUMKC", title="SIUE vs Kansas City")
    assert core.find_market(p, [ev], aliases)[0]["ticker"] == "T-141"




def test_size_risk_5_on_plus_win_5_on_minus():
    for p in (0.40, 0.48):
        n = core.size_for(p)
        assert n * p + core.taker_fee(p, n) <= 5.0
    for p in (0.55, 0.62, 0.70):
        n = core.size_for(p)
        assert n * (1 - p) - core.taker_fee(p, n) >= 5.0
        assert (n - 1) * (1 - p) - core.taker_fee(p, n - 1) < 5.0
    assert core.size_for(0.70, room=6.0) * 0.70 <= 6.0




def test_ack_buzz_fits_pushover_limits(monkeypatch):
    import alert_gate
    monkeypatch.setenv("SHARPIQ_PUSH_USER", "u")
    monkeypatch.setenv("SHARPIQ_PUSH_TOKEN", "t")
    got = {}

    class R:
        status_code = 200

        def json(self):
            return {"receipt": "r"}
    assert alert_gate.send_ack("sharp_plays", "t", "m", post=lambda u, data, timeout: got.update(data) or R()) == "r"
    assert 30 <= int(got["retry"]) < 3600 and int(got["expire"]) < int(got["retry"])   # valid, and buzzes once


# ------------------------------------------------- Dec 24, 2026: one hour before the game -> Novig
def _order(**kw):
    r = {"client_order_id": "c1", "mode": "live", "status": core.RESTING, "price": 0.48, "contracts": 10,
         "play_id": "111-total", "pick": "Over 227", "game": "A at B", "day": "2026-12-20",
         "starts": core.iso(START), "expires_at": core.iso(START - timedelta(hours=1))}
    r.update(kw)
    return r


def _kalshi(status, filled="0"):
    return [{"client_order_id": "c1", "status": status, "fill_count_fp": filled}]




def test_unfilled_goes_to_novig_only_after_kalshi_confirms():
    t = START - timedelta(minutes=50)
    r = _order()
    core.reconcile([r], _kalshi("resting"), t)          # past expiry but still listed live
    assert r["status"] == core.RESTING and not core.needs_hand(r, t)
    core.reconcile([r], [], t)                          # missing from the list: not proof either
    assert r["status"] == core.RESTING and not core.needs_hand(r, t)
    core.reconcile([r], _kalshi("canceled"), t)
    assert r["status"] == core.EXPIRED and core.needs_hand(r, t)      # ordered the day before: still buzzes
    assert not core.needs_hand(dict(r, novig_pushed="1"), t)
    assert not core.needs_hand(r, START)


def test_filled_never_buzzes_and_partial_says_whats_left():
    t = START - timedelta(minutes=50)
    full, part, crumb = _order(), _order(), _order()
    core.reconcile([full], _kalshi("executed", "10"), t)
    core.reconcile([part], _kalshi("canceled", "4"), t)
    core.reconcile([crumb], _kalshi("canceled", "9"), t)
    assert not core.needs_hand(full, t) and not core.needs_hand(crumb, t) and core.needs_hand(part, t)
    assert "$2.88 left" in core.hand_alert(part, play())[1]


# ------------------------------------------------- Dec 28, 2026: buy now or not at all, then shop his other books
from sharp_auto import books, old_way, run  # noqa: E402


def one(aliases, p=None, **ask):
    ev = event([mkt("T-226", "Detroit vs Philadelphia: Total: Over 226.5 points scored", **ask)])
    return core.plan([p or play()], [], {"KXNBATOTAL": [ev]}, aliases, NOW, "live", room=100.0)[0]


def test_takes_the_market_price(aliases):
    """Dec 30, 2026: bought at whatever Kalshi asks, unless the ask is far off fair (a broken/empty market)."""
    for ask in (0.45, 0.49, 0.55, 0.59):                 # fair is 50%, the alert's max was 49%
        r = one(aliases, yes_ask=ask)
        assert r["status"] == core.RESTING and ask <= r["price"] <= min(ask + core.SLIP, 0.60) + 1e-9, ask
    n = one(aliases, yes_ask=0.55)["contracts"]
    assert n * 0.45 - core.taker_fee(0.55, n) >= 5.0                                   # still bets to win $5
    for ask in (0.61, 0.90, None):
        r = one(aliases, yes_ask=ask)
        assert r["status"] == core.SKIPPED and core.needs_hand(r, NOW), ask
        assert core.new_plays([play()], [r], NOW) == []                                # one try only
    assert one(aliases, play(close_prob="0.46"), yes_ask=0.52)["status"] == core.RESTING   # line moved: still taken


def test_buzzed_play_is_never_auto_bet_later():
    skip = {"play_id": "111-total", "status": core.SKIPPED, "note": "game not on Kalshi"}
    assert core.new_plays([play()], [skip], NOW)
    assert core.new_plays([play()], [dict(skip, novig_pushed="1")], NOW) == []


def test_b_plays_not_bet_or_buzzed(aliases, monkeypatch):
    b = play(open_line="220.0")
    r = one(aliases, b, yes_ask=0.40)
    assert r["status"] == core.SKIPPED and r["note"] == core.B_PLAY and not core.needs_hand(r, NOW)
    import alert_gate
    monkeypatch.setattr(alert_gate, "send_ack", lambda *a: 1 / 0)
    old = _order(status="rejected", note="blocked", day=core.et_day(NOW))
    assert run.buzz_hand_bets([old], [b], set(), NOW) == 0


def test_immediate_or_cancel(aliases):
    sent = {}

    class C:
        def __init__(self, n):
            self.n = n

        def create_buy_order(self, **kw):
            sent.update(kw)
            return {"order_id": "o", "fill_count": self.n, "remaining_count": "0"}
    r = one(aliases, yes_ask=0.47)
    core.place(C("0.00"), r)
    assert sent["execution"] == "TAKE" and sent["max_price"] == 0.49
    assert r["status"] == core.EXPIRED and r["kalshi_done"] == "1" and core.needs_hand(r, NOW)
    full = one(aliases, yes_ask=0.47)
    core.place(C(str(full["contracts"])), full)
    assert full["cost"] + full["fee"] <= 5.0 and not core.needs_hand(full, NOW)
    n = full["contracts"]                                # next round: Kalshi's exact numbers, no second buzz
    o = {"client_order_id": full["client_order_id"], "status": "executed", "fill_count_fp": str(n),
         "taker_fill_cost_dollars": f"{n * .48:.2f}", "taker_fees_dollars": "0.17"}
    assert core.reconcile([full], [o], NOW) == [] or not full.get("fill_pushed")
    assert full["status"] == core.FILLED and full["cost"] == round(n * .48, 2) and full["fee"] == 0.17


class FakeShop:
    def __init__(self, offer=None, novig=True):
        self.offer, self.novig = offer, novig

    def best(self, *a):
        return self.offer

    def novig_ok(self):
        return self.novig


def test_buzz_always_goes_out_and_names_the_book(monkeypatch):
    import alert_gate
    sent = []
    monkeypatch.setattr(alert_gate, "send_ack", lambda s, t, m: sent.append((t, m)) or "rcpt")
    row = lambda: _order(status="skipped", note=core.PRICE_HIGH_NOTE, day=core.et_day(NOW))
    good = books.Offer("Novig", "Over 226.5", 0.48, books.all_in(0.48, 0.03), 0.03)
    dear = books.Offer("Polymarket", "Over 226.5", 0.48, books.all_in(0.48, 0.11), 0.11)
    r = row()
    assert run.buzz_hand_bets([r], [play()], set(), NOW, FakeShop(good)) == 1
    assert sent[-1][0] == "✋ Novig: Over 226.5 · 48.0%" and "48.2% or lower" in sent[-1][1] and r["hand_book"] == "Novig"
    assert run.buzz_hand_bets([r], [play()], set(), NOW, FakeShop(good)) == 0            # once
    r = row()                                                                          # dear: still told
    assert run.buzz_hand_bets([r], [play()], set(), NOW, FakeShop(dear)) == 1 and sent[-1][0].startswith("✋ Polymarket")
    r = dict(row(), note="game not on Kalshi")                                         # no book found: still told
    assert run.buzz_hand_bets([r], [play()], set(), NOW, FakeShop(None)) == 1
    assert sent[-1][0] == "✋ Bet by hand: Over 227" and sent[-1][1].startswith("Not on Kalshi.")
    night = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)                            # 4 AM Eastern
    assert run.buzz_hand_bets([row()], [play()], set(), night, FakeShop(good)) == 0


class Resp:
    status_code = 200

    def __init__(self, d):
        self.d = d

    def json(self):
        return self.d


def poly(teams, start, markets):
    ev = {"slug": "s", "startTime": start, "teams": [{"name": t, "id": i} for i, t in enumerate(teams, 1)]}
    return books.Polymarket(lambda url, **k: Resp({"event": {"markets": markets}} if "/slug/" in url else {"events": [ev]}))


def side(desc, price, team=None):
    return {"description": desc, "teamId": team, "quote": {"value": str(price)}, "tradable": True}


def test_polymarket_real_shapes(aliases):
    spread = lambda ln, a, b: {"sportsMarketType": "basketball_team_full_game_spread", "status": "MARKET_STATUS_OPEN",
                               "line": ln, "feeCoefficient": 0.11, "marketSides": [side(f"+{ln:.2f}", a, 1), side(f"-{ln:.2f}", b, 2)]}
    p = dict(play_id="n", league="NBA", market="spread", side="away", line="-4.5", open_line="-5.5", pick="New Orleans Pelicans +4.5",
             game="New Orleans Pelicans at Toronto Raptors", home="Toronto Raptors", away="New Orleans Pelicans",
             game_start="2026-12-29T00:40:00Z", target_decimal="2.04")
    b = poly(["New Orleans Pelicans", "Toronto Raptors"], "2026-12-29T00:30:00Z", [spread(3.5, .47, .54), spread(4.5, .52, .49), spread(5.5, .54, .47)])
    o = b.offer(p, aliases)
    assert (o.pick, o.price) == ("New Orleans Pelicans +4.5", .52) and o.all_in == pytest.approx(.5475, abs=1e-3)   # never the worse +3.5
    fav = b.offer(dict(p, side="home"), aliases)
    assert (fav.pick, fav.price) == ("Toronto Raptors -4.5", .49)
    tot = [{"sportsMarketType": "hockey_team_full_game_total", "status": "MARKET_STATUS_OPEN", "line": 6.5, "feeCoefficient": 0.11,
            "marketSides": [side("Over", .45), side("Under", .56)]}]
    h = dict(p, league="NHL", market="total", side="under", line="6.0", home="Minnesota Wild", away="Vegas Golden Knights",
             game_start="2026-12-28T19:07:00Z")
    assert poly(["Golden Knights", "Wild"], "2026-12-28T19:00:00Z", tot).offer(h, aliases).pick == "Under 6.5"
    assert poly(["Golden Knights", "Wild"], "2026-12-30T19:00:00Z", tot).offer(h, aliases) is None     # other date
    assert poly(["Golden Knights", "Stars"], "2026-12-28T19:00:00Z", tot).offer(h, aliases) is None    # other game


def test_college_names(aliases):
    p = {"league": "NCAA", "home": "Virginia Tech", "away": "Army"}
    assert books.sides_of("Army", "Va. Tech", p, aliases) == {"home": 1, "away": 0}
    for a, b, away, home in (("Charleston Southern", "Old Dominion", "Charleston Southern", "Old Dominion"),
                             ("West Florida", "Tarleton State", "West Florida", "Tarleton St"), ("Cornell", "Washington", "Cornell", "Washington")):
        assert books.sides_of(a, b, {"league": "NCAAB", "home": home, "away": away}, aliases)
    assert not books.same_team("Carolina", "South Carolina", "NCAAB", aliases)
    assert books.sides_of("Cornell", "Washington State", {"league": "NCAAB", "home": "Washington", "away": "Cornell"}, aliases) is None


def novig(calls):
    from cryptography.hazmat.primitives import serialization as sz
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    k = Ed25519PrivateKey.generate()
    pem = k.private_bytes(sz.Encoding.PEM, sz.PrivateFormat.PKCS8, sz.NoEncryption()).decode()

    def get(url, headers, timeout):
        calls.append((url, headers))
        if "/events" in url:
            return Resp({"items": [{"eventId": "E", "description": "Detroit Pistons at Philadelphia 76ers", "status": "OPEN_PREGAME"}]})
        out = lambda s, bid: {"side": s, "bid": {"price": bid, "qty": 100}}
        return Resp({"items": [
            {"status": "OPEN", "marketType": "TOTAL", "strike": "226.5", "outcomes": [out("OVER", "0.47"), out("UNDER", "0.52")],
             "fee": {"preGame": {"coefficient": "0.03"}}},
            {"status": "OPEN", "marketType": "TOTAL", "strike": "228.5", "outcomes": [out("OVER", "0.40"), out("UNDER", "0.60")],
             "fee": {"preGame": {"coefficient": "0.03"}}}]})
    return books.Novig(get, "kid", pem.replace("\n", "\\n")), k


def test_novig_signed_reads_only(aliases):
    import base64
    calls = []
    n, k = novig(calls)
    o = n.offer(play(), aliases)
    assert (o.pick, o.price) == ("Over 226.5", 0.48) and o.all_in == pytest.approx(0.4875, abs=1e-4)
    url, h = calls[-1]
    path, q = url.split("novig.com")[1].split("?")
    text = "\n".join(["NOVIG-V3", h["Novig-Timestamp"], "GET", path, q,
                      "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"])
    k.public_key().verify(base64.b64decode(h["Novig-Signature"]), text.encode())
    assert "." not in q or "%2C" not in q
    assert "requests.post" not in open(books.__file__).read()


def test_one_broken_book_does_not_stop_the_other(aliases):
    class Bad:
        name = "Novig"

        def offer(self, *a):
            raise books.BookError("Novig 451 GEOLOCATION_NOT_FOUND")

    class Good:
        name = "Polymarket"

        def offer(self, *a):
            return books.Offer("Polymarket", "x", .4, .43, .11)
    s = books.Shop([Bad(), Good()])
    assert s.best(play(), aliases).book == "Polymarket" and not s.novig_ok()


def test_old_way_on_paper(aliases):
    rows = []
    r = one(aliases, yes_ask=0.55)                       # too dear to buy now, but the old way would have waited
    assert old_way.record(rows, [r], NOW) == 1 and old_way.record(rows, [r], NOW) == 0
    assert rows[0]["price"] == 0.49

    class K:
        def _get(self, path, params):
            return {"trades": [{"created_time": core.iso(NOW + timedelta(hours=1)), "yes_price": 47, "no_price": 53,
                                "count": 100, "taker_side": "no"}]}

        def markets(self, t):
            return {"T-226": {"result": "yes"}}
    old_way.update(rows, K(), START + timedelta(hours=4))
    assert rows[0]["status"] == "won" and old_way.summary(rows)["won"] == 1


def _round(monkeypatch, tmp_path, aliases, history=(), ask=0.60):
    """One full live main() round with fake Kalshi and phone; returns (buzzes, orders sent)."""
    import alert_gate
    import kalshi_submit
    from research_lab import pinnacle, public_data, sharp_bets
    now = core.datetime.now(core.timezone.utc)
    p = play(alert_time=core.iso(now - timedelta(minutes=5)), game_start=core.iso(now + timedelta(hours=6)))
    buzz, sent = [], []

    class Client:
        def get_pool_balances(self): return {}
        def get_all_orders(self, **k): return [dict(o, client_order_id=core.client_id(p["play_id"], core.et_day(now))) for o in history]
        def committed_cost_for_prefix(self, x): return 0.0
        def create_buy_order(self, **k):
            sent.append(k)
            return {"order_id": "o", "fill_count": "0"}
    monkeypatch.setattr(core, "LEDGER", tmp_path / "orders.csv")
    monkeypatch.setattr(core, "STATUS", tmp_path / "status.json")
    monkeypatch.setattr(old_way, "LEDGER", tmp_path / "old.csv")
    monkeypatch.setattr(core, "load_plays", lambda: [p])
    monkeypatch.setattr(core, "live_enabled", lambda: True)
    monkeypatch.setattr(core, "quiet", lambda n: False)
    monkeypatch.setattr(core, "tier_of", lambda x: "A")
    monkeypatch.setattr(kalshi_submit.KalshiSubmitClient, "from_env", classmethod(lambda c: Client()))
    monkeypatch.setattr(pinnacle, "lab_aliases", lambda: aliases)
    monkeypatch.setattr(run, "fetch_events", lambda s: ({x: [event([mkt("T-226", "Detroit vs Philadelphia: Total: Over 226.5 points scored", yes_ask=ask)])] for x in s}, []))
    monkeypatch.setattr(core, "same_game", lambda *a: True)
    monkeypatch.setattr(sharp_bets, "load_bets", lambda: [])
    monkeypatch.setattr(sharp_bets, "load_results", lambda: {})
    monkeypatch.setattr(alert_gate, "send_ack", lambda *a, **k: buzz.append(a[1]) or "receipt")
    monkeypatch.setattr(alert_gate, "acked", lambda *a: "")
    monkeypatch.setattr(alert_gate, "send", lambda *a, **k: True)
    monkeypatch.setattr(books, "Shop", lambda: type("S", (), {"best": lambda *a: None, "novig_ok": lambda s: False, "status": {}})())
    monkeypatch.setattr(public_data, "PublicKalshi", lambda: type("K", (), {"markets": lambda s, t: {}})())
    return buzz, sent


def test_full_rounds_buzz_once(aliases, monkeypatch, tmp_path):
    buzz, _ = _round(monkeypatch, tmp_path, aliases)
    for _ in range(3):
        run.main()
    assert len(buzz) == 1


def test_crash_after_buzz_does_not_repeat_it(aliases, monkeypatch, tmp_path):
    buzz, _ = _round(monkeypatch, tmp_path, aliases)
    monkeypatch.setattr(core, "summarize", lambda *a: 1 / 0)
    for _ in range(2):
        with pytest.raises(ZeroDivisionError):
            run.main()
    assert len(buzz) == 1


def test_lost_filled_order_is_recovered_not_buzzed(aliases, monkeypatch, tmp_path):
    o = {"order_id": "k", "ticker": "T-226", "outcome_side": "yes", "yes_price_dollars": "0.47", "initial_count_fp": "10",
         "fill_count_fp": "10", "status": "executed", "taker_fill_cost_dollars": "4.70"}
    buzz, sent = _round(monkeypatch, tmp_path, aliases, [o])
    run.main()
    rows = core.load()
    assert not buzz and not sent and len(rows) == 1
    assert rows[0]["status"] == core.FILLED and float(rows[0]["cost"]) == 4.70
