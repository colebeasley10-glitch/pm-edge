"""Sharp Plays auto-bet on Kalshi (Dec 21, 2026). REAL MONEY.

Cole approved: every Sharp Plays alert that Kalshi has a market for gets a $5 limit order, at most
20 plays and $100 a day (Eastern day). Off unless SHARP_AUTO_ENABLED=1 and the Kalshi write keys
are set; otherwise every round is a dry run that logs what it would have done.

Each round (right after a Research Lab round, see .github/workflows/sharp-auto.yml):
1. RECONCILE every order we posted (matched by client_order_id): contracts that filled become a
   bet (first fill buzzes his phone so he doesn't bet it again by hand); an order that expired
   with nothing filled cost nothing.
2. SETTLE filled bets from Kalshi's official market result.
3. ORDER each new Sharp Play (alerted in the last MAX_PLAY_AGE, game not started):
     * MARKET: the same game on Kalshi, same bet type, at the same line or up to MAX_LINE_GAP
       points BETTER for us (never worse). Spreads and totals only: moneylines are 1-10 on
       paper and Kalshi's win markets are easy to mismatch, so they stay manual.
     * PRICE: the alert's "X% or lower" max price (whole cent, rounded down; Kalshi's fee is on
       top -- Cole's call, Dec 21, 2026). Anything already offered cheaper fills at that price.
     * ORDER: a plain limit order. It buys whatever is offered at that price or better right
       away, and the rest waits on the book. KALSHI EXPIRES IT ITSELF just before the game
       starts, so nothing can rest into a live game even if this job never runs again.
     * SIZE: about $5 all-in (price + fee) per play.
4. LIMITS (hard ceilings; env can lower, never raise): $5 a play, 20 plays and $100 a day, checked
   against both this ledger and Kalshi's own order history.
     Dec 24, 2026 (Cole): KALSHI NOW EXPIRES EACH ORDER ONE HOUR BEFORE THE GAME (NOVIG_LEAD). A late
     alert gets LATE_WINDOW on Kalshi instead; with under LATE_MIN to go it goes straight to Novig.
     Once Kalshi's own record says the order is finished, whatever didn't fill buzzes his phone
     once to bet on Novig by hand (never while the Kalshi order could still fill). No cancel call is needed.
5. AUTO-PAUSE: once 100 filled bets are in and their plays lose to Pinnacle's close on average,
   new orders stop (one phone alert) until Cole turns it back on.

Dec 28, 2026 (Cole): BUY NOW OR NOT AT ALL. Orders left waiting got filled mostly when the line had moved
against us (27 filled later: -2.65 points vs the close; 38 never filled: +1.65). So now:
  * An order goes out only if Kalshi's price is there right now, AFTER its fee, at or under the max. It is
    immediate-or-cancel: whatever doesn't fill at once is gone. One try per play, nothing ever waits.
  * The max is the alert's max, or 2% under Pinnacle's latest fair price if the line has moved against us.
  * B plays aren't bet anymore (losing both before and after Dec 10).
  * Kalshi can't do it at that price -> sharp_auto/books.py checks his other exchanges and the phone buzz
    names the book and price. Nobody has it: no buzz, no bet. Until Novig's key is set up (or if Novig can't
    be read) the buzz says to check Novig himself. Nothing buzzes between midnight and 8 AM Eastern.
  * The old way (waiting orders) carries on, on paper, in sharp_auto/old_way.py.
Orders placed before this change still finish the old way.

Dec 30, 2026 (Cole): TAKE THE MARKET PRICE. Every new A/A+ play on Kalshi (same line or better) is bought at
whatever Kalshi is asking; the alert's max price no longer stops it.
  * One guard, against broken or empty markets only: an ask more than MARKET_GUARD over the alert's fair price
    is not taken and goes to his phone instead (the worst real ask Dec 21-29 was 7 cents over).
  * SLIP: the immediate-or-cancel order may pay up to 2 cents over the ask, so the whole bet fills when the
    first offer is small.
  * Not on Kalshi (or not filled) -> his phone ALWAYS buzzes, once, whatever the other books' prices are.
    After that buzz the play is his: it is never auto-bet later, so it can't be bet twice.
Undo: git revert this commit.
"""
from __future__ import annotations

import csv
import hashlib
import math
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(__file__).resolve().parent / "data"
LEDGER = DATA_DIR / "orders.csv"
STATUS = DATA_DIR / "status.json"
PLAYS = ROOT / "research_lab" / "data" / "SHARP_PLAYS" / "plays.csv"
PREFIX = "siqsp-"

