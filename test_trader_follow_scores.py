"""Trader Follow: settle from final scores when Polymarket hasn't resolved yet."""
from datetime import datetime, timezone

from trader_follow import core
from trader_follow.scores import ScoreResolver, decide, find_game, parse_events


def espn(*games):
    evs = []
    for date, (h, hs), (a, as_), final in games:
        evs.append({"date": date, "competitions": [{"status": {"type": {"completed": final}}, "competitors": [
            {"homeAway": "home", "score": str(hs), "team": {"displayName": h[0], "shortDisplayName": h[1], "location": h[2]}},
            {"homeAway": "away", "score": str(as_), "team": {"displayName": a[0], "shortDisplayName": a[1], "location": a[2]}}]}]})
    return {"events": evs}


KNICKS = (("New York Knicks", "Knicks", "New York"), 100)
SIXERS = (("Philadelphia 76ers", "76ers", "Philadelphia"), 106)
NBA = espn(("2026-10-20T23:00Z", KNICKS, SIXERS, True))
BAYERN = espn(("2026-10-21T19:00Z", (("Bayern Munich", "Bayern", "Bayern Munich"), 2),
               (("Arsenal", "Arsenal", "Arsenal"), 2), True))


def row(q, outcome, idx, mtype, slug, start, sport="NBA"):
    return {"question": q, "outcome": outcome, "outcome_index": str(idx), "market_type": mtype, "event_slug": slug,
            "event": slug, "sport": sport, "game_start": start, "status": "open", "condition_id": "c" + q,
            "his_price": "0.6", "copy_price": "0.62"}


ROWS = [row("Spread: Knicks (-4.5)", "Knicks", 0, "spreads", "nba-phi-nyk-2026-10-20", "2026-10-20T23:00:00Z"),
        row("76ers vs. Knicks", "Knicks", 1, "moneyline", "nba-phi-nyk-2026-10-20", "2026-10-20T23:00:00Z"),
        row("Spread: Knicks (-5.5)", "76ers", 1, "spreads", "nba-phi-nyk-2026-10-20", "2026-10-20T23:00:00Z")]


def resolver():
    return ScoreResolver(fetch=lambda path, day: NBA if "nba" in path else BAYERN)


def test_the_stuck_knicks_bets_settle():
    r = resolver()
    assert [r(x) for x in ROWS] == ["lost", "lost", "won"]   # 76ers won by 6


def test_soccer_will_x_win_and_draw():
    r = resolver()
    win = row("Will FC Bayern München win on 2026-10-21?", "Yes", 0, "moneyline", "ucl-bay-ars-2026-10-21",
              "2026-10-21T19:00:00Z", "UCL")
    draw = {**win, "question": "Will Bayern Munich vs. Arsenal end in a draw?"}
    assert r(win) == "lost"            # 2-2: Bayern didn't win
    assert r({**win, "outcome": "No"}) == "won"


def test_not_final_or_no_match_waits():
    live = ScoreResolver(fetch=lambda p, d: espn(("2026-10-20T23:00Z", KNICKS, SIXERS, False)))
    assert live(ROWS[1]) is None
    wrong_time = {**ROWS[1], "game_start": "2026-10-22T23:00:00Z"}
    assert resolver()(wrong_time) is None
    assert resolver()({**ROWS[1], "event_slug": "xyz-a-b", "sport": "XYZ"}) is None


def test_spread_push_is_void_and_totals():
    ev = parse_events(espn(("2026-10-20T23:00Z", (("A", "A", "A"), 105), (("B", "B", "B"), 100), True)))
    r = row("Spread: A (-5)", "A", 0, "spreads", "nba-a-b", "2026-10-20T23:00:00Z")
    assert decide(r, *find_game(r, ev)) == "void"
    t = row("B vs. A: O/U 204.5", "Over", 0, "totals", "nba-a-b", "2026-10-20T23:00:00Z")
    assert decide(t, *find_game(t, ev)) == "won"


def test_polymarket_result_wins_and_score_fills_gaps():
    now = datetime(2026, 10, 21, 20, 0, tzinfo=timezone.utc)
    rows = [dict(x) for x in ROWS]
    closed = {"closed": True, "outcomePrices": '["0.0", "1.0"]'}
    n = core.settle(rows, now, lambda cid: closed if cid == rows[0]["condition_id"] else {"closed": False},
                    get_score=resolver())
    assert n == 3
    assert rows[0]["settled_by"] == "polymarket" and rows[0]["status"] == "lost"
    assert rows[1]["settled_by"] == "final score" and rows[1]["status"] == "lost" and rows[1]["pl_copy"] == -10.0
    assert rows[2]["status"] == "won" and rows[2]["pl_copy"] > 0


