"""Research Lab: Sharp Plays (Pinnacle steam -> shop-it-anywhere alerts, PAPER-tracked)."""
import sys

import streamlit as st

import data_sync  # noqa: E402  Nov 4, 2026: pull fresh CSVs; Streamlit Cloud misses bot commits
data_sync.sync()

for _m in [k for k in sys.modules if k == "research_lab.sharp_plays"]:
    del sys.modules[_m]   # Streamlit Cloud keeps old modules around
from research_lab import sharp_plays as sp  # noqa: E402
sys.modules.pop("research_lab.sharp_bets", None)
from research_lab import sharp_bets as sb  # noqa: E402

st.set_page_config(page_title="Research Lab: Sharp Plays", page_icon="🎯", layout="centered")
sys.modules.pop("odds_calc", None)
import odds_calc  # noqa: E402
odds_calc.render()
try:
    st.page_link("app.py", label="Back to SharpIQ", icon="⬅️")
except Exception:
    pass
st.title("Sharp Plays")
st.info("📝 **ALERTS + PAPER.** When Pinnacle's line moves hard on an NFL, college football, college basketball, NBA or NHL game "
        "(sharp money), you get the side that got bet, its fair price, and the highest price (%) still worth paying. "
        "Shop it on Rebet, Betr or any book; soft books often lag the move. Paper: 1u ($10) at the target price. "
        f"At most {sp.MAX_PER_DAY} a day, one per game. Your phone buzzes for every one except NFL; log what you got below.")

rows = sp.load()

# ------------------------------------------------------------ Dec 10, 2026: Cole's real bets
st.subheader("Your real bets")
try:
    my_bets = sb.read_remote()[0]          # straight from GitHub so a bet you just logged shows up
except Exception:
    my_bets = sb.load_bets()
my_res = sb.load_results()
_auto_b, _auto_r = sb.auto_bets()          # Dec 21, 2026: Kalshi auto-bets count as real bets
my_bets, my_res = my_bets + _auto_b, {**my_res, **_auto_r}
ms = sb.summary(rows, my_bets, my_res)
m1, m2, m3, m4 = st.columns(4)
m1.metric("Record", f"{ms['won']}-{ms['lost']}" + (f" ({ms['open']} open)" if ms["open"] else ""))
m2.metric("P/L", f"${ms['pl']:+.2f}")
m3.metric("ROI", "—" if ms["roi"] is None else f"{ms['roi'] * 100:+.1f}%")
m4.metric("Got the bet", "—" if ms["fill_rate"] is None else f"{ms['fill_rate'] * 100:.0f}%")
st.caption(f"Staked ${ms['staked']:,.2f} on {ms['took']} bets · missed {ms['missed']}"
           + ("" if ms["at_or_better"] is None else f" · got the max price or lower {ms['at_or_better'] * 100:.0f}% of the time")
           + ("" if ms["avg_ev"] is None else f" · avg EV at your odds {ms['avg_ev'] * 100:+.1f}%"))

conf = sb.latest(my_bets)
recent_open = [r for r in sorted(rows, key=lambda r: r.get("alert_time") or "", reverse=True)
               if r["league"] not in sp.NO_ALERT][:40]
want = st.query_params.get("play")
choices = [r["play_id"] for r in recent_open]
if want and want not in choices:
    hit = [r for r in rows if r["play_id"] == want]
    if hit:
        recent_open.insert(0, hit[0])
        choices.insert(0, want)
label = {r["play_id"]: f"{r['pick']} · {r['game']} · max {sb.pct(r['target_decimal'])}"
         + (" ✅" if conf.get(r["play_id"], {}).get("action") == "took" else
            " ❌" if conf.get(r["play_id"], {}).get("action") == "missed" else "")
         + (" 🤖" if r["play_id"] + "#auto" in conf else "") for r in recent_open}
if st.session_state.get("sharp_saved"):
    st.success(st.session_state.pop("sharp_saved"))
st.caption("Logging the same play again replaces your earlier entry for it.")