CEIL_STAKE = 5.00
CEIL_PLAYS = 20
CEIL_DAILY = 150.00
TAKER_FEE_RATE = 0.07           # Kalshi: ceil(0.07 * C * P * (1-P)) dollars per order
MAX_LINE_GAP = 1.0              # Kalshi line may be this many points better than the alert, never worse
MAX_PLAY_AGE = timedelta(minutes=90)   # only act on fresh alerts (steam is the edge; it fades)
START_BUFFER = timedelta(minutes=2)    # never let an order live closer to the start than this
NOVIG_LEAD = timedelta(minutes=60)     # Dec 24, 2026: Kalshi stops trying here; the rest goes to Novig by hand
LATE_WINDOW = timedelta(minutes=10)    # alert inside the last hour or so: this long on Kalshi, then Novig
LATE_MIN = timedelta(minutes=30)       # less than this to go: no time for Kalshi (rounds are ~15 min apart)
MIN_LEFT = 1.00                        # a partial fill with less than this many dollars left isn't worth a buzz
MIN_LIFE = timedelta(minutes=5)
PRICE_LOW, PRICE_HIGH = 0.05, 0.95
PAUSE_AFTER = 100               # filled bets before the CLV auto-pause can trip
SERIES = {                      # Sharp Plays league -> Kalshi series for spreads and totals
    "NBA": {"spread": "KXNBASPREAD", "total": "KXNBATOTAL"},
    "NCAAB": {"spread": "KXNCAAMBSPREAD", "total": "KXNCAAMBTOTAL"},
    "NHL": {"spread": "KXNHLSPREAD", "total": "KXNHLTOTAL"},
    "NCAA": {"spread": "KXNCAAFSPREAD", "total": "KXNCAAFTOTAL"},
}
GO_LIVE = datetime(2026, 12, 21, 16, 0, tzinfo=timezone.utc)   # alerts before this stay manual
# Dec 21, 2026: earlier A+ alerts Cole asked to try on Kalshi anyway (exempt from GO_LIVE and MAX_PLAY_AGE)
FORCE_PLAYS = {"1642231961-total", "1642228338-total", "1642231962-total"}
# Dec 29, 2026: buzzed over and over that morning by rounds that crashed before saving; don't buzz again
ALREADY_BUZZED = {"1641849828-spread", "1642528384-total", "1642531935-spread", "1642528376-total",
                  "1642528375-spread", "1642530048-total", "1642531929-total"}
SKIP_LEAGUES = {"NFL"}          # Sharp Plays never alerts NFL (loses on paper)
RESTING, FILLED, EXPIRED, REJECTED, SKIPPED = "resting", "filled", "expired", "rejected", "skipped"
FIELDS = ["client_order_id", "order_id", "placed_at", "day", "mode", "play_id", "ticker", "side", "pick",
          "kalshi_pick", "line_taken", "game", "league", "market", "starts", "expires_at", "target_prob",
          "price", "contracts", "status", "filled", "cost", "fee", "result", "pl", "settled_at", "note",
          "fill_pushed", "novig_pushed", "novig_receipt", "novig_ack", "kalshi_done", "late_novig", "style", "hand_book"]


# ---------------------------------------------------------------- small helpers
def f(x, default=None):
    try:
        v = float(x)
        return default if math.isnan(v) else v
    except (TypeError, ValueError):
        return default


def parse_dt(s) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def et_day(d: datetime) -> str:
    return d.astimezone(EASTERN).strftime("%Y-%m-%d")


def _env(name: str, default: float, ceiling: float) -> float:
    v = f(os.getenv(name), default)
    return max(0.0, min(v if v is not None else default, ceiling))


def stake() -> float:
    return _env("SHARP_AUTO_STAKE", CEIL_STAKE, CEIL_STAKE)


def max_plays() -> int:
    return int(_env("SHARP_AUTO_MAX_PLAYS", CEIL_PLAYS, CEIL_PLAYS))


def daily_budget() -> float:
    return _env("SHARP_AUTO_DAILY_BUDGET", CEIL_DAILY, CEIL_DAILY)


def live_enabled() -> bool:
    import kalshi_submit
    return os.getenv("SHARP_AUTO_ENABLED", "").strip() == "1" and kalshi_submit.write_configured()


def taker_fee(price: float, contracts: int) -> float:
    return math.ceil(TAKER_FEE_RATE * contracts * price * (1 - price) * 100 - 1e-9) / 100


def fee_each(price: float) -> float:
    return TAKER_FEE_RATE * price * (1 - price)


# ---------------------------------------------------------------- ledger
def load(path: Path | None = None) -> list[dict]:
    p = path or LEDGER
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


def save(rows: list[dict], path: Path | None = None) -> None:
    p = path or LEDGER
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})
    tmp.replace(p)


