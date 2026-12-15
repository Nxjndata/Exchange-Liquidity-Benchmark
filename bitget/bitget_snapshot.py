#!/usr/bin/env python3
"""Bitget vs Binance liquidity snapshot (public order books only, no keys).

Picks N USDT markets listed on both Bitget and Binance, below the top `--skip` by Bitget volume,
spread evenly through the rest, samples both books `--rounds` times and writes medians.
Also samples the top `--skip` as a baseline.

Usage:
  python3 bitget_snapshot.py --market futures   # USDT-M perpetuals
  python3 bitget_snapshot.py --market spot
Options: --pairs 20 --rounds 10 --interval 30 --skip 10
Outputs in ./out/: bitget_<market>_raw.csv, bitget_<market>_summary.csv, bitget_<market>_majors.csv
Standard library only.
"""
import argparse, csv, json, os, ssl, statistics, sys, time, urllib.request
from datetime import datetime, timezone

BG = "https://api.bitget.com"
BN_SPOT = "https://data-api.binance.vision"
BN_FUT = "https://fapi.binance.com"
UA = {"User-Agent": "liquidity-snapshot/1.0"}
STABLES = {"USDC", "FDUSD", "TUSD", "DAI", "USDE", "USD1", "PYUSD", "EUR", "USDP", "BUSD"}

def ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()
CTX = ctx()

def get(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=15, context=CTX) as r:
                return json.loads(r.read())
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1 + i)

def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0

def bitget_tickers(market):
    if market == "futures":
        d = get(BG + "/api/v2/mix/market/tickers?productType=USDT-FUTURES")["data"]
    else:
        d = get(BG + "/api/v2/spot/market/tickers")["data"]
    out = {}
    for t in d:
        s = t.get("symbol", "")
        if not s.endswith("USDT"):
            continue
        base = s[:-4]
        if base in STABLES or base.endswith(("3L", "3S", "5L", "5S")):
            continue
        vol = fnum(t.get("usdtVolume")) or fnum(t.get("quoteVolume"))
        out[s] = vol
    return out

def binance_tickers(market):
    url = BN_FUT + "/fapi/v1/ticker/24hr" if market == "futures" else BN_SPOT + "/api/v3/ticker/24hr"
    return {t["symbol"]: fnum(t["quoteVolume"]) for t in get(url)}

def pick(market, n, skip, min_vol):
    bg, bn = bitget_tickers(market), binance_tickers(market)
    rows = [(s, v, bn[s]) for s, v in bg.items() if s in bn and bn[s] > 0 and v >= min_vol]
    rows.sort(key=lambda r: -r[1])
    majors, tail = rows[:skip], rows[skip:]
    if len(tail) > n:
        step = len(tail) / n
        tail = [tail[int(i * step)] for i in range(n)]
    return majors, tail, len(rows)

def bitget_book(market, sym):
    if market == "futures":
        try:
            d = get(f"{BG}/api/v2/mix/market/merge-depth?symbol={sym}&productType=USDT-FUTURES&limit=max")["data"]
        except Exception:
            d = get(f"{BG}/api/v2/mix/market/orderbook?symbol={sym}&productType=USDT-FUTURES&limit=100")["data"]
    else:
        d = get(f"{BG}/api/v2/spot/market/orderbook?symbol={sym}&type=step0&limit=100")["data"]
    return d["bids"], d["asks"]

def binance_book(market, sym):
    url = (f"{BN_FUT}/fapi/v1/depth?symbol={sym}&limit=100" if market == "futures"
           else f"{BN_SPOT}/api/v3/depth?symbol={sym}&limit=100")
    d = get(url)
    return d["bids"], d["asks"]

def stats(bids, asks):
    bids = [(float(b[0]), float(b[1])) for b in bids]
    asks = [(float(a[0]), float(a[1])) for a in asks]
    if not bids or not asks:
        return None
    bb, ba = max(p for p, _ in bids), min(p for p, _ in asks)
    mid = (bb + ba) / 2
    out = {"mid": mid, "spread_bps": (ba - bb) / mid * 1e4}
    for w in (10, 50):
        lo, hi = mid * (1 - w / 1e4), mid * (1 + w / 1e4)
        out[f"depth{w}_usd"] = sum(p * q for p, q in bids if p >= lo) + sum(p * q for p, q in asks if p <= hi)
    return out

def sample(market, pairs, rounds, interval, tag):
    raw = []
    for r in range(rounds):
        t0 = time.time()
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for sym, gv, bv in pairs:
            try:
                g = stats(*bitget_book(market, sym))
                b = stats(*binance_book(market, sym))
            except Exception as e:
                print(f"  skip {sym}: {e}", flush=True)
                continue
            if not g or not b:
                continue
            raw.append({"ts_utc": ts, "pair": sym, "bg_vol24h_usd": gv, "bn_vol24h_usd": bv,
                        **{"bg_" + k: v for k, v in g.items()}, **{"bn_" + k: v for k, v in b.items()},
                        "mid_gap_bps": (g["mid"] - b["mid"]) / b["mid"] * 1e4})
            time.sleep(0.15)
        print(f"[{tag}] round {r + 1}/{rounds} done", flush=True)
        if r < rounds - 1:
            time.sleep(max(0, interval - (time.time() - t0)))
    return raw

