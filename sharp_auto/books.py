"""Where can this Sharp Play be bought right now, after fees? (Dec 28, 2026). READ-ONLY.

When Kalshi can't take a play at the max price, this looks the same bet up on Cole's other exchanges:
  * Polymarket (the U.S. app, gateway.polymarket.us): public, no key.
  * Novig (api.novig.com): needs NOVIG_KEY_ID and NOVIG_PRIVATE_KEY (GitHub secrets). Only GET requests
    are ever made: nothing here can place an order or move money.
Rebet has no public feed, so it isn't here.

Every price is compared AFTER the taker fee, at the alert's line or up to MAX_LINE_GAP points better.
Novig's terms bar republishing its prices and this repo is public, so its prices only ever go into
the phone alert: never into a file, the status or the log.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode

import requests

from sharp_auto import core

POLY = "https://gateway.polymarket.us"
NOVIG = "https://api.novig.com"
POLY_LEAGUE = {"NBA": "nba", "NCAAB": "cbb", "NHL": "nhl", "NCAA": "cfb"}
NOVIG_LEAGUE = {"NBA": "NBA", "NCAAB": "NCAAB", "NHL": "NHL", "NCAA": "NCAAF"}
FULL_GAME = {"spread": "_team_full_game_spread", "total": "_team_full_game_total"}
START_WINDOW = timedelta(hours=3)
POLY_FEE, NOVIG_FEE = 0.11, 0.03      # fallbacks; the live market's own rate is used when given


class BookError(Exception):
    """This book couldn't be read (as opposed to: read fine, bet not there)."""


@dataclass
class Offer:
    book: str
    pick: str          # the bet at this book's own line
    price: float       # price shown
    all_in: float      # price + fee per $1 of payout
    fee_rate: float


def all_in(price: float, rate: float) -> float:
    return price + rate * price * (1 - price)


def shown_max(max_prob: float, rate: float) -> float:
    """Highest price on the screen (0.1% steps) that still costs max_prob or less after the fee."""
    p = int(max_prob * 1000 + 1e-9)
    while p > 0 and all_in(p / 1000, rate) > max_prob + 1e-9:
        p -= 1
    return p / 1000


# ---------------------------------------------------------------- the same bet, the same game
def _clean(name: str) -> str:
    s = re.sub(r"^(?:[A-Z]{2,3}) (?=[A-Z0-9])", "", str(name or "").strip()) if re.match(r"^[A-Z]{3} ", str(name or "")) else str(name or "").strip()
    return re.sub(r"\bVa\.\s", "Virginia ", s)


def same_team(name: str, team: str, league: str, aliases: dict) -> bool:
    name = _clean(name)
    if not name:
        return False
    if core._same(name, team, aliases):
        return True
    # pro teams may be listed by nickname only ("Golden Knights"); college nicknames repeat, so never there
    return league in {"NBA", "NHL"} and team.lower().endswith(" " + name.lower())


def sides_of(a: str, b: str, play: dict, aliases: dict) -> dict | None:
    """{"home": a or b, "away": the other} if these are exactly this play's two teams."""
    lg, h, w = play["league"], play["home"], play["away"]
    ah, aw = same_team(a, h, lg, aliases), same_team(a, w, lg, aliases)
    bh, bw = same_team(b, h, lg, aliases), same_team(b, w, lg, aliases)
    if ah and bw and not (aw or bh):
        return {"home": 0, "away": 1}
    if aw and bh and not (ah or bw):
        return {"home": 1, "away": 0}
    return None


def near(start: datetime | None, play: dict) -> bool:
    mine = core.parse_dt(play.get("game_start"))
    return bool(start and mine and abs(start - mine) <= START_WINDOW)


def gap_for(play: dict, line: float) -> float:
    """Points better (+) or worse (-) than the alert's line. `line`: total, or OUR side's handicap."""
    want = core.pick_line(play)
    if play["market"] == "total":
        return want - line if play["side"] == "over" else line - want
    return line - want


def label(play: dict, line: float) -> str:
    if play["market"] == "total":
        return f"{'Over' if play['side'] == 'over' else 'Under'} {line:g}"
    return f"{play['home'] if play['side'] == 'home' else play['away']} {line:+g}"


def _best(offers: list[tuple[float, Offer]]) -> Offer | None:
    ok = [(o.all_in, -g, o) for g, o in offers if -1e-9 <= g <= core.MAX_LINE_GAP + 1e-9 and 0.02 < o.price < 0.98]
    return min(ok, key=lambda x: x[:2])[2] if ok else None