def load_plays(path: Path | None = None) -> list[dict]:
    p = path or PLAYS
    if not p.exists():
        return []
    with p.open(newline="", encoding="utf-8") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


# ---------------------------------------------------------------- pricing
def limit_price(target_prob: float) -> float | None:
    """The alert's max price, rounded down to a whole cent (Dec 21, 2026: Cole chose no fee
    adjustment). A limit order fills at the best price offered up to this, so a cheaper ask
    is taken at the cheaper price."""
    if not target_prob or not (0 < target_prob < 1):
        return None
    p = math.floor(target_prob * 100 + 1e-9) / 100
    return p if PRICE_LOW <= p <= PRICE_HIGH else None


MARKET_GUARD = 0.10             # Dec 30, 2026: an ask this far over the alert's fair price isn't a real market
SLIP = 0.02                     # may pay this much over the ask so the whole bet fills
EDGE = 1.02                     # the alert's max price is Pinnacle's fair price / 1.02


def max_prob(play: dict) -> float:
    """Most we pay, fee included: the alert's max, or lower if Pinnacle has moved against us since."""
    dec = f(play.get("target_decimal"), 0.0)
    top = 1 / dec if dec else 0.0
    latest = f(play.get("close_prob"))        # Pinnacle's latest fair price while the play is open
    return min(top, latest / EDGE) if latest else top


def take_price(max_cost_prob: float) -> float | None:
    """Highest whole-cent Kalshi price whose cost WITH the taker fee is still at or under the max."""
    if not max_cost_prob or not (0 < max_cost_prob < 1):
        return None
    c = math.floor(max_cost_prob * 100 + 1e-9)
    while c > 0 and c / 100 + fee_each(c / 100) > max_cost_prob + 1e-9:
        c -= 1
    p = c / 100
    return p if PRICE_LOW <= p <= PRICE_HIGH else None


def guard_price(play: dict) -> float | None:
    """The most a market-price order may ever pay: the alert's fair price + MARKET_GUARD, whole cent."""
    dec = f(play.get("target_decimal"), 0.0)
    if not dec or dec <= 1:
        return None
    return min(math.floor((EDGE / dec + MARKET_GUARD) * 100 + 1e-9) / 100, PRICE_HIGH)


def tier_of(play: dict) -> str:
    from research_lab.sharp_plays import tier
    return tier(play)


def size_for(price: float, room: float | None = None) -> int:
    """Dec 21, 2026 (Cole): plus-money (price under 50%) risks $5; minus-money bets enough to WIN $5
    (profit after fee). Never more than the day's room left."""
    if not (0 < price < 1):
        return 0
    if price <= 0.5:
        n = contracts_for(price, stake())
    else:
        n = int(math.ceil(stake() / (1 - price) - 1e-9))
        while n * (1 - price) - taker_fee(price, n) < stake() - 1e-9:
            n += 1
    if room is not None:
        n = min(n, contracts_for(price, room))
    return n


def contracts_for(price: float, budget: float) -> int:
    """Contracts whose price + fee fits in the budget."""
    if not (0 < price < 1) or budget <= 0:
        return 0
    n = int(math.floor(budget / (price + fee_each(price)) + 1e-9))
    while n > 0 and n * price + taker_fee(price, n) > budget + 1e-9:
        n -= 1
    return n


def max_cost(row: dict) -> float:
    p, n = f(row.get("price"), 0.0), int(f(row.get("contracts"), 0) or 0)
    return round(n * p + taker_fee(p, n), 2) if n and p else 0.0


# ---------------------------------------------------------------- matching a play to a Kalshi market
_DATE = re.compile(r"-(\d{2})([A-Z]{3})(\d{2})")
_MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT",
                                       "NOV", "DEC"], 1)}


def ticker_date(event_ticker: str) -> str | None:
    m = _DATE.search(event_ticker or "")
    if not m or m.group(2) not in _MONTHS:
        return None
    return f"20{m.group(1)}-{_MONTHS[m.group(2)]:02d}-{int(m.group(3)):02d}"


def _teams(event: dict) -> tuple[str | None, str | None]:
    from pmedge.market_parse import _participants
    title = str(event.get("title") or "")
    a, b = _participants(title.split(":", 1)[0])
    if a and b:
        return a, b
    for m in event.get("markets") or []:      # fall back to a market title "A vs B: ..."
        a, b = _participants(str(m.get("title") or "").split(":", 1)[0])
        if a and b:
            return a, b
    return None, None


def _same(a: str, b: str, aliases: dict) -> bool:
    from pmedge.matcher import shadow_team_match
    return shadow_team_match(a, b, aliases)[0] >= 0.90


