"""One Sharp Plays auto-bet round: python -m sharp_auto.run

Live only when SHARP_AUTO_ENABLED=1 and the Kalshi write keys are present; otherwise a dry run
that logs the orders it would have posted (mode=dry, no keys touched). See sharp_auto/core.py.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone

from sharp_auto import core


def kalshi_committed_today(client, now: datetime) -> float:
    """Today's spend per Kalshi's own order history (fees included, resting orders in full)."""
    return round(client.committed_cost_for_prefix(f"{core.PREFIX}{core.et_day(now).replace('-', '')}-"), 2)


def push(title: str, message: str, play_id: str | None = None, url_title: str = "Log this bet",
         html: bool = False) -> bool:
    try:
        import os
        from urllib.parse import quote
        import alert_gate
        app = (os.getenv("STREAMLIT_APP_URL") or "").rstrip("/")
        url = f"{app}/Research_Lab_Sharp_Plays?play={quote(play_id)}" if app and play_id else None
        if html and app:
            message = message.replace("{APP}", app)
        elif html:
            message, html = message.split("\n\n")[0], False
        return alert_gate.send("sharp_plays", title, message, None if html else url, url_title=url_title, html=html)
    except Exception as exc:
        print("push failed:", exc)
        return False


def check_acks(rows: list[dict], plays: list[dict], status: dict) -> set[str]:
    """One tap on the ✋ Novig buzz's Acknowledge = "got it on Novig" (logged to the bet tracker).
    Exact stake/price still come from his daily Novig screenshots."""
    import alert_gate
    from research_lab import sharp_bets
    by_id = {p["play_id"]: p for p in plays}
    done: set[str] = set()
    for r in rows:
        if not r.get("novig_receipt") or r.get("novig_ack"):
            if r.get("novig_ack") == "yes":
                done.add(r.get("play_id"))
            continue
        a = alert_gate.acked(r["novig_receipt"])
        if a == "expired":
            r["novig_ack"] = "expired"
        elif a == "yes":
            play = by_id.get(r["play_id"]) or {"play_id": r["play_id"], "pick": r.get("pick", ""),
                                               "game": r.get("game", ""), "league": r.get("league", "")}
            try:
                price = sharp_bets.pct(play.get("target_decimal")) or "50%"
                sharp_bets.append_remote(sharp_bets.make_bet(
                    play, action="took", book=r.get("hand_book") or "Novig",
                    stake=core.left_dollars(r) if (core.f(r.get("filled"), 0) or 0) > 0 else 10.0, odds=price,
                    note="one tap (Acknowledge) on hand-bet buzz; exact price from screenshot"
                         + (" (late: Kalshi didn't fill)" if r.get("late_novig") == "1" else "")))
                r["novig_ack"] = "yes"
                done.add(r["play_id"])
                status.setdefault("novig_acks", []).append(r.get("pick"))
            except Exception as exc:
                status["novig_ack_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    return done


def buzz_hand_bets(rows: list[dict], plays: list[dict], answered: set, now: datetime, shop=None,
                   aliases: dict | None = None) -> int:
    """For every play Kalshi couldn't take at the max price: find who has it and buzz once with the book
    and price. Nobody has it -> no buzz. A buzz that fails to send is tried again next round."""
    import alert_gate
    by_id, sent = {p["play_id"]: p for p in plays}, 0
    if core.quiet(now):
        return 0
    for r in rows:
        play = by_id.get(r.get("play_id"))
        if r.get("play_id") in answered or play is None or not core.needs_hand(r, now) or core.tier_of(play) == "B":
            continue
        offer = shop.best(play, aliases or {}) if shop else None
        if offer is not None and offer.all_in > core.max_prob(play) + 1e-9:
            offer = None
        if offer is None and shop is not None and shop.novig_ok():
            r["novig_pushed"] = core.NOWHERE
            continue
        title, msg = core.hand_alert(r, play, offer)
        receipt = alert_gate.send_ack("sharp_plays", title, msg)
        ok = bool(receipt) or push(title, msg.replace("\nTap Acknowledge once you get it.", ""))
        r["novig_receipt"], r["novig_pushed"] = receipt or "", "1" if ok else "0"
        r["hand_book"] = offer.book if offer else "Novig"
        if ok and r.get("style") != "now" and core.kalshi_missed(r):
            r["late_novig"] = "1"
        sent += ok
    return sent


def series_events_all(k, series: str, max_pages: int = 10) -> list[dict]:
    """Every open event of a series, following Kalshi's cursor (college basketball has far more than
    one page of 200; Dec 21, 2026: SIUE/UMKC sat on page 2 and was missed)."""
    from pmedge.kalshi import normalize_market
    from research_lab.public_data import with_matchup
    out, cursor = [], None
    for _ in range(max_pages):
        params = {"series_ticker": series, "status": "open", "with_nested_markets": "true", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        data = k._get("/events", params)
        for e in data.get("events") or []:
            ms = []
            for raw in e.get("markets") or []:
                m = normalize_market(raw)
                m["title"] = with_matchup(e.get("title") or "", m["title"])
                ms.append(m)
            out.append({"event_ticker": e.get("event_ticker") or "", "title": e.get("title") or "",
                        "series_ticker": series, "markets": ms})
        cursor = data.get("cursor")
        if not cursor or not data.get("events"):
            break
    return out


def fetch_events(series: set[str]) -> tuple[dict[str, list[dict]], list[str]]:
    from research_lab.public_data import PublicKalshi, PublicDataError
    k, out, errors = PublicKalshi(), {}, []
    for s in sorted(series):
        try:
            out[s] = series_events_all(k, s)
        except PublicDataError as exc:
            errors.append(f"{s}: {str(exc)[:80]}")
    return out, errors


def main() -> dict:
    now = datetime.now(timezone.utc)
    rows, plays = core.load(), core.load_plays()
    live = core.live_enabled()
    stop, avg_clv = core.paused(rows, plays)
    mode = "live" if live else "dry"
    status: dict = {"at": core.iso(now), "mode": mode, "paused": stop, "avg_clv_of_fills": avg_clv,
                    "stake": core.stake(), "max_plays": core.max_plays(), "daily_budget": core.daily_budget()}

    client = None
    if live:
        from kalshi_submit import KalshiSubmitClient
        client = KalshiSubmitClient.from_env()
        try:   # cash per Kalshi pool: API orders only use the cash in their market's pool
            pools = client.get_pool_balances() or {}
            status["cash_by_pool"] = {str(k): round(v, 2) for k, v in pools.items()}
            status["cash_total"] = round(sum(pools.values()), 2) if pools else None
        except Exception as exc:
            status["cash_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        history = client.get_all_orders(lookback_hours=72)
        lost = core.recover(rows, plays, history, now)   # orders from a round that crashed before saving
        if lost:
            status["recovered_orders"] = [f"{r['pick']} {r['status']}" for r in lost]
            rows.extend(lost)
        first = core.reconcile(rows, history, now)
        for r in first:
            title, msg = core.fill_alert(r)
            r["fill_pushed"] = "1" if push(title, msg) else "0"
        status["new_fills"] = len(first)

    open_tickers = sorted({r["ticker"] for r in rows if r.get("ticker") and (core.f(r.get("filled"), 0) or 0) > 0
                           and r.get("status") in {core.FILLED, core.RESTING}})
    if open_tickers:
        try:
            from research_lab.public_data import PublicKalshi
            status["settled"] = core.settle(rows, PublicKalshi().markets(open_tickers), now)
        except Exception as exc:
            status["settle_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"

    try:   # plays he already bet by hand stay his
        from research_lab import sharp_bets
        hand = {b["play_id"] for b in sharp_bets.load_bets() if b.get("action") == "took"}
    except Exception:
        hand = set()
    answered = check_acks(rows, plays, status) | hand
    try:
        from research_lab import sharp_bets
        answered |= {b["play_id"] for b in sharp_bets.load_bets()}
    except Exception:
        pass
    from sharp_auto import old_way
    paper = old_way.load()
    todo = core.new_plays(plays, rows, now, hand)
    status["new_plays"] = len(todo)
    if todo and stop:
        status["note"] = "auto-paused: filled bets are losing to the close; new plays stay manual"
        if not any(r.get("note") == "auto-pause alert" for r in rows):
            push("⏸ Kalshi auto-bet paused", "Filled bets are losing to Pinnacle's close on average. Bet by hand.")
            rows.append({"client_order_id": f"{core.PREFIX}pause", "placed_at": core.iso(now), "day": core.et_day(now),
                         "mode": mode, "status": core.SKIPPED, "note": "auto-pause alert"})
    elif todo:
        from research_lab.pinnacle import lab_aliases
        series = {core.SERIES.get(p["league"], {}).get(p["market"]) for p in todo} - {None}
        events, errors = fetch_events(series)
        status["kalshi_events"] = {k: len(v) for k, v in events.items()}
        if errors:
            status["kalshi_errors"] = errors
        room = None
        if live:
            day = core.et_day(now)
            spent = max(core.committed_today(rows, day), kalshi_committed_today(client, now))
            status["spent_today"] = spent
            room = core.daily_budget() - spent
        new = core.plan(todo, rows, events, lab_aliases(), now, mode, room=room, hand_bets=hand)
        old_way.record(paper, new, now)
        pushed = {x["play_id"]: x for x in rows if x.get("novig_receipt") or x.get("novig_pushed") in {"1", core.NOWHERE}}
        retried = {r["play_id"] for r in new}   # one row per play: a fresh try replaces a "not on Kalshi" skip
        rows[:] = [x for x in rows if not (core.retry_skip(x) and x.get("play_id") in retried)]
        for r in new:
            # Dec 21, 2026 fix: the old skip row was dropped above, so the same buzz went out every
            # round. Carry the earlier buzz over instead of sending it again.
            earlier = pushed.get(r["play_id"])
            if earlier is not None:
                for k in ("novig_pushed", "novig_receipt", "novig_ack", "hand_book"):
                    if earlier.get(k):
                        r[k] = earlier[k]
            elif r["play_id"] in core.ALREADY_BUZZED:
                r["novig_pushed"] = "1"
            if live and r["status"] == core.RESTING:
                core.place(client, r)
                if (core.f(r.get("filled"), 0) or 0) > 0:
                    title, msg = core.fill_alert(r)
                    r["fill_pushed"] = "1" if push(title, msg) else "0"
                if core.low_cash(r):
                    if not any(core.low_cash(x) for x in rows):
                        push("⚠️ Kalshi balance too low", f"Couldn't place {r['pick']}. Add money and it retries by itself.")
            rows.append(r)
        status["orders"] = [f"{r['pick']} -> {r.get('kalshi_pick') or '-'} {r['status']}"
                            + (f" {r['contracts']} @ {core.pct(r['price'])}" if r.get("contracts") else "")
                            + (f" ({r['note']})" if r.get("note") else "") for r in new]
    # Dec 29, 2026 fix: save before and right after the buzzes. A crash further down used to lose the
    # round, so the same buzzes went out again every 15 minutes.
    core.save(rows)
    if live:
        from research_lab.pinnacle import lab_aliases
        from sharp_auto.books import Shop
        shop = Shop()
        try:
            status["hand_alerts"] = buzz_hand_bets(rows, plays, answered, now, shop, lab_aliases())
        finally:
            core.save(rows)
        status["books"] = shop.status           # connected or not, never prices
    try:   # paper only: must never break the live round
        from research_lab.public_data import PublicKalshi
        try:
            old_way.update(paper, PublicKalshi(), now)
        finally:
            if paper:
                old_way.save(paper)
        status["old_way_paper"] = old_way.summary(paper)
    except Exception as exc:
        status["old_way_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    status["summary"] = core.summarize(rows, mode)
    try:
        from research_lab import sharp_bets
        status["late_novig"] = core.late_novig_summary(rows, sharp_bets.load_bets(), sharp_bets.load_results())
    except Exception as exc:
        status["late_novig_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    core.save(rows)
    core.STATUS.write_text(json.dumps(status, indent=2, default=str))
    print(json.dumps(status, indent=2, default=str))
    return status


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"::error title=Sharp auto-bet failed::{type(exc).__name__}: {str(exc)[:400]}")
        sys.exit(1)