def summarise(raw, pairs):
    out = []
    for sym, *_ in pairs:
        rs = [x for x in raw if x["pair"] == sym]
        if not rs:
            continue
        med = lambda k: statistics.median(x[k] for x in rs)
        out.append({"pair": sym, "samples": len(rs),
                    "bg_vol24h_usd": round(rs[0]["bg_vol24h_usd"]), "bn_vol24h_usd": round(rs[0]["bn_vol24h_usd"]),
                    "bg_spread_bps": round(med("bg_spread_bps"), 2), "bn_spread_bps": round(med("bn_spread_bps"), 2),
                    "bg_depth10_usd": round(med("bg_depth10_usd")), "bn_depth10_usd": round(med("bn_depth10_usd")),
                    "bg_depth50_usd": round(med("bg_depth50_usd")), "bn_depth50_usd": round(med("bn_depth50_usd")),
                    "mid_gap_bps": round(med("mid_gap_bps"), 2)})
    return out

def write(path, rows):
    if not rows:
        return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["spot", "futures"], default="futures")
    ap.add_argument("--pairs", type=int, default=20)
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--interval", type=float, default=30)
    ap.add_argument("--skip", type=int, default=10)
    ap.add_argument("--min-vol", type=float, default=500_000)
    a = ap.parse_args()
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out"); os.makedirs(out, exist_ok=True)
    majors, tail, total = pick(a.market, a.pairs, a.skip, a.min_vol)
    print(f"{a.market}: {total} USDT markets on both venues (>= ${a.min_vol:,.0f} Bitget 24h volume)")
    print("Baseline (top by Bitget volume):", ", ".join(p[0] for p in majors))
    print("Long tail sample:", ", ".join(p[0] for p in tail), flush=True)
    start = datetime.now(timezone.utc)
    raw = sample(a.market, tail, a.rounds, a.interval, "tail")
    rawm = sample(a.market, majors, max(3, a.rounds // 3), a.interval, "baseline")
    end = datetime.now(timezone.utc)
    if not raw:
        sys.exit("No data collected.")
    write(os.path.join(out, f"bitget_{a.market}_raw.csv"), raw + rawm)
    s, m = summarise(raw, tail), summarise(rawm, majors)
    write(os.path.join(out, f"bitget_{a.market}_summary.csv"), s)
    write(os.path.join(out, f"bitget_{a.market}_majors.csv"), m)
    wider = sum(1 for x in s if x["bg_spread_bps"] > x["bn_spread_bps"] * 1.1)
    tighter = sum(1 for x in s if x["bg_spread_bps"] < x["bn_spread_bps"] / 1.1)
    deeper = sum(1 for x in s if x["bg_depth50_usd"] > x["bn_depth50_usd"])
    ratio = statistics.median(x["bg_depth50_usd"] / x["bn_depth50_usd"] for x in s if x["bn_depth50_usd"] > 0)
    print(f"\nWindow {start:%Y-%m-%d %H:%M}-{end:%H:%M} UTC, {len(s)} {a.market} markets")
    print(f"Bitget wider on {wider}, tighter on {tighter}, about equal on {len(s) - wider - tighter}")
    print(f"Median spread Bitget {statistics.median(x['bg_spread_bps'] for x in s):.1f} bps vs Binance {statistics.median(x['bn_spread_bps'] for x in s):.1f} bps")
    print(f"Bitget deeper within 0.5% on {deeper}/{len(s)}; median depth ratio Bitget/Binance {ratio:.0%}")
    print("\npair | Bitget vol | Binance vol | BG spread | BN spread | BG depth 0.5% | BN depth 0.5% | mid gap")
    for x in sorted(s, key=lambda r: -r["bg_spread_bps"]):
        print(f"{x['pair']} | {x['bg_vol24h_usd']:,} | {x['bn_vol24h_usd']:,} | {x['bg_spread_bps']} | {x['bn_spread_bps']} | {x['bg_depth50_usd']:,} | {x['bn_depth50_usd']:,} | {x['mid_gap_bps']}")
    print("\nBaseline:")
    for x in m:
        print(f"{x['pair']} | BG {x['bg_spread_bps']} / BN {x['bn_spread_bps']} bps | depth BG {x['bg_depth50_usd']:,} / BN {x['bn_depth50_usd']:,}")
    print(f"\nFiles in {out}")

if __name__ == "__main__":
    main()