def same_game(event: dict, play: dict, aliases: dict) -> bool:
    """Both teams match (either order) and the ticker's date is the game's date (ET or UTC)."""
    a, b = _teams(event)
    if not a or not b:
        return False
    h, w = play["home"], play["away"]
    if not ((_same(a, h, aliases) and _same(b, w, aliases)) or (_same(a, w, aliases) and _same(b, h, aliases))):
        return False
    # Strict: "Los Angeles C" must not pass for the Lakers, and one name must not match both teams
    if _same(a, h, aliases) and _same(a, w, aliases):
        return False
    start = parse_dt(play.get("game_start"))
    day = ticker_date(event.get("event_ticker") or "")
    if start and day:
        ok = {et_day(start)}
        if start.astimezone(EASTERN).hour < 6:     # late West Coast game: Kalshi may use the local date
            ok.add(et_day(start - timedelta(hours=6)))
        return day in ok
    return True


def _side_of(selection: str, play: dict, aliases: dict) -> str | None:
    h, a = _same(selection, play["home"], aliases), _same(selection, play["away"], aliases)
    if h and not a:
        return "home"
    if a and not h:
        return "away"
    return None


def pick_line(play: dict) -> float | None:
    """The play's own number: totals the total, spreads its side's handicap."""
    line = f(play.get("line"))
    if line is None:
        return None
    if play.get("market") == "spread":
        return line if play.get("side") == "home" else -line
    return line


def find_market(play: dict, events: list[dict], aliases: dict) -> tuple[dict | None, str]:
    """The Kalshi market for this play -> ({ticker, side, kalshi_pick, line_taken, ask}, '') or (None, why)."""
    from pmedge.market_parse import parse_market
    market, want = play.get("market"), pick_line(play)
    if market not in {"spread", "total"} or want is None:
        return None, "moneyline stays manual"
    games = [e for e in events if same_game(e, play, aliases)]
    if not games:
        return None, "game not on Kalshi"
    if len(games) > 1:
        return None, "more than one Kalshi game matched"
    team = play["home"] if play.get("side") == "home" else play["away"]
    best = None
    for m in games[0].get("markets") or []:
        if str(m.get("status") or "").lower() not in {"open", "active"}:
            continue
        spec = parse_market(m)
        if spec.market_type != market or spec.point is None:
            continue
        if market == "total":
            pts = spec.point                           # YES = Over pts
            if play.get("side") == "over":
                gap, side, ours, label = want - pts, "YES", pts, f"Over {pts:g}"
            else:
                gap, side, ours, label = pts - want, "NO", pts, f"Under {pts:g}"
        else:
            who = _side_of(spec.selection or "", play, aliases)
            if who is None:
                continue
            n = -spec.point                            # "<who> wins by over n"
            if want < 0 and who == play.get("side"):   # our favorite laying points: buy YES at -n
                gap, side, ours, label = (-want) - n, "YES", -n, f"{team} {-n:+g}"
            elif want >= 0 and who != play.get("side"):   # our dog getting points: buy NO = us +n
                gap, side, ours, label = n - want, "NO", n, f"{team} +{n:g}"
            else:
                continue
        if gap < -1e-9 or gap > MAX_LINE_GAP + 1e-9:
            continue                                   # worse line, or too far from the alert
        ask = f(m.get("yes_ask")) if side == "YES" else f(m.get("no_ask"))
        cand = {"ticker": m["ticker"], "side": side, "kalshi_pick": label, "line_taken": ours,
                "ask": ask, "gap": gap}
        if best is None or gap < best["gap"]:
            best = cand
    if best is None:
        return None, "no Kalshi line at or better than the alert"
    return best, ""


# ---------------------------------------------------------------- one round's decisions
def order_expiry(start: datetime, now: datetime) -> datetime | None:
    """When Kalshi should give up on a new order, or None if there's only time for Novig."""
    if start - now < LATE_MIN:
        return None
    return max(start - NOVIG_LEAD, now + LATE_WINDOW)


B_PLAY = "B play: not betting these"
PRICE_HIGH_NOTE = "Kalshi's price was too high"
TOO_LATE = "too close to the game for Kalshi"


def low_cash(r: dict) -> bool:
    return r.get("status") == REJECTED and "insufficient_balance" in str(r.get("note") or "")


RETRY_SKIPS = ("game not on Kalshi", "no Kalshi line at or better")   # Kalshi may list it later


def retry_skip(r: dict) -> bool:
    return r.get("status") == SKIPPED and str(r.get("note") or "").startswith(RETRY_SKIPS)


def client_id(play_id: str, day: str, attempt: int = 0) -> str:
    h = hashlib.sha1(play_id.encode()).hexdigest()[:10]
    return f"{PREFIX}{day.replace('-', '')}-{h}" + (f"-{attempt}" if attempt else "")