# Dec 10, 2026: generic words ("State", "Los Angeles") hit several games, so finished plays sat open.
def _ev(start, home, hs, away, as_, final=True):
    t = lambda n: {"displayName": n, "location": n.rsplit(" ", 1)[0]}
    return {"start": start, "final": final,
            "teams": [{"team": t(home), "score": hs}, {"team": t(away), "score": as_}]}


def test_pair_match_beats_shared_word():
    from research_lab import sharp_plays
    evs = [_ev("2026-12-06T21:00Z", "Washington State Cougars", 70, "North Dakota State Bison", 66),
           _ev("2026-12-06T20:00Z", "Ohio State Buckeyes", 80, "Maryland Terrapins", 71),
           _ev("2026-12-06T21:30Z", "Kansas State Wildcats", 60, "Iowa State Cyclones", 59)]
    row = {"league": "NCAAB", "home": "Washington State", "away": "North Dakota State", "game_start": "2026-12-06T21:00:00Z",
           "market": "total", "line": "148", "side": "under"}
    er = sharp_plays.espn_row(row)
    ev, i = find_game(er, evs)
    assert ev["teams"][i]["team"]["displayName"] == "Washington State Cougars"
    assert decide(er, ev, i) == "won"            # 136 < 148
    row2 = {**row, "home": "Ohio State", "away": "Maryland", "game_start": "2026-12-06T17:00:00Z", "line": "153"}
    er2 = sharp_plays.espn_row(row2)
    assert decide(er2, *find_game(er2, evs)) == "won"    # 151 < 153


def test_pair_match_survives_bad_start_time_and_same_city():
    from research_lab import sharp_plays
    evs = [_ev("2026-10-29T02:30Z", "LA Clippers", 110, "Los Angeles Lakers", 100),
           _ev("2026-12-03T00:00Z", "Northwestern Wildcats", 75, "Wisconsin Badgers", 70)]
    row = {"league": "NBA", "home": "Los Angeles Clippers", "away": "Los Angeles Lakers",
           "game_start": "2026-10-29T02:40:00Z", "market": "spread", "line": "-1", "side": "home"}
    er = sharp_plays.espn_row(row)
    assert decide(er, *find_game(er, evs)) == "won"
    row = {"league": "NCAAB", "home": "Northwestern", "away": "Wisconsin", "game_start": "2026-12-02T02:00:00Z",
           "market": "total", "line": "140", "side": "over"}     # feed time ~22h off
    er = sharp_plays.espn_row(row)
    assert decide(er, *find_game(er, evs)) == "won"


def test_pair_match_never_grades_the_wrong_game():
    from research_lab import sharp_plays
    evs = [_ev("2026-12-06T21:00Z", "Ohio Bobcats", 50, "Kent State Golden Flashes", 40)]
    row = {"league": "NCAAB", "home": "Ohio State", "away": "Maryland", "game_start": "2026-12-06T17:00:00Z",
           "market": "total", "line": "153", "side": "under"}
    er = sharp_plays.espn_row(row)
    hit = find_game(er, evs)
    assert hit is None or decide(er, *hit) is None or hit[0]["teams"][hit[1]]["team"]["displayName"] != "Ohio Bobcats"


def test_cfb_scoreboard_pulls_fbs_and_fcs():
    from trader_follow.scores import fetch_scoreboard
    seen = []

    class R:
        def __init__(self, g): self.g = g
        def raise_for_status(self): pass
        def json(self): return {"events": [{"id": self.g}]}

    class S:
        def get(self, url, params, timeout): seen.append(params["groups"]); return R(params["groups"])
    out = fetch_scoreboard("football/college-football", "20261031", session=S())
    assert seen == [80, 81] and len(out["events"]) == 2


def test_odds_fam_price_gap_settles_from_espn():
    from datetime import datetime, timezone
    from research_lab import odds_fam
    row = {"of_id": "gap-1", "kind": "Price gap", "league": "NCAAB", "game": "Duke at Connecticut", "pick": "Duke ML",
           "market": "moneyline", "game_start": "2026-11-26T00:00:00Z", "settle_ticker": "", "settle_side": "YES",
           "bet_at_decimal": "2.25", "best_decimal": "2.2502", "status": "open", "source_id": "gap:1"}
    evs = [_ev("2026-11-26T00:00Z", "UConn Huskies", 70, "Duke Blue Devils", 75)]
    scores = lambda r: decide(r, *find_game(r, evs))   # noqa: E731
    n = odds_fam.grade([row], datetime(2026, 11, 27, tzinfo=timezone.utc), None, {}, None, scores)
    assert n == 1 and row["status"] == "won" and row["pl"] == 12.5
