"""One-off, read-only look at the public price feeds (no keys, nothing bet)."""
import json, requests
H = {"User-Agent": "sharpiq-research", "Accept": "application/json"}
G = "https://gateway.polymarket.us"
def get(u, **p):
    r = requests.get(u, params=p, headers=H, timeout=25); print("GET", r.url[:160], r.status_code, len(r.text))
    try: return r.json()
    except Exception: return {}
for lg in ("nba", "cbb", "nhl", "cfb"):
    evs = get(f"{G}/v2/leagues/{lg}/events", limit=60).get("events") or []
    print(lg, len(evs), [(e.get("slug"), e.get("startTime")) for e in evs][:4])
    if not evs: continue
    pick = [e for e in evs if e["slug"] in ("cbb-wfla-tarl-2026-12-28",)] or evs[:1]
    full = get(f"{G}/v1/events/slug/{pick[0]['slug']}")
    e = full.get("event") or full
    ms = e.get("markets") or []
    from collections import Counter
    print(Counter((m.get("sportsMarketType"), m.get("status")) for m in ms).most_common(8))
    print("teams", [(t.get("name"), t.get("alias"), t.get("id"), t.get("ordering")) for t in e.get("teams") or []])
    for kind in ("SPREAD", "TOTAL"):
        rows = [m for m in ms if str(m.get("sportsMarketTypeV2", "")).endswith(kind) and "full_game" in str(m.get("sportsMarketType"))]
        rows.sort(key=lambda m: abs(float((m.get("bestAskQuote") or {}).get("value") or 9) - .5))
        for m in rows[:4]:
            print(json.dumps({k: m.get(k) for k in ("slug", "question", "title", "titleShort", "sportsMarketType", "line", "outcomes", "bestBidQuote", "bestAskQuote", "feeCoefficient", "status", "minimumTradeQty")}))
            print("   sides", [(s.get("description"), s.get("long"), s.get("teamId"), s.get("price"), s.get("quote"), s.get("tradable")) for s in m.get("marketSides") or []])
        if rows:
            print("BOOK", json.dumps(get(f"{G}/v1/markets/{rows[0]['slug']}/book"))[:900])