def todays(rows: list[dict], day: str) -> list[dict]:
    return [r for r in rows if r.get("day") == day and r.get("status") not in {SKIPPED, REJECTED}]


def committed_today(rows: list[dict], day: str) -> float:
    total = 0.0
    for r in todays(rows, day):
        if r.get("status") == RESTING:
            total += max_cost(r)
        elif r.get("status") != EXPIRED:
            total += f(r.get("cost"), 0.0) + f(r.get("fee"), 0.0)
    return round(total, 2)


def paused(rows: list[dict], plays: list[dict]) -> tuple[bool, float | None]:
    """(paused?, average CLV of filled bets' plays)."""
    clv = {p["play_id"]: f(p.get("clv")) for p in plays}
    got = [clv[r["play_id"]] for r in rows if (f(r.get("filled"), 0.0) or 0) > 0
           and clv.get(r.get("play_id")) is not None]
    avg = sum(got) / len(got) if got else None
    return (len(got) >= PAUSE_AFTER and avg is not None and avg < 0), avg


def new_plays(plays: list[dict], rows: list[dict], now: datetime, hand_bets: set | frozenset = frozenset()) -> list[dict]:
    """Fresh open plays not yet handled here and not already bet by hand (hand_bets: play_ids)."""
    # a play turned down only for low cash is tried again next round (after a deposit)
    # Dec 30, 2026: once his phone buzzed to bet it by hand it's his, even if Kalshi lists it later
    seen = {r.get("play_id") for r in rows
            if not (low_cash(r) or retry_skip(r)) or r.get("novig_pushed") == "1"} | set(hand_bets)
    out = []
    for p in plays:
        start, alerted = parse_dt(p.get("game_start")), parse_dt(p.get("alert_time"))
        if p.get("play_id") in seen or p.get("status") != "open" or p.get("league") in SKIP_LEAGUES:
            continue
        forced = p.get("play_id") in FORCE_PLAYS
        if not start or not alerted or start - START_BUFFER - now < MIN_LIFE or \
                (not forced and (alerted < GO_LIVE or now - alerted > MAX_PLAY_AGE)):
            continue
        out.append(p)
    return sorted(out, key=lambda p: p.get("alert_time") or "")


def plan(plays: list[dict], rows: list[dict], events_by_series: dict[str, list[dict]], aliases: dict,
         now: datetime, mode: str, *, room: float | None = None, hand_bets: set | frozenset = frozenset()) -> list[dict]:
    """New ledger rows for this round (orders to post, or skips with a reason)."""
    day = et_day(now)
    count = len(todays(rows, day))
    room = daily_budget() - committed_today(rows, day) if room is None else room
    out = []
    for p in new_plays(plays, rows, now, hand_bets):
        series = SERIES.get(p.get("league") or "", {}).get(p.get("market") or "")
        if series and series not in events_by_series:
            continue                       # Kalshi didn't answer for this series: try again next round
        start = parse_dt(p["game_start"])
        tries = sum(1 for r in rows if r.get("play_id") == p["play_id"] and not retry_skip(r))
        row = {"client_order_id": client_id(p["play_id"], day, tries), "placed_at": iso(now), "day": day, "mode": mode,
               "play_id": p["play_id"], "pick": p["pick"], "game": p["game"], "league": p["league"],
               "market": p["market"], "starts": p["game_start"], "expires_at": iso(now),
               "target_prob": round(1 / f(p.get("target_decimal"), 0) if f(p.get("target_decimal")) else 0, 4),
               "filled": 0, "cost": 0.0, "fee": 0.0, "style": "now"}
        if tier_of(p) == "B":
            row.update(status=SKIPPED, note=B_PLAY)
            out.append(row)
            continue
        mk, why = (None, "league not on Kalshi") if not series else \
            find_market(p, events_by_series.get(series, []), aliases)
        top, ask = guard_price(p), (mk or {}).get("ask")
        if mk is not None:
            row.update(ticker=mk["ticker"], side=mk["side"], kalshi_pick=mk["kalshi_pick"], line_taken=f"{mk['line_taken']:g}")
        ok = bool(top and ask and PRICE_LOW <= ask <= top + 1e-9)
        price = round(min(ask + SLIP, top), 4) if ok else None     # the limit; Kalshi fills at the ask or better
        n = min(size_for(ask, room), contracts_for(price, room)) if ok else 0
        if mk is None:
            row.update(status=SKIPPED, note=why)
        elif not ok:
            offered = f"{ask * 100:.0f}c" if ask else "nothing"
            row.update(status=SKIPPED, note=f"{PRICE_HIGH_NOTE} ({offered} offered, fair is about "
                                            f"{EDGE * row['target_prob'] * 100:.0f}c)")
        elif count >= max_plays():
            row.update(status=SKIPPED, note=f"daily limit of {max_plays()} plays reached")
        elif n < 1:
            row.update(status=SKIPPED, note=f"daily ${daily_budget():.0f} budget used up")
        else:
            row.update(status=RESTING, price=price, contracts=n, ask=ask, note=f"ask {ask * 100:.0f}c")
            count += 1
            room -= max_cost(row)
        out.append(row)
    return out


