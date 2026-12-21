"""Cole's REAL Sharp Plays bets (Dec 10, 2026).

Every Sharp Plays alert now buzzes his phone. From the Sharp Plays page he confirms each one:
  * "Got it"   -- book, stake, the odds he actually got, and the line if it differs from the alert
  * "Missed"   -- couldn't get the price (tracks how many alerts he can actually fill)

  SHARP_PLAYS/my_bets.csv      written ONLY by the app (one row per confirmation; never edited here)
  SHARP_PLAYS/my_results.json  written ONLY by the settle jobs (bet_id -> status, pl, settled_at)

A bet at the alert's line takes the play's result; a bet at a different line is regraded from
ESPN's final at the line he took. P/L uses his real stake and odds.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from research_lab import config
from research_lab.ledger import _atomic_write_text, iso
from research_lab.odds_fam import american, american_to_decimal

DIR = "SHARP_PLAYS"
BET_FIELDS = ["bet_id", "logged_at", "play_id", "action", "pick", "game", "league", "book", "stake", "odds",
              "decimal", "line_taken", "target_odds", "fair_prob", "note"]


def _dir(base: Path | None) -> Path:
    return Path(base or config.DATA_DIR) / DIR


def parse_bets(text: str) -> list[dict]:
    return [dict(r) for r in csv.DictReader(io.StringIO(text))] if text.strip() else []


def render_bets(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=BET_FIELDS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in BET_FIELDS})
    return buf.getvalue()


def load_bets(base: Path | None = None) -> list[dict]:
    p = _dir(base) / "my_bets.csv"
    return parse_bets(p.read_text()) if p.exists() else []


def load_results(base: Path | None = None) -> dict:
    p = _dir(base) / "my_results.json"
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return {}


def latest(bets: list[dict]) -> dict[str, dict]:
    """play_id -> his latest confirmation (a later entry replaces an earlier one).
    Kalshi auto-bets (Dec 21, 2026) sit beside a hand bet on the same play: key play_id + '#auto'."""
    out: dict[str, dict] = {}
    for b in sorted(bets, key=lambda b: b.get("logged_at") or ""):
        if b.get("play_id"):
            out[b["play_id"] + ("#auto" if b.get("auto") else "")] = b
    return out


AUTO_LEDGER = Path(__file__).resolve().parent.parent / "sharp_auto" / "data" / "orders.csv"


def auto_bets(path: Path | None = None) -> tuple[list[dict], dict]:
    """(bet rows, results) for Kalshi auto-bets that filled (sharp_auto/), shaped like his hand bets."""
    p = path or AUTO_LEDGER
    if not p.exists():
        return [], {}
    with p.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    bets, results = [], {}
    for r in rows:
        try:
            filled, cost, fee = float(r.get("filled") or 0), float(r.get("cost") or 0), float(r.get("fee") or 0)
        except ValueError:
            continue
        if r.get("mode") != "live" or filled <= 0 or cost + fee <= 0:
            continue
        dec = filled / (cost + fee)
        bid = "auto-" + r["client_order_id"]
        bets.append({"bet_id": bid, "logged_at": r.get("placed_at", ""), "play_id": r.get("play_id", ""),
                     "action": "took", "pick": r.get("kalshi_pick") or r.get("pick", ""), "game": r.get("game", ""),
                     "league": r.get("league", ""), "book": "Kalshi (auto)", "stake": round(cost + fee, 2),
                     "odds": pct(dec), "decimal": round(dec, 4), "line_taken": r.get("line_taken", ""),
                     "target_odds": "", "fair_prob": "", "note": "auto-bet", "auto": True})
        if r.get("status") in {"won", "lost", "void"}:
            results[bid] = {"status": r["status"], "pl": float(r.get("pl") or 0), "settled_at": r.get("settled_at", "")}
    return bets, results


def pct(dec) -> str:
    """Decimal odds -> price as a percent (48% = 48 cents to win $1 = about +108)."""
    try:
        x = 100.0 / float(dec)
    except (TypeError, ValueError, ZeroDivisionError):
        return ""
    return f"{x:.1f}".rstrip("0").rstrip(".") + "%"


def parse_price(text) -> float | None:
    """Decimal odds from '48%', '48', '0.48', '48c' or American odds ('+108', '-110')."""
    t = str(text or "").strip().lower().replace("¢", "").replace("c", "")
    is_pct = t.endswith("%")
    t = t.rstrip("%").strip()
    try:
        x = float(t)
    except ValueError:
        return None
    if 0 < x < 1 and not is_pct:
        return 1 / x
    if is_pct or 1 <= x < 100:
        return 100 / x if 0 < x < 100 else None
    return american_to_decimal(t)


def make_bet(play: dict, *, action: str, book: str = "", stake=None, odds: str = "", line_taken: str = "",
             note: str = "") -> dict:
    """One confirmation row. action: 'took' or 'missed'. Raises ValueError on bad input."""
    if action not in {"took", "missed"}:
        raise ValueError("action must be took or missed")
    row = {"play_id": play["play_id"], "action": action, "pick": play["pick"], "game": play["game"],
           "league": play["league"], "target_odds": play.get("target_odds", ""),
           "fair_prob": play.get("fair_prob", ""), "note": note}
    if action == "took":
        dec = parse_price(odds)
        if dec is None or dec <= 1:
            raise ValueError("Price must be a percent like 48% (or odds like +108)")
        stake = float(stake or 0)
        if stake <= 0:
            raise ValueError("Stake must be more than $0")
        if line_taken not in ("", None):
            float(line_taken)
        row.update(book=book, stake=round(stake, 2), odds=pct(dec), decimal=round(dec, 4),
                   line_taken="" if line_taken in ("", None) else f"{float(line_taken):g}")
    row["bet_id"] = uuid.uuid4().hex[:12]
    row["logged_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return row


def pick_line(play: dict) -> float | None:
    """The number on his ticket for this play (totals: the total; spreads: his side's spread)."""
    if play.get("market") == "total":
        return float(play["line"])
    if play.get("market") == "spread":
        line = float(play["line"])          # stored as the home team's spread
        return line if play.get("side") == "home" else -line
    return None


def _regrade(play: dict, taken: float, scores) -> str | None:
    from research_lab import sharp_plays
    if scores is None or play.get("market") not in {"total", "spread"}:
        return None
    home_line = taken if play["market"] == "total" or play.get("side") == "home" else -taken
    return scores(sharp_plays.espn_row({**play, "line": home_line}))


def settle(plays: list[dict], now: datetime, base: Path | None = None, scores=None) -> int:
    """Grade his 'took' bets whose play is final. Writes my_results.json only when something settled."""
    results = load_results(base)
    by_id = {p["play_id"]: p for p in plays}
    n = 0
    for b in latest(load_bets(base)).values():
        bid = b.get("bet_id")
        if b.get("action") != "took" or not bid or bid in results:
            continue
        play = by_id.get(b["play_id"])
        if not play or play["status"] not in {"won", "lost", "void"}:
            continue
        res = play["status"]
        own = pick_line(play)
        if b.get("line_taken") not in ("", None) and own is not None and float(b["line_taken"]) != own:
            res = _regrade(play, float(b["line_taken"]), scores)
            if res not in {"won", "lost", "void"}:
                continue
        stake, dec = float(b["stake"]), float(b["decimal"])
        pl = round(stake * (dec - 1), 2) if res == "won" else (-stake if res == "lost" else 0.0)
        results[bid] = {"status": res, "pl": pl, "settled_at": iso(now)}
        n += 1
    if n:
        _atomic_write_text(_dir(base) / "my_results.json", json.dumps(results, indent=1, sort_keys=True))
    return n


def summary(plays: list[dict], bets: list[dict], results: dict) -> dict:
    """His real record, plus how often he fills an alert and how his price compares to the target."""
    conf = latest(bets)
    took = [b for b in conf.values() if b.get("action") == "took"]
    missed = [b for b in conf.values() if b.get("action") == "missed"]
    done = [(b, results[b["bet_id"]]) for b in took if b.get("bet_id") in results]
    won = sum(r["status"] == "won" for _, r in done)
    lost = sum(r["status"] == "lost" for _, r in done)
    risk = sum(float(b["stake"]) for b, r in done if r["status"] != "void")
    pl = round(sum(r["pl"] for _, r in done), 2)
    staked = round(sum(float(b["stake"]) for b in took), 2)
    beat = [b for b in took if b.get("target_odds") and american_to_decimal(b["target_odds"])]
    ev = [float(b["fair_prob"]) * float(b["decimal"]) - 1 for b in took if b.get("fair_prob")]
    # Dec 21, 2026: paper result (units) of the plays he took vs the settled plays he skipped since his
    # first bet -- tells whether a gap to paper comes from which plays he takes or from his price
    took_ids = {b.get("play_id") for b in took}
    first = min((b.get("logged_at") or "" for b in took), default="")

    def _u(p):
        try:
            return float(p.get("pl") or 0) / 10.0
        except ValueError:
            return 0.0
    since = [p for p in plays if first and (p.get("alert_time") or "") >= first[:10]
             and p.get("status") in ("won", "lost", "push")]
    tk = [p for p in since if p["play_id"] in took_ids]
    sk = [p for p in since if p["play_id"] not in took_ids]
    return {"took_paper_n": len(tk), "took_paper_pl": round(sum(map(_u, tk)), 2),
            "skipped_n": len(sk), "skipped_paper_pl": round(sum(map(_u, sk)), 2),"took": len(took), "missed": len(missed), "open": len(took) - len(done),
            "fill_rate": len(took) / (len(took) + len(missed)) if took or missed else None,
            "won": won, "lost": lost, "pl": pl, "staked": staked, "roi": pl / risk if risk else None,
            "at_or_better": (sum(float(b["decimal"]) >= american_to_decimal(b["target_odds"]) - 1e-9 for b in beat)
                             / len(beat)) if beat else None,
            "avg_ev": sum(ev) / len(ev) if ev else None,
            "unconfirmed": [p for p in plays if p["play_id"] not in {b.get("play_id") for b in conf.values()}]}


# ------------------------------------------------------------------ app writes (GitHub contents API)
def _api() -> str:
    import bet_log
    return f"https://api.github.com/repos/{bet_log.REPO}/contents/research_lab/data/{DIR}/my_bets.csv"


def read_remote(session=None) -> tuple[list[dict], str | None]:
    import requests
    import bet_log
    s = session or requests
    r = s.get(_api(), headers=bet_log._headers(), params={"ref": "main"}, timeout=15)
    if r.status_code == 404:
        return [], None
    if r.status_code != 200:
        raise bet_log.BetLogError(f"GitHub read failed (HTTP {r.status_code})")
    data = r.json()
    return parse_bets(base64.b64decode(data.get("content") or "").decode("utf-8")), data.get("sha")


def append_remote(bet: dict, session=None) -> dict:
    import requests
    import bet_log
    if not bet_log.token():
        raise bet_log.BetLogError("GITHUB_TOKEN is not set in the app's secrets")
    s = session or requests
    for _ in range(3):
        rows, sha = read_remote(s)
        body = {"message": f"Sharp Plays bet: {bet.get('pick', '')} [skip ci]", "branch": "main",
                "content": base64.b64encode(render_bets(rows + [bet]).encode("utf-8")).decode("ascii")}
        if sha:
            body["sha"] = sha
        r = s.put(_api(), headers=bet_log._headers(), json=body, timeout=20)
        if r.status_code in (200, 201):
            return bet
        if r.status_code not in (409, 422):
            raise bet_log.BetLogError(f"GitHub write failed (HTTP {r.status_code})")
    raise bet_log.BetLogError("GitHub write kept conflicting; try again")