# Dec 21, 2026: one-tap answer from the "✋ Novig" buzz (Kalshi couldn't take the play).
# The exact stake/price come later from his daily screenshots; this records that he got it or tried.
_quick = next((r for r in rows if r["play_id"] == want), None) if want else None
if _quick is not None and _quick["play_id"] not in {b.get("play_id") for b in conf.values()}:
    st.markdown(f"**{_quick['pick']}** · {_quick['game']} · max {sb.pct(_quick['target_decimal'])}")
    q1, q2 = st.columns(2)
    _ans = None
    _tap = st.query_params.get("ans")          # one tap straight from the ✋ Novig notification
    if _tap == "got":
        _ans = sb.make_bet(_quick, action="took", book="Novig", stake=10.0, odds=sb.pct(_quick["target_decimal"]),
                           note="one-tap from Novig buzz; exact price from screenshot")
    elif _tap == "tried":
        _ans = sb.make_bet(_quick, action="missed", note="tried on Novig")
    if _tap:
        del st.query_params["ans"]
    if q1.button("✅ Got it on Novig", type="primary", use_container_width=True):
        _ans = sb.make_bet(_quick, action="took", book="Novig", stake=10.0, odds=sb.pct(_quick["target_decimal"]),
                           note="one-tap from Novig buzz; exact price from screenshot")
    if q2.button("🤷 Tried, didn't get it", use_container_width=True):
        _ans = sb.make_bet(_quick, action="missed", note="tried on Novig")
    if _ans is not None:
        try:
            sb.append_remote(_ans)
            st.session_state["sharp_saved"] = f"Saved: {_quick['pick']} — " + (
                "got it on Novig" if _ans["action"] == "took" else "tried, didn't get it")
            st.rerun()
        except Exception as exc:
            st.error(f"Not saved: {exc}")
    st.caption("Got a different stake or price? Use the form below to fix it.")

if choices:
    with st.form("log_sharp_bet"):
        pid = st.selectbox("Play", choices, index=choices.index(want) if want in choices else 0,
                           format_func=lambda k: label.get(k, k))
        play = next(r for r in recent_open if r["play_id"] == pid)
        got = st.radio("Did you get it?", ["Got it", "Missed"], horizontal=True)
        c1, c2 = st.columns(2)
        stake = c1.number_input("Stake ($)", min_value=0.0, value=5.0, step=1.0)
        odds = c2.text_input("Price you got (%)", value=sb.pct(play["target_decimal"]))
        c3, c4 = st.columns(2)
        own = sb.pick_line(play)
        line = c3.text_input("Line you got", value="" if own is None else f"{own:+g}" if play["market"] == "spread" else f"{own:g}")
        book = c4.text_input("Book", value="")
        if st.form_submit_button("Save", type="primary"):
            try:
                if got == "Got it":
                    lt = line.strip().replace("+", "")
                    lt = "" if own is None or lt == "" or float(lt) == own else lt
                    bet = sb.make_bet(play, action="took", book=book, stake=stake, odds=odds, line_taken=lt)
                else:
                    bet = sb.make_bet(play, action="missed")
                sb.append_remote(bet)
                st.session_state["sharp_saved"] = (f"Saved: {play['pick']} — "
                                                   + (f"${bet['stake']:.2f} at {bet['odds']}" if got == "Got it" else "missed"))
                st.rerun()      # reload so the totals and the table include it right away
            except Exception as exc:
                st.error(f"Not saved: {exc}")

took = [b for b in conf.values() if b.get("action") == "took"]
if took:
    st.dataframe([{"When": (b.get("logged_at") or "")[:16].replace("T", " "), "Bet": b["pick"], "Book": b.get("book") or "—",
                   "Stake": f"${float(b['stake']):.2f}", "Price": sb.pct(b["decimal"]), "Line": b.get("line_taken") or "alert line",
                   "Max price": sb.pct(sb.parse_price(b.get("target_odds"))) or "—",
                   "Result": my_res.get(b["bet_id"], {}).get("status", "open"),
                   "P/L": "—" if b["bet_id"] not in my_res else f"${my_res[b['bet_id']]['pl']:+.2f}"}
                  for b in sorted(took, key=lambda b: b.get("logged_at") or "", reverse=True)],
                 hide_index=True, width="stretch")