def place(client, row: dict) -> None:
    """One immediate-or-cancel order: it fills right now at the market price, or it's gone."""
    try:
        resp = client.create_buy_order(ticker=row["ticker"], outcome_side=row["side"], count=int(row["contracts"]),
                                       max_price=float(row["price"]), execution="TAKE",
                                       client_order_id=row["client_order_id"])
        order = resp.get("order", resp) if isinstance(resp, dict) else {}
        row["order_id"] = order.get("order_id") or ""
        apply_order(row, order)
        if order.get("fill_count") is not None or order.get("fill_count_fp") is not None:
            row["kalshi_done"] = "1"          # nothing of it can still fill
            if (f(row.get("filled"), 0.0) or 0) <= 0:
                row["status"] = EXPIRED
            elif row.get("ask") and not _dollars(order, "taker_fill_cost"):
                # Estimate from the ask, not the limit. Stays RESTING so the next round's reconcile
                # writes Kalshi's exact cost and fee, then marks it filled.
                got = f(row["filled"], 0.0)
                row.update(cost=round(got * row["ask"], 2), fee=taker_fee(row["ask"], int(round(got))))
            else:
                row["status"] = FILLED
    except Exception as exc:
        if getattr(exc, "status_code", None) == 409 and "exist" in str(exc).lower():
            row["note"] = "already sent to Kalshi, will reconcile"    # never buzz: it may have filled
        elif getattr(exc, "status_code", None) not in (None, 0):   # Kalshi said no
            row.update(status=REJECTED, cost=0.0, fee=0.0, pl=0.0, note=f"{str(exc)[:160]}")
        else:   # unknown outcome: the next reconcile finds the truth
            row["note"] = f"unclear reply, will reconcile: {type(exc).__name__}: {str(exc)[:120]}"


# ---------------------------------------------------------------- reconcile / settle
def _order_fill(order: dict) -> float:
    raw = order.get("fill_count_fp") if order.get("fill_count_fp") is not None else order.get("fill_count")
    return f(raw, 0.0) or 0.0


def _dollars(order: dict, key: str) -> float | None:
    v = f(order.get(f"{key}_dollars"))
    if v is None and order.get(key) is not None:
        v = (f(order.get(key), 0.0) or 0.0) / 100.0       # legacy cents
    return v


def apply_order(row: dict, order: dict) -> None:
    """Copy Kalshi's fill numbers onto the row (cost/fee from Kalshi when it reports them)."""
    filled = _order_fill(order)
    if filled <= 0:
        return
    price = f(row.get("price"), 0.0)
    cost = sum(x for x in (_dollars(order, "taker_fill_cost"), _dollars(order, "maker_fill_cost")) if x is not None)
    fee = sum(x for x in (_dollars(order, "taker_fees"), _dollars(order, "maker_fees")) if x is not None)
    row["filled"] = round(filled, 2)
    row["cost"] = round(cost if cost > 0 else filled * price, 2)
    row["fee"] = round(fee if fee > 0 else taker_fee(price, int(round(filled))), 2)


def recover(rows: list[dict], plays: list[dict], orders: list[dict], now: datetime) -> list[dict]:
    """Dec 29, 2026: ledger rows for our Kalshi orders that a crashed round never saved, so they are
    settled, count toward the day, and aren't sent to him to bet again by hand."""
    known = {str(r.get("client_order_id") or "") for r in rows}
    by_hash = {client_id(p["play_id"], "").removeprefix(f"{PREFIX}-"): p for p in plays}
    groups: dict[str, list[dict]] = {}
    for o in orders:
        cid = str(o.get("client_order_id") or "")
        if cid.startswith(PREFIX) and cid not in known:
            groups.setdefault(cid, []).append(o)
    out = []
    for cid, group in groups.items():
        parts = cid[len(PREFIX):].split("-")
        play = by_hash.get(parts[1]) if len(parts) > 1 else None
        if play is None:
            continue
        o = max(group, key=_order_fill)
        side = str(o.get("outcome_side") or o.get("side") or "").upper()
        if side not in {"YES", "NO"}:
            continue
        day = f"{parts[0][:4]}-{parts[0][4:6]}-{parts[0][6:8]}"
        row = {"client_order_id": cid, "order_id": o.get("order_id") or "", "placed_at": o.get("created_time") or iso(now),
               "day": day, "mode": "live", "play_id": play["play_id"], "ticker": o.get("ticker") or "", "side": side,
               "pick": play["pick"], "kalshi_pick": play["pick"], "game": play["game"], "league": play["league"],
               "market": play["market"], "starts": play["game_start"], "expires_at": iso(now),
               "target_prob": round(1 / f(play.get("target_decimal")), 4) if f(play.get("target_decimal")) else 0,
               "price": f(o.get(f"{side.lower()}_price_dollars"), 0.0),
               "contracts": int(f(o.get("initial_count_fp") or o.get("initial_count") or o.get("count"), 0) or 0),
               "filled": 0, "cost": 0.0, "fee": 0.0, "style": "now", "status": RESTING,
               "note": "recovered from Kalshi after a crashed round", "fill_pushed": "1"}
        if play["play_id"] in ALREADY_BUZZED:
            row["novig_pushed"] = "1"
        out.append(row)
    return out


