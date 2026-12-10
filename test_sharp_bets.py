"""Dec 10, 2026: Cole's real Sharp Plays bets -- confirm, settle at his stake/odds/line, summarize."""
import json
from datetime import datetime, timezone

import pytest

import alert_gate
from research_lab import sharp_bets as sb

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)


def play(**kw):
    p = {"play_id": "1-total", "league": "NCAAB", "game": "A at B", "home": "B", "away": "A", "market": "total",
         "pick": "Under 141", "side": "under", "line": "141.0", "game_start": "2026-12-10T02:00:00Z",
         "target_odds": "+103", "fair_prob": "0.5023", "status": "open"}
    p.update(kw)
    return p


def save(tmp_path, bets):
    d = tmp_path / "SHARP_PLAYS"
    d.mkdir(parents=True, exist_ok=True)
    (d / "my_bets.csv").write_text(sb.render_bets(bets))


def test_took_bet_settles_at_his_stake_and_odds(tmp_path):
    b = sb.make_bet(play(), action="took", book="Rebet", stake=5, odds="+105")
    save(tmp_path, [b])
    assert sb.settle([play()], NOW, tmp_path) == 0          # not final yet
    assert sb.settle([play(status="won")], NOW, tmp_path) == 1
    res = json.loads((tmp_path / "SHARP_PLAYS" / "my_results.json").read_text())[b["bet_id"]]
    assert res["status"] == "won" and res["pl"] == 5.25
    s = sb.summary([play(status="won")], [b], {b["bet_id"]: res})
    assert (s["won"], s["lost"], s["pl"], s["fill_rate"], s["at_or_better"]) == (1, 0, 5.25, 1.0, 1.0)


def test_missed_counts_for_fill_rate_not_record(tmp_path):
    m = sb.make_bet(play(play_id="2-total"), action="missed")
    t = sb.make_bet(play(), action="took", stake=5, odds="-110")
    s = sb.summary([], [m, t], {})
    assert s["took"] == 1 and s["missed"] == 1 and s["fill_rate"] == 0.5 and s["open"] == 1


def test_different_line_is_regraded(tmp_path):
    p = play(market="spread", pick="A +5", side="away", line="-5.0", status="lost")   # home -5 -> his A +5
    assert sb.pick_line(p) == 5.0
    b = sb.make_bet(p, action="took", stake=10, odds="-110", line_taken="6.5")
    save(tmp_path, [b])
    seen = []
    scores = lambda r: seen.append(r) or "won"                 # noqa: E731
    assert sb.settle([p], NOW, tmp_path, scores) == 1
    assert "(-6.5)" in seen[0]["question"]                     # graded at home -6.5 = A +6.5


def test_bad_input_rejected():
    with pytest.raises(ValueError):
        sb.make_bet(play(), action="took", stake=5, odds="abc")
    with pytest.raises(ValueError):
        sb.make_bet(play(), action="took", stake=0, odds="-110")


def test_sharp_plays_alerts_allowed():
    assert "sharp_plays" in alert_gate.ALLOWED


def test_price_as_percent():
    assert round(sb.parse_price("48%"), 4) == 2.0833 and round(sb.parse_price("48"), 4) == 2.0833
    assert sb.parse_price("+108") == 2.08 and sb.pct(2.0833) == "48%"
    b = sb.make_bet(play(), action="took", stake=5, odds="48%")
    assert b["odds"] == "48%" and b["decimal"] == 2.0833
