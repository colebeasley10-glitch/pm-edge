"""Sharp Plays Kalshi auto-bet (Dec 21, 2026)."""
from datetime import datetime, timedelta, timezone

import pytest

from sharp_auto import core

NOW = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)   # 3 PM ET, after GO_LIVE
START = NOW + timedelta(hours=4)


def play(**kw):
    p = {"play_id": "111-total", "alert_time": core.iso(NOW - timedelta(minutes=10)), "league": "NBA",
         "game": "Detroit Pistons at Philadelphia 76ers", "home": "Philadelphia 76ers", "away": "Detroit Pistons",
         "game_start": core.iso(START), "market": "total", "pick": "Over 227", "side": "over", "line": "227.0",
         "target_decimal": "2.04", "status": "open", "clv": ""}
    p.update(kw)
    return p


def mkt(ticker, title, yes_ask=0.5, no_ask=0.5, status="active"):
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
    # expires before the game
    assert core.parse_dt(ordered[0]["expires_at"]) < START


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


def test_novig_alert_only_for_kalshi_misses():
    assert core.hand_note({"note": "game not on Kalshi"})
    assert core.hand_note({"note": "no Kalshi line at or better than the alert"})
    assert not core.hand_note({"note": "daily limit of 20 plays reached"})
    title, msg = core.novig_alert({"pick": "Over 140.5", "game": "SIUE at UMKC", "starts": core.iso(START)},
                                  {"target_decimal": "2.0688"})
    assert title == "✋ Novig: Over 140.5 · 48.3% or lower" and "Not on Kalshi" in msg and "Acknowledge" in msg


def test_size_risk_5_on_plus_win_5_on_minus():
    for p in (0.40, 0.48):
        n = core.size_for(p)
        assert n * p + core.taker_fee(p, n) <= 5.0
    for p in (0.55, 0.62, 0.70):
        n = core.size_for(p)
        assert n * (1 - p) - core.taker_fee(p, n) >= 5.0
        assert (n - 1) * (1 - p) - core.taker_fee(p, n - 1) < 5.0
    assert core.size_for(0.70, room=6.0) * 0.70 <= 6.0


def test_every_blocked_play_buzzes_once(monkeypatch):
    import alert_gate
    from sharp_auto import run
    now = START - timedelta(hours=3)
    base = {"mode": "live", "day": core.et_day(now), "starts": core.iso(START), "game": "A at B", "pick": "Over 1"}
    rows = [dict(base, play_id="a", status="rejected", note="Trading_is_not_currently_allowed_in_Washington"),
            dict(base, play_id="b", status="rejected", note="Trading_is_not_currently_allowed_in_Washington"),
            dict(base, play_id="c", status="skipped", note="game not on Kalshi", novig_pushed="0"),
            dict(base, play_id="d", status="rejected", note="insufficient_balance"),
            dict(base, play_id="e", status="skipped", note="daily limit of 20 plays reached"),
            dict(base, play_id="f", status="filled", note=""),
            dict(base, play_id="g", status="rejected", note="blocked")]
    sent = []
    monkeypatch.setattr(alert_gate, "send_ack", lambda s, t, m: sent.append(m) or "rcpt")
    assert run.buzz_hand_bets(rows, [], {"g"}, now) == 3
    assert "Kalshi blocked it" in sent[0] and "Not on Kalshi" in sent[2]
    assert run.buzz_hand_bets(rows, [], {"g"}, now) == 0          # never twice
    rows[0]["novig_pushed"] = ""
    assert run.buzz_hand_bets(rows, [], set(), START) == 0         # game started
    # button alert refused -> plain buzz instead
    monkeypatch.setattr(alert_gate, "send_ack", lambda *a: None)
    monkeypatch.setattr(run, "push", lambda *a, **k: True)
    assert run.buzz_hand_bets(rows, [], {"g"}, now) == 1 and rows[0]["novig_pushed"] == "1"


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


def test_order_expires_an_hour_before_or_ten_minutes_if_late(aliases):
    ev = {"KXNBATOTAL": [TOTALS]}
    exp = lambda now: core.plan([play(alert_time=core.iso(now))], [], ev, aliases, now, "dry")[0]
    assert core.parse_dt(exp(NOW)["expires_at"]) == START - timedelta(hours=1)
    late = START - timedelta(minutes=45)
    assert core.parse_dt(exp(late)["expires_at"]) == late + timedelta(minutes=10)
    r = exp(START - timedelta(minutes=20))
    assert r["status"] == core.SKIPPED and core.needs_hand(dict(r, mode="live"), START - timedelta(minutes=20))


def test_unfilled_goes_to_novig_only_after_kalshi_confirms():
    t = START - timedelta(minutes=50)
    r = _order()
    core.reconcile([r], _kalshi("resting"), t)          # past expiry but still listed live
    assert r["status"] == core.RESTING and not core.needs_hand(r, t)
    core.reconcile([r], [], t)                          # missing from the list: not proof either
    assert r["status"] == core.RESTING and not core.needs_hand(r, t)
    core.reconcile([r], _kalshi("canceled"), t)
    assert r["status"] == core.EXPIRED and core.needs_hand(r, t)      # ordered the day before: still buzzes
    assert "didn't fill" in core.novig_alert(r, {"target_decimal": "2.04"})[1]
    assert not core.needs_hand(dict(r, novig_pushed="1"), t)
    assert not core.needs_hand(r, START)


def test_filled_never_buzzes_and_partial_says_whats_left():
    t = START - timedelta(minutes=50)
    full, part, crumb = _order(), _order(), _order()
    core.reconcile([full], _kalshi("executed", "10"), t)
    core.reconcile([part], _kalshi("canceled", "4"), t)
    core.reconcile([crumb], _kalshi("canceled", "9"), t)
    assert not core.needs_hand(full, t) and not core.needs_hand(crumb, t) and core.needs_hand(part, t)
    assert "$2.88 left" in core.novig_alert(part, {"target_decimal": "2.04"})[1]


def test_late_novig_buzz_is_tagged_and_scored(monkeypatch, tmp_path):
    import alert_gate
    from sharp_auto import run
    t = START - timedelta(minutes=50)
    r = _order()
    core.reconcile([r], _kalshi("canceled"), t)
    monkeypatch.setattr(alert_gate, "send_ack", lambda *a: "rcpt")
    assert run.buzz_hand_bets([r], [], set(), t) == 1 and r["late_novig"] == "1"
    core.save([r], tmp_path / "o.csv")
    back = core.load(tmp_path / "o.csv")
    assert run.buzz_hand_bets(back, [], set(), t) == 0   # one buzz, even after a save/reload
    s = core.late_novig_summary(back, [{"play_id": "111-total", "action": "took", "bet_id": "b"}],
                                {"b": {"status": "won", "pl": 10.4}})
    assert s == {"buzzed": 1, "got": 1, "won": 1, "lost": 0, "pl": 10.4}
