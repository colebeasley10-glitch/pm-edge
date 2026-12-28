"""One-off, read-only look at the public price feeds (no keys, nothing bet)."""
import json, requests
H = {"User-Agent": "sharpiq-research", "Accept": "application/json"}
def get(u, **p):
    try:
        r = requests.get(u, params=p, headers=H, timeout=25)
        print("GET", r.url[:200], r.status_code, len(r.text))
        try: return r.json()
        except Exception: print(r.text[:300]); return None
    except Exception as e:
        print("ERR", u, type(e).__name__, str(e)[:150]); return None
def shape(x, d=0, name=""):
    pad = "  " * d
    if isinstance(x, dict):
        print(f"{pad}{name}{{}}")
        for k, v in x.items(): shape(v, d + 1, k + ": ")
    elif isinstance(x, list):
        print(f"{pad}{name}[{len(x)}]")
        if x and d < 6: shape(x[0], d + 1, "0: ")
    else: print(f"{pad}{name}{str(x)[:110]!r}")
G = "https://gateway.polymarket.us"
s = get(G + "/v1/sports"); print(json.dumps(s)[:2500])
for lg in ("nba", "cbb", "ncaab", "nhl"):
    for v in ("v2", "v1"):
        d = get(f"{G}/{v}/leagues/{lg}/events" if v == "v2" else f"{G}/v1/sports/leagues/{lg}/events", limit=40)
        ev = (d or {}).get("events") if isinstance(d, dict) else None
        if ev:
            print(lg, v, "events", len(ev), [e.get("title") for e in ev][:12])
            if lg == "nba": shape({k: w for k, w in ev[0].items() if k != "markets"})
            seen = set()
            for e in ev:
                for m in e.get("markets") or []:
                    t = m.get("sportsMarketTypeV2") or m.get("sportsMarketType")
                    if t not in seen and len(seen) < 6:
                        seen.add(t); print("--- type", t, m.get("sportsMarketType"))
                        if lg == "nba": shape(m)
            print("types", seen)
for h in ("https://api.novig.com",):
    for p in ("/v3/time", "/v3/public/types/leagues", "/v3/public/types/markets/live", "/v3/catalog/events"):
        d = get(h + p); print(json.dumps(d)[:900])
