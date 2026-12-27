"""One Research Lab round (PAPER ONLY). Run: python -m research_lab.run

1. settle and mark every open paper position from Kalshi's official results;
2. load the main scanner's sportsbook snapshot (no Odds API calls);
3. fetch shared public Kalshi data once: markets, recent trade tape, open events;
4. let each frozen strategy decide independently and record into its own ledger;
5. reconcile every ledger, write research_lab/data/status.json, send the daily summary.
"""
from __future__ import annotations

import json
import sys
import traceback
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from research_lab import best_price, config, ev_data, maker_candidates, metrics, my_bets, pinnacle, report
from research_lab.fills import taker_fee
from research_lab.strategies.ev_finder import push_alerts, run_ev_finder, run_plays
from research_lab.context import RunContext
from research_lab.flow import aggregate
from research_lab.ledger import LedgerError, Store, iso, loads, now_utc, parse_dt, run_lock
from research_lab.public_data import PublicDataError, PublicKalshi
from research_lab.settle import settle_store, tickers_to_check
from research_lab.snapshot import load_snapshot
from research_lab.strategies.structural import run_structural
from research_lab.strategies.value import run_hybrid, run_value_only

RUNNERS = {
    config.VALUE_ONLY.key: run_value_only,
    config.HYBRID_SHARP_VALUE.key: run_hybrid,
    config.STRUCTURAL_ARB.key: run_structural,
    config.VALUE_ONLY_V2.key: run_value_only,
    config.HYBRID_SHARP_VALUE_V2.key: run_hybrid,
    config.EV_FINDER.key: lambda spec, store, ctx: run_ev(spec, store, ctx),
    config.EV_FINDER_V2.key: lambda spec, store, ctx: run_ev_plays(spec, store, ctx),
    config.EV_FINDER_V3.key: lambda spec, store, ctx: run_ev_plays(spec, store, ctx),
}


def _prop_board_push(title: str, message: str) -> bool:
    """Prop Board steam plays go straight to Cole's phone (Nov 4, 2026)."""
    import os
    import alert_gate
    return alert_gate.send("prop_board", title, message, os.getenv("STREAMLIT_APP_URL") or None,
                           url_title="Open SharpIQ")


def _sharp_plays_push(title: str, message: str, play: dict | None = None) -> bool:
    """Sharp Plays alerts go to Cole's phone (Dec 10, 2026); the link opens the page to log the bet."""
    import os
    from urllib.parse import quote
    import alert_gate
    app = (os.getenv("STREAMLIT_APP_URL") or "").rstrip("/")
    url = f"{app}/Research_Lab_Sharp_Plays?play={quote(play['play_id'])}" if app and play else (app or None)
    return alert_gate.send("sharp_plays", title, message, url, url_title="Log this bet")


def status_path(base: Path | None = None) -> Path:
    return Path(base or config.DATA_DIR) / "status.json"


def reconcile(store: Store) -> list[str]:
    """Internal consistency checks. Returns a list of problems (empty = reconciled)."""
    problems = []
    ids = Counter(p.get("position_id") for p in store.positions)
    problems += [f"duplicate position {k}" for k, n in ids.items() if n > 1]
    for p in store.positions:
        cost, fee, committed = (metrics.f(p.get(k), None) for k in ("cost", "fee", "committed"))
        if None in (cost, fee, committed) or abs(cost + fee - committed) > 0.011:
            problems.append(f"{p.get('position_id')}: committed != cost + fee")
        if p.get("status") in metrics.DONE and metrics.f(p.get("pl"), None) is None:
            problems.append(f"{p.get('position_id')}: settled without P/L")
        legs = loads(p.get("legs"), None)
        if legs and abs(sum(metrics.f(x.get("cost"), 0) for x in legs) - (cost or 0)) > 0.011:
            problems.append(f"{p.get('position_id')}: legs don't add up")
    s = metrics.summarize(store.positions)
    cash = config.STARTING_BANKROLL + s["net_pl"] - s["open_exposure"]
    if cash < -0.01:
        problems.append("bankroll below zero")
    return problems