def _json(resp, what: str) -> dict:
    if getattr(resp, "status_code", 500) >= 400:
        try:
            why = str((resp.json() or {}).get("code") or "")
        except Exception:
            why = ""
        raise BookError(f"{what} {resp.status_code} {why}".strip())
    try:
        d = resp.json()
    except Exception as exc:
        raise BookError(f"{what}: not JSON") from exc
    return d if isinstance(d, dict) else {}


# ---------------------------------------------------------------- Polymarket US
class Polymarket:
    name = "Polymarket"

    def __init__(self, get=requests.get):
        self._get_, self._events = get, {}

    def _get(self, path: str, **params) -> dict:
        try:
            r = self._get_(POLY + path, params=params, timeout=25,
                           headers={"User-Agent": "sharpiq-research", "Accept": "application/json"})
        except requests.RequestException as exc:
            raise BookError(f"Polymarket: {type(exc).__name__}") from exc
        return _json(r, "Polymarket")

    def events(self, league: str) -> list[dict]:
        if league not in self._events:
            self._events[league] = self._get(f"/v2/leagues/{POLY_LEAGUE[league]}/events", limit=200).get("events") or []
        return self._events[league]

    def offer(self, play: dict, aliases: dict) -> Offer | None:
        if play.get("league") not in POLY_LEAGUE or play.get("market") not in FULL_GAME:
            return None
        hits = []
        for e in self.events(play["league"]):
            t = [str(x.get("name") or "") for x in e.get("teams") or []]
            if len(t) == 2 and near(core.parse_dt(e.get("startTime")), play) and sides_of(t[0], t[1], play, aliases):
                hits.append((e, t))
        if len(hits) != 1:
            return None
        e, t = hits[0]
        who = sides_of(t[0], t[1], play, aliases)
        ids = [str(x.get("id")) for x in e["teams"]]
        full = self._get(f"/v1/events/slug/{quote(str(e['slug']))}")
        full = full.get("event") or full
        out = []
        for m in full.get("markets") or []:
            if not str(m.get("sportsMarketType") or "").endswith(FULL_GAME[play["market"]]) or \
                    m.get("status") != "MARKET_STATUS_OPEN":
                continue
            rate = core.f(m.get("feeCoefficient"), POLY_FEE)
            for s in m.get("marketSides") or []:
                desc = str(s.get("description") or "")
                price = core.f((s.get("quote") or {}).get("value"))     # what it costs to buy this side
                if price is None or s.get("tradable") is False:
                    continue
                if play["market"] == "total":
                    line = core.f(m.get("line"))
                    if desc.lower() != play["side"] or line is None:
                        continue
                else:
                    line = core.f(desc)                                 # "+4.50": this team's handicap
                    if line is None or str(s.get("teamId")) != ids[who[play["side"]]]:
                        continue
                out.append((gap_for(play, line), Offer(self.name, label(play, line), price, all_in(price, rate), rate)))
        return _best(out)


# ---------------------------------------------------------------- Novig
def novig_configured() -> bool:
    return bool(os.getenv("NOVIG_KEY_ID", "").strip() and os.getenv("NOVIG_PRIVATE_KEY", "").strip())


def canonical(ts: int, method: str, path: str, params: dict) -> tuple[str, str]:
    """(string to sign, query string) for Novig's NOVIG-V3 scheme, body always empty."""
    q = urlencode(sorted((str(k), str(v)) for k, v in params.items()), quote_via=quote, safe="-._~")
    return "\n".join(["NOVIG-V3", str(ts), method, path, q, hashlib.sha256(b"").hexdigest()]), q