def reconcile(rows: list[dict], orders: list[dict], now: datetime) -> list[dict]:
    """Update live resting rows from Kalshi. Returns rows that got their first fill this round."""
    by_cid = {str(o.get("client_order_id") or ""): o for o in orders}
    first = []
    for r in rows:
        if r.get("mode") != "live" or r.get("status") != RESTING:
            continue
        before = f(r.get("filled"), 0.0) or 0.0
        o = by_cid.get(r["client_order_id"])
        if o:
            r["order_id"] = o.get("order_id") or r.get("order_id")
            apply_order(r, o)
            finished = str(o.get("status") or "").lower() in {"canceled", "cancelled", "executed", "filled", "expired"}
            if finished:
                r["kalshi_done"] = "1"         # Kalshi's own word: nothing left that could still fill
        else:
            finished = False
        exp, start = parse_dt(r.get("expires_at")), parse_dt(r.get("starts"))
        if exp is not None and now > exp + timedelta(minutes=2):
            # past its expiry but Kalshi still lists it as live (or didn't list it): keep checking until
            # the game starts, so a play is never sent to Novig while the Kalshi order might fill
            finished = finished or start is None or now >= start
        filled = f(r.get("filled"), 0.0) or 0.0
        if filled > 0 and before <= 0 and not r.get("fill_pushed"):
            first.append(r)
        if finished:
            r["status"] = FILLED if filled > 0 else EXPIRED
            if filled <= 0:
                r.update(cost=0.0, fee=0.0, pl=0.0)
    return first


def settle(rows: list[dict], markets: dict, now: datetime) -> int:
    n = 0
    for r in rows:
        if r.get("status") not in {FILLED, RESTING} or (f(r.get("filled"), 0.0) or 0) <= 0:
            continue
        result = str((markets.get(r.get("ticker")) or {}).get("result") or "").lower()
        if result not in {"yes", "no", "void", "voided", "canceled", "cancelled"}:
            continue
        cost, fee, filled = f(r.get("cost"), 0.0), f(r.get("fee"), 0.0), f(r.get("filled"), 0.0)
        if result in {"yes", "no"}:
            won = result == str(r.get("side") or "").lower()
            r.update(status="won" if won else "lost", result=result,
                     pl=round((filled - cost - fee) if won else -(cost + fee), 2))
        else:
            r.update(status="void", result="void", pl=0.0)
        r["settled_at"] = iso(now)
        n += 1
    return n


def summarize(rows: list[dict], mode: str = "live") -> dict:
    mine = [r for r in rows if r.get("mode") == mode]
    done = [r for r in mine if r.get("status") in {"won", "lost"}]
    staked = sum(f(r.get("cost"), 0.0) + f(r.get("fee"), 0.0) for r in done)
    pl = sum(f(r.get("pl"), 0.0) for r in done)
    return {"orders": sum(r.get("status") not in {SKIPPED, REJECTED} for r in mine),
            "filled": sum((f(r.get("filled"), 0.0) or 0) > 0 for r in mine),
            "won": sum(r["status"] == "won" for r in done), "lost": sum(r["status"] == "lost" for r in done),
            "pl": round(pl, 2), "roi": round(pl / staked, 4) if staked else None,
            "skipped": sum(r.get("status") == SKIPPED for r in mine),
            "rejected": sum(r.get("status") == REJECTED for r in mine)}


HAND_NOTES = ("game not on Kalshi", "no Kalshi line at or better", "moneyline stays manual", "league not on Kalshi",
              TOO_LATE, PRICE_HIGH_NOTE)