def pinnacle_round(ctx: RunContext, kalshi, pinn, base: Path) -> dict:
    """Fetch Pinnacle prices (if due) and the matching Kalshi series; fill ctx.pinnacle_quotes."""
    payloads, info = pinnacle.fetch_due(pinn, ctx.now, base)
    ctx.pinnacle_payloads = payloads
    if 5 in payloads:                       # Nov 4, 2026: NCAA main lines for the pool model
        try:
            info["ncaaf_lines_saved"] = pinnacle.save_ncaaf_lines(payloads[5], ctx.now, base)
        except Exception as exc:            # never let the pool feed break the lab round
            info["errors"].append(f"ncaaf lines: {type(exc).__name__}: {str(exc)[:80]}")
    kalshi_events: dict[int, list] = {}
    for sid in payloads:
        evs = []
        for series in pinnacle.SPORTS[sid][1]:
            try:
                evs += kalshi.series_events(series)
            except PublicDataError:
                info["errors"].append(f"Kalshi series {series} unavailable")
        kalshi_events[sid] = evs
    ctx.pinnacle_events = {sid: pinnacle.events_from(p, pinnacle.SPORTS[sid][2], ctx.now) for sid, p in payloads.items()}
    quotes, markets, match_info = pinnacle.build_quotes(payloads, kalshi_events, ctx.now)
    ctx.pinnacle_quotes = quotes
    ctx.markets.update(markets)
    info.update(match_info)
    if not payloads and not info["errors"]:
        info["note"] = "no Pinnacle fetch due this round"
    return info


def ev_round(ctx: RunContext, base: Path, *, poly_fetch=None, odds_session=None, odds_key=None) -> dict:
    """Collect every venue's moneyline for games Pinnacle priced this round (for EV_FINDER)."""
    p = config.EV_FINDER.params
    games = ev_data.games_from_pinnacle(ctx.pinnacle_events, ctx.now, p["max_overround"])
    info = {"games": len(games), "errors": []}
    if games:
        info["kalshi_offers"] = ev_data.add_kalshi(games, ctx.pinnacle_quotes, ctx.markets, ctx.now, taker_fee)
        try:
            raw = (poly_fetch or ev_data.fetch_polymarket)(ctx.now)
            info["polymarket_offers"] = ev_data.add_polymarket(games, raw, ctx.now, p["polymarket_fee_rate"])
        except Exception as exc:
            info["errors"].append(f"Polymarket: {type(exc).__name__}")
    snap, binfo = ev_data.book_snapshot(ctx.now, base, session=odds_session, key=odds_key)
    info["books"] = binfo
    if games:
        info["book_offers"] = ev_data.add_books(games, snap, parse_dt(binfo.get("taken_at")))
    picks = ev_data.build_picks(games, ctx.pinnacle_quotes, ctx.markets, ctx.now, taker_fee)
    info["picks"] = len(picks)
    if picks:
        from research_lab.ledger import _atomic_write_text
        _atomic_write_text(base / "ev_board.json", json.dumps(
            {"at": iso(ctx.now), "books_taken_at": binfo.get("taken_at"), "rows": ev_data.pick_rows(picks)},
            default=str))
    # EV_FINDER v1 was frozen on football + basketball moneylines
    ctx.ev_games = [g for g in games if g.sport in pinnacle.ORIGINAL_SPORTS]
    ctx.picks = picks
    return info


def run_ev(spec, store, ctx) -> dict:
    res = run_ev_finder(spec, store, ctx)
    res["pushed"] = push_alerts(res.pop("alerts", []), store, ctx.now)
    return res


def run_ev_plays(spec, store, ctx) -> dict:
    res = run_plays(spec, store, ctx)
    res.pop("alerts", [])
    # only the newest Today's Plays version sends phone alerts (no duplicates across versions)
    # Oct 25, 2026: price-gap alerts now go out through Odds Fam (one feed, no duplicates)
    res["pushed"] = 0
    return res