# Dec 27, 2026: +1c price-bump test (paper; the live Kalshi orders don't change)
sys.modules.pop("research_lab.price_bump", None)
from research_lab import price_bump as pbump  # noqa: E402
_pb = pbump.load()
if _pb:
    st.subheader("+1¢ bump test (paper)")
    st.caption("If a Kalshi order is still unfilled after 15 minutes, what if we raised it 1¢, never above fair? "
               "Extra bets are the ones the bump would have added.")
    _line = lambda x: f"{x['won']}-{x['lost']} · ${x['pl']:+.2f}"  # noqa: E731
    _tbl = []
    for _phase, _name in (("test", "Test (from Dec 27)"), ("look_back", "Look back (before)")):
        _s = pbump.summary([r for r in _pb if r["phase"] == _phase])
        if _s["orders"]:
            _tbl.append({"": _name, "Orders": _s["orders"], "Real orders": _line(_s["live"]),
                         "With the bump": _line(_s["bump"]), "Extra bets": _line(_s["extra"]),
                         "Extra bets' CLV (pts)": "—" if _s["extra"]["clv"] is None else f"{_s['extra']['clv'] * 100:+.1f}",
                         "Couldn't tell": _s["maybe"]})
    st.dataframe(_tbl, hide_index=True, width="stretch")

sys.modules.pop("research_lab.late_market", None)
from research_lab import late_market as lmkt  # noqa: E402
_lm = lmkt.load()
if _lm:
    _s = lmkt.summary(_lm)
    st.subheader("Misses at market test (paper)")
    st.caption("Kalshi orders that never filled, bought at the real market price when they expire (about an hour before the game).")
    st.dataframe([{"Bets": _s["bets"], "Record": f"{_s['won']}-{_s['lost']}", "P/L": f"${_s['pl']:+.2f}",
                   "CLV (pts)": "—" if _s["clv"] is None else f"{_s['clv'] * 100:+.1f}",
                   "Paid over fair (pts)": "—" if _s["over_fair"] is None else f"{_s['over_fair'] * 100:+.1f}"}],
                 hide_index=True, width="stretch")

st.subheader("Paper record (every alert, 1u = $10)")
s = sp.summary(rows)
c1, c2, c3, c4 = st.columns(4)
c1.metric("Record", f"{s['won']}-{s['lost']}")
c2.metric("P/L (1u = $10)", f"{s['pl']:+.2f}")
c3.metric("ROI", "—" if s["roi"] is None else f"{s['roi'] * 100:+.1f}%")
c4.metric("Beat the close", "—" if s["beat_close"] is None else f"{s['beat_close'] * 100:.0f}%")
st.caption("Beat the close = Pinnacle's last price before kickoff was better for our side than when we alerted. "
           "Above ~55% over 100+ plays means the moves are real; it shows up long before W-L does.")

if not rows:
    st.write("No plays yet. Pinnacle needs about 2 hours of history on a game before a move counts.")
else:
    recent = sorted(rows, key=lambda r: r.get("alert_time") or "", reverse=True)[:80]
    ts = sp.tier_summary(rows)
    st.caption("Ratings (Dec 10, 2026): " + " · ".join(
        f"{t} {x['won']}-{x['lost']}" + ("" if x["roi"] is None else f" ({x['roi'] * 100:+.0f}%)") for t, x in ts.items()))
    st.dataframe([{"When": (r["alert_time"] or "")[:16].replace("T", " "), "Rating": sp.tier(r), "Play": r["pick"], "Game": r["game"],
                   "Why": r["move"], "Fair": sb.pct(1 / float(r["fair_prob"])), "Max price": sb.pct(r["target_decimal"]),
                   "CLV (pts)": "—" if r.get("clv") in ("", None) else f"{float(r['clv']) * 100:+.1f}",
                   "Result": r["status"], "P/L": r.get("pl") or "—"} for r in recent],
                 hide_index=True, width="stretch")