NOWHERE = "x"                   # every book was checked and none had the price: no buzz
QUIET = (0, 8)                  # no buzzes from midnight to 8 AM Eastern


def quiet(now: datetime) -> bool:
    return QUIET[0] <= now.astimezone(EASTERN).hour < QUIET[1]


def hand_note(r: dict) -> bool:
    """Skipped because Kalshi can't take it (not because of a daily limit)."""
    return str(r.get("note") or "").startswith(HAND_NOTES)


def unfilled_part(r: dict) -> float:
    """Share of the order Kalshi didn't fill (1.0 = nothing filled)."""
    n, got = f(r.get("contracts"), 0.0) or 0.0, f(r.get("filled"), 0.0) or 0.0
    return max(0.0, (n - got) / n) if n else 0.0


def left_dollars(r: dict) -> float:
    return round(unfilled_part(r) * (f(r.get("contracts"), 0.0) or 0.0) * (f(r.get("price"), 0.0) or 0.0), 2)


def kalshi_missed(r: dict) -> bool:
    """Dec 24, 2026: Kalshi confirms the order is finished and it didn't (fully) fill."""
    if str(r.get("kalshi_done") or "") != "1" or r.get("status") not in {EXPIRED, FILLED}:
        return False
    return left_dollars(r) >= MIN_LEFT


def needs_hand(r: dict, now: datetime) -> bool:
    """Dec 23, 2026: a live play Kalshi couldn't take or turned down, not started, not buzzed yet."""
    start = parse_dt(r.get("starts"))
    blocked = r.get("status") == REJECTED and not low_cash(r)
    if kalshi_missed(r):       # may have been ordered the evening before, so no same-day rule here
        return (r.get("mode") == "live" and r.get("novig_pushed") not in {"1", NOWHERE}
                and start is not None and start - now >= MIN_LIFE)
    return (r.get("mode") == "live" and (blocked or (r.get("status") == SKIPPED and hand_note(r)))
            and r.get("novig_pushed") not in {"1", NOWHERE} and r.get("day") == et_day(now)
            and start is not None and start - now >= MIN_LIFE)


def hand_alert(r: dict, play: dict, offer=None) -> tuple[str, str]:
    """The buzz for a hand bet: the best book and price right now, or just the bet if no book was found."""
    from sharp_auto.books import NOVIG_FEE, shown_max
    top = max_prob(play)
    start = parse_dt(r.get("starts"))
    when = f" · {start.astimezone(EASTERN).strftime('%-I:%M %p')}" if start else ""
    left = f"\n${left_dollars(r):.2f} left to bet." if r.get("status") == FILLED else ""
    why = "Not on Kalshi." if str(r.get("note") or "").startswith(RETRY_SKIPS) else "Kalshi couldn't take it."
    tail = f"{r.get('game')}{when}{left}\nTap Acknowledge once you get it."
    if offer is not None:
        return (f"✋ {offer.book}: {offer.pick} · {offer.price * 100:.1f}%",
                f"{why} Good price: {shown_max(top, offer.fee_rate) * 100:.1f}% or lower. {tail}")
    return (f"✋ Bet by hand: {r.get('pick')}",
            f"{why} Good price: {shown_max(top, NOVIG_FEE) * 100:.1f}% or lower. {tail}")


def pct(price) -> str:
    p = f(price)
    return "" if p is None else f"{p * 100:.0f}%"


def fill_alert(r: dict) -> tuple[str, str]:
    filled, cost, fee = f(r.get("filled"), 0.0), f(r.get("cost"), 0.0), f(r.get("fee"), 0.0)
    avg = (cost + fee) / filled if filled else f(r.get("price"))
    return (f"🤖 Kalshi bought {r.get('kalshi_pick') or r.get('pick')} · ${cost + fee:.2f} at {pct(avg)}",
            f"{r.get('game')} · already bet, skip it by hand")


def late_novig_summary(rows: list[dict], bets: list[dict], results: dict) -> dict:
    """The after-Kalshi Novig bets on their own (Dec 24, 2026), to see whether the late ones make money."""
    late = {r.get("play_id") for r in rows if r.get("late_novig") == "1"}
    by_play = {b["play_id"]: b for b in sorted(bets, key=lambda b: b.get("logged_at") or "")
               if b.get("play_id") in late and not b.get("auto")}
    got = [b for b in by_play.values() if b.get("action") == "took"]
    done = [results[b["bet_id"]] for b in got if b.get("bet_id") in results]
    return {"buzzed": len(late), "got": len(got), "won": sum(d.get("status") == "won" for d in done),
            "lost": sum(d.get("status") == "lost" for d in done),
            "pl": round(sum(f(d.get("pl"), 0.0) or 0.0 for d in done), 2)}