class Novig:
    name = "Novig"

    def __init__(self, get=requests.get, key_id: str | None = None, pem: str | None = None):
        from cryptography.hazmat.primitives.serialization import load_pem_private_key
        self._get_, self._cache = get, {}
        self.key_id = (key_id or os.getenv("NOVIG_KEY_ID", "")).strip()
        raw = (pem or os.getenv("NOVIG_PRIVATE_KEY", "")).strip().replace("\\n", "\n")
        try:
            self.key = load_pem_private_key(raw.encode(), None)
        except Exception as exc:
            raise BookError("Novig: the private key couldn't be read") from exc

    def _sign(self, text: str) -> str:
        from cryptography.hazmat.primitives.asymmetric.ec import ECDSA, EllipticCurvePrivateKey
        from cryptography.hazmat.primitives.hashes import SHA256
        raw = self.key.sign(text.encode(), ECDSA(SHA256())) if isinstance(self.key, EllipticCurvePrivateKey) \
            else self.key.sign(text.encode())
        return base64.b64encode(raw).decode()

    def _get(self, path: str, params: dict) -> dict:
        ts = int(time.time() * 1000)
        text, q = canonical(ts, "GET", path, params)
        try:
            r = self._get_(f"{NOVIG}{path}" + (f"?{q}" if q else ""), timeout=25, headers={
                "Novig-Key-Id": self.key_id, "Novig-Timestamp": str(ts), "Novig-Signature": self._sign(text),
                "Accept": "application/json"})
        except requests.RequestException as exc:
            raise BookError(f"Novig: {type(exc).__name__}") from exc
        return _json(r, "Novig")

    def pages(self, path: str, params: dict) -> list[dict]:
        key = (path, tuple(sorted(params.items())))
        if key in self._cache:
            return self._cache[key]
        out, after = [], None
        for _ in range(8):
            d = self._get(path, {**params, **({"after": after} if after else {})})
            out += d.get("items") or []
            after = d.get("next")
            if not after:
                break
        self._cache[key] = out
        return out

    def ping(self) -> None:
        self._get("/v3/catalog/events", {"limit": 1})

    def offer(self, play: dict, aliases: dict) -> Offer | None:
        if play.get("league") not in NOVIG_LEAGUE or play.get("market") not in {"spread", "total"}:
            return None
        start = core.parse_dt(play["game_start"])
        window = {"league": NOVIG_LEAGUE[play["league"]], "limit": 2000,
                  "startsAfter": int((start - START_WINDOW).timestamp() * 1000),
                  "startsBefore": int((start + START_WINDOW).timestamp() * 1000)}
        hits = []
        for e in self.pages("/v3/catalog/events", window):
            t = re.split(r"\s+(?:at|vs\.?|@)\s+", str(e.get("description") or ""), maxsplit=1)
            if len(t) == 2 and e.get("status") == "OPEN_PREGAME" and sides_of(t[0], t[1], play, aliases):
                hits.append(e)
        if len(hits) != 1:
            return None
        want = play["side"].upper()                       # HOME / AWAY / OVER / UNDER
        out = []
        for m in self.pages("/v3/catalog/markets", {"event": hits[0]["eventId"], "marketType": play["market"].upper(),
                                                    "limit": 2000}):
            outs, strike = m.get("outcomes") or [], core.f(m.get("strike"))
            if m.get("status") != "OPEN" or m.get("marketType") != play["market"].upper() or strike is None or len(outs) != 2:
                continue
            other = [o for o in outs if str(o.get("side") or "").upper() != want]
            if len(other) != 1:
                continue
            bid = core.f((other[0].get("bid") or {}).get("price"))   # buying ours = matching a bid on the other side
            if bid is None:
                continue
            fee = m.get("fee") or {}
            pre = fee.get("preGame") if "preGame" in fee else {"coefficient": NOVIG_FEE}
            rate = core.f((pre or {}).get("coefficient"), 0.0)       # null = no fee before the game
            line = strike if play["market"] == "total" or play["side"] == "home" else -strike
            price = round(1 - bid, 4)
            out.append((gap_for(play, line), Offer(self.name, label(play, line), price, all_in(price, rate), rate)))
        return _best(out)


# ---------------------------------------------------------------- all of them
class Shop:
    """One round's price check across his other exchanges."""

    def __init__(self, books: list | None = None):
        self.status: dict[str, str] = {}
        self.books = []
        if books is not None:
            self.books = books
            self.status = {b.name: "ok" for b in books}
            return
        self.books.append(Polymarket())
        self.status["Polymarket"] = "ok"
        if not novig_configured():
            self.status["Novig"] = "no key yet"
        else:
            try:
                n = Novig()
                n.ping()
                self.books.append(n)
                self.status["Novig"] = "ok"
            except BookError as exc:
                self.status["Novig"] = str(exc)[:120]

    def novig_ok(self) -> bool:
        return self.status.get("Novig") == "ok"

    def best(self, play: dict, aliases: dict) -> Offer | None:
        got = []
        for b in self.books:
            try:
                o = b.offer(play, aliases)
            except BookError as exc:
                self.status[b.name] = str(exc)[:120]
                continue
            except Exception as exc:       # a surprise in one book's data must never stop a round
                self.status[b.name] = f"{b.name}: {type(exc).__name__}"
                continue
            if o:
                got.append(o)
        return min(got, key=lambda o: o.all_in) if got else None