def run_round(*, now: datetime | None = None, kalshi=None, base: Path | None = None,
              snapshot_path: Path | None = None, send_report: bool = True, pinn=None,
              poly_fetch=None, odds_session=None, odds_key=None) -> dict:
    now = now or now_utc()
    base = Path(base or config.DATA_DIR)
    kalshi = kalshi or PublicKalshi()
    out: dict = {"at": iso(now), "paper_only": True, "strategies": {}}
    with run_lock(base):
        stores: dict[str, Store] = {}
        for spec in config.RESEARCH_STRATEGIES:
            try:
                stores[spec.key] = Store(spec.key, base)
            except LedgerError as exc:
                out["strategies"][spec.key] = {"ok": False, "error": str(exc)}
        quotes, snap = load_snapshot(now, snapshot_path)
        snap["empty"] = not quotes
        out["snapshot"] = snap
        tickers = [q.ticker for q in quotes]
        for st in stores.values():
            tickers += tickers_to_check(st)
        tickers += my_bets.open_tickers(base)
        try:
            from research_lab import odds_fam as _of
            tickers += _of.open_tickers(base)
            tickers += _of.bet_tickers(base)
        except Exception:
            pass
        try:
            markets = kalshi.markets(tickers) if tickers else {}
        except PublicDataError:
            markets = {}
        # 1. settlement first, so freed bankroll is available this round
        for key, st in stores.items():
            out["strategies"].setdefault(key, {})["settle"] = settle_store(st, markets, now)
        try:
            out["my_bets"] = my_bets.settle_files(markets, now, base)   # your own logged bets
        except Exception as exc:
            out["my_bets"] = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        # 2. shared data
        ctx = RunContext(now=now, kalshi=kalshi, quotes=quotes, markets=markets)

        try:
            trades, complete = kalshi.trades(
                min_ts=int((now - timedelta(minutes=config.HYBRID_SHARP_VALUE.params["flow_lookback_min"])).timestamp()))
            ctx.flows = aggregate(trades, now - timedelta(minutes=config.HYBRID_SHARP_VALUE.params["flow_lookback_min"]))
            ctx.flow_complete = complete
        except PublicDataError:
            ctx.flow_complete = False
            ctx.notes.append("trade tape unavailable; Hybrid can't confirm flow this round")
        try:
            out["pinnacle"] = pinnacle_round(ctx, kalshi, pinn or pinnacle.PinnWire(), base)
        except Exception as exc:  # Pinnacle problems only affect the v2 strategies
            out["pinnacle"] = {"errors": [f"{type(exc).__name__}: {str(exc)[:160]}"]}
        try:   # Sharp Plays: Pinnacle steam -> shop-it-anywhere alerts (paper + push, no orders)
            from research_lab import sharp_plays
            from trader_follow.scores import ScoreResolver
            out["sharp_plays"] = sharp_plays.update(
                getattr(ctx, "pinnacle_events", {}) or {}, now, base,
                push=_sharp_plays_push if send_report else None,   # Dec 10, 2026: buzzes Cole directly
                scores=ScoreResolver())
        except Exception as exc:
            out["sharp_plays"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:   # Dec 10, 2026: settle Cole's real Sharp Plays bets
            from research_lab import sharp_bets
            out["sharp_bets"] = sharp_bets.settle(sharp_plays.load(base), now, base, ScoreResolver())
        except Exception as exc:
            out["sharp_bets"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:   # Dec 27, 2026: +1c price-bump test on the Sharp Plays Kalshi orders (paper replay, no orders)
            from research_lab import price_bump
            out["price_bump"] = price_bump.update(now, base, kalshi=kalshi)
        except Exception as exc:
            out["price_bump"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:   # Dec 27, 2026: what if the unfilled ones were bought at market when they expire? (paper)
            from research_lab import late_market
            out["late_market"] = late_market.update(now, base, kalshi=kalshi)
        except Exception as exc:
            out["late_market"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:   # Prop Board: Pinnacle player props, fair prices + prop steam alerts (paper + push)
            from research_lab import prop_board
            out["prop_board"] = prop_board.update(
                getattr(ctx, "pinnacle_payloads", {}) or {}, now, base,
                push=_prop_board_push if send_report else None,   # Nov 4, 2026: Prop Board buzzes itself
                box=prop_board.BoxScores() if send_report else None)
        except Exception as exc:
            out["prop_board"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:   # Cole's Plays (Nov 10, 2026): pick'em apps vs Pinnacle fair + the best of the top lanes, paper
            from research_lab import coles_plays, prop_board as _pbc
            out["coles_plays"] = coles_plays.update(_pbc.load_board(base).get("rows") or [], now, base,
                                                    box=_pbc.BoxScores() if send_report else None,
                                                    push=coles_plays._default_push if send_report else None)
        except Exception as exc:
            out["coles_plays"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:
            out["ev"] = ev_round(ctx, base, poly_fetch=poly_fetch, odds_session=odds_session, odds_key=odds_key)
        except Exception as exc:  # only affects the +EV Finder
            out["ev"] = {"errors": [f"{type(exc).__name__}: {str(exc)[:160]}"]}
        try:   # Odds Fam: the daily 3-15 play feed (prop steam, line steam, Kalshi/Polymarket price gaps)
            from research_lab import odds_fam
            from trader_follow.core import send_push as _of_send
            from trader_follow.scores import ScoreResolver as _OfScores
            from research_lab import prop_board as _pbm, sleeper as _slp
            try:
                _edges, out["sleeper"] = _slp.scan(_pbm.load_board(base).get("rows") or [], now, base)
            except Exception as exc:
                _edges, out["sleeper"] = [], {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            out["odds_fam"] = odds_fam.update(
                now, base, new_props=(out.get("prop_board") or {}).pop("new", []),
                new_lines=(out.get("sharp_plays") or {}).pop("new", []), picks=getattr(ctx, "picks", []) or [],
                markets=ctx.markets,
                push=(lambda t, m, u: _of_send(t, m, u, url_title="Open")) if send_report else None,
                scores=_OfScores(), pickem=_edges, box=_pbm.BoxScores() if send_report else None)
        except Exception as exc:
            out["odds_fam"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:   # Odds Fam v2: Target Price Board, closing prices, board-bet grading, CLV of his bets
            from research_lab import odds_fam as _of2, prop_board as _pb2
            out["odds_fam_board"] = _of2.update_board(now, base, prop_board_rows=_pb2.load_board(base).get("rows") or [],
                                                      picks=getattr(ctx, "picks", []) or [])
            out["odds_fam_board"]["bets_graded"] = _of2.settle_board_bets(
                now, base, markets=ctx.markets, box=_pb2.BoxScores() if send_report else None)
            out["odds_fam_board"]["clv_scored"] = _of2.score_clv(now, base)
        except Exception as exc:
            out["odds_fam_board"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:   # Bet Queue (paper): the top plays a day from lanes earning their place, at most 15
            from research_lab import bet_queue
            out["bet_queue"] = bet_queue.update(now, base)
        except Exception as exc:
            out["bet_queue"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:   # read-only export for the keyed Maker Bot workflow (no orders here)
            out["maker_candidates"] = maker_candidates.write(base, ctx.picks, ctx.markets, ctx.flows, now,
                                                             ctx.flow_complete)
        except Exception as exc:
            out["maker_candidates"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        try:   # read-only: was each new live Sharp pick cheaper on Polymarket?
            out["best_price"] = best_price.record(now, base, poly_fetch=poly_fetch)
        except Exception as exc:
            out["best_price"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
        if config.STRUCTURAL_ARB.key not in config.RETIRED:
            try:
                ctx.events = kalshi.open_events(config.STRUCTURAL_ARB.params["max_events"])
            except PublicDataError:
                ctx.notes.append("open events unavailable; Structural skipped this round")
        # 3. independent strategy decisions
        for spec in config.RESEARCH_STRATEGIES:
            st = stores.get(spec.key)
            if st is None:
                continue
            info = out["strategies"].setdefault(spec.key, {})
            try:
                res = RUNNERS[spec.key](spec, st, ctx)
                st.bump("markets_scanned", res.get("scanned", 0))
                if spec.key == config.STRUCTURAL_ARB.key:
                    out["structural_run"] = res
                info.update({"ok": True, **res})
                st.record_run(now, True, {k: v for k, v in res.items() if isinstance(v, int)})
            except Exception as exc:  # one broken strategy never stops the others
                info.update({"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                st.record_run(now, False, {"error": info["error"]})
                traceback.print_exc()
        # 4. reconcile and save
        all_ok = True
        for key, st in stores.items():
            problems = reconcile(st)
            out["strategies"][key]["reconcile_problems"] = problems[:10]
            all_ok = all_ok and not problems
            st.save(now)
        out["reconciled"] = all_ok and len(stores) == len(config.RESEARCH_STRATEGIES)
        out["data_failures"] = list(getattr(kalshi, "failures", []))[:20]
        out["book_errors"] = ctx.book_errors
        out["notes"] = ctx.notes[:20]
        _write_status(base, out, now, stores, send_report)
    return out


def _write_status(base: Path, out: dict, now: datetime, stores: dict, send_report: bool) -> None:
    path = status_path(base)
    prev = {}
    if path.exists():
        try:
            prev = json.loads(path.read_text() or "{}")
        except ValueError:
            prev = {}
    today = report.today_key(now)
    day_stats = prev.get("day_stats") if prev.get("day_stats", {}).get("day") == today else {"day": today}
    day_stats["data_failures"] = int(day_stats.get("data_failures", 0)) + len(out.get("data_failures") or [])
    sr = out.get("structural_run") or {}
    day_stats["structural_qualified"] = int(day_stats.get("structural_qualified", 0)) + int(sr.get("qualified", 0))
    day_stats["structural_filled"] = int(day_stats.get("structural_filled", 0)) + int(sr.get("filled", 0))
    status = {**prev, "last_run": out, "day_stats": day_stats}
    ok_all = all(v.get("ok") for v in out["strategies"].values())
    status["last_success" if ok_all else "last_failure"] = out["at"]
    if send_report:
        due = report.due_day(now, prev.get("report_sent"))
        if due:
            summaries = {config.SHARP_EXISTING_LABEL: metrics.sharp_summary()}
            for spec in config.RESEARCH_STRATEGIES:
                if spec.key in stores:
                    summaries[spec.label] = metrics.summarize(stores[spec.key].positions)
            title, lines = report.build(due, summaries, {s.label: stores[s.key] for s in config.RESEARCH_STRATEGIES
                                                         if s.key in stores},
                                        {"structural_today": {"qualified": day_stats.get("structural_qualified", 0),
                                                              "filled": day_stats.get("structural_filled", 0)},
                                         "data_failures_today": day_stats.get("data_failures", 0),
                                         "snapshot": out.get("snapshot"), "reconciled": out.get("reconciled")})
            if report.send(title, lines):
                status["report_sent"] = due
            status["last_report_preview"] = {"title": title, "lines": lines}
    from research_lab.ledger import _atomic_write_text
    _atomic_write_text(path, json.dumps(status, indent=1, sort_keys=True, default=str))


def main() -> int:
    try:
        out = run_round()
    except LedgerError as exc:
        print("RESEARCH_LAB_LOCKED_OR_CORRUPT", str(exc))
        return 1
    brief = {k: {kk: vv for kk, vv in v.items() if kk in {"ok", "scanned", "qualified", "filled", "no_fill", "error"}}
             for k, v in out["strategies"].items()}
    print("RESEARCH_LAB_ROUND", json.dumps({"at": out["at"], "snapshot": out.get("snapshot"), "strategies": brief,
                                            "reconciled": out.get("reconciled")}, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
