#!/usr/bin/env python3
"""KuCoin long-tail liquidity snapshot vs Binance (spot, public data only, no keys).

Picks ~20 USDT pairs listed on both KuCoin and Binance, below the majors by KuCoin volume,
samples both order books several times, and writes:
  out/kucoin_snapshot_raw.csv   every sample
  out/kucoin_snapshot_summary.csv / .md   medians per pair
Usage: python3 kucoin_snapshot.py [--pairs 20] [--rounds 10] [--interval 30]
Standard library only.
"""
import argparse, csv, json, os, ssl, statistics, sys, time, urllib.request
from datetime import datetime, timezone

KU = "https://api.kucoin.com"
BN = "https://data-api.binance.vision"   # Binance public market-data host
UA = {"User-Agent": "liquidity-snapshot/1.0"}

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
        except Exception as e:
            if i == tries - 1:
                raise
            time.sleep(1 + i)

def pick_pairs(n, skip_majors=10, min_vol=100_000):
    ku = get(KU + "/api/v1/market/allTickers")["data"]["ticker"]
    bn = {t["symbol"]: float(t["quoteVolume"]) for t in get(BN + "/api/v3/ticker/24hr")}
    rows = []
    for t in ku:
        s = t["symbol"]
        if not s.endswith("-USDT"):
            continue
        base = s[:-5]
        if base.endswith(("3L", "3S", "UP", "DOWN")) or base in ("USDC", "FDUSD", "TUSD", "DAI", "USDE"):
            continue
        b = base + "USDT"
        kv = float(t.get("volValue") or 0)
        if b in bn and kv >= min_vol and bn[b] > 0:
            rows.append((s, b, kv, bn[b]))
    rows.sort(key=lambda r: -r[2])
    tail = rows[skip_majors:]
    if len(tail) <= n:
        return tail
    step = len(tail) / n
    return [tail[int(i * step)] for i in range(n)]

def book_stats(bids, asks):
    bids = [(float(p), float(q)) for p, q in bids]
    asks = [(float(p), float(q)) for p, q in asks]
    if not bids or not asks:
        return None
    bb, ba = bids[0][0], asks[0][0]
    mid = (bb + ba) / 2
    out = {"mid": mid, "spread_bps": (ba - bb) / mid * 1e4}
    for w in (10, 50):
        lo, hi = mid * (1 - w / 1e4), mid * (1 + w / 1e4)
        d = sum(p * q for p, q in bids if p >= lo) + sum(p * q for p, q in asks if p <= hi)
        out[f"depth{w}_usd"] = d
    return out

def ku_book(sym):
    d = get(f"{KU}/api/v1/market/orderbook/level2_100?symbol={sym}")["data"]
    return book_stats(d["bids"], d["asks"])

def bn_book(sym):
    d = get(f"{BN}/api/v3/depth?symbol={sym}&limit=100")
    return book_stats(d["bids"], d["asks"])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", type=int, default=20)
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--interval", type=float, default=30)
    a = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    out = os.path.join(here, "out"); os.makedirs(out, exist_ok=True)
    pairs = pick_pairs(a.pairs)
    print(f"Picked {len(pairs)} pairs:", ", ".join(p[0] for p in pairs), flush=True)
    raw = []
    for r in range(a.rounds):
        t0 = time.time()
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for ks, bs, kv, bv in pairs:
            try:
                k, b = ku_book(ks), bn_book(bs)
            except Exception as e:
                print(f"  skip {ks}: {e}", flush=True); continue
            if not k or not b:
                continue
            raw.append({"ts_utc": ts, "pair": ks, "ku_vol24h_usd": kv, "bn_vol24h_usd": bv,
                        **{"ku_" + x: v for x, v in k.items()}, **{"bn_" + x: v for x, v in b.items()},
                        "mid_gap_bps": (k["mid"] - b["mid"]) / b["mid"] * 1e4})
            time.sleep(0.15)
        print(f"Round {r+1}/{a.rounds} done", flush=True)
        if r < a.rounds - 1:
            time.sleep(max(0, a.interval - (time.time() - t0)))
    if not raw:
        sys.exit("No data collected.")
    with open(os.path.join(out, "kucoin_snapshot_raw.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(raw[0].keys())); w.writeheader(); w.writerows(raw)
    when = datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")
    summary = []
    for ks, *_ in pairs:
        rs = [x for x in raw if x["pair"] == ks]
        if not rs: continue
        med = lambda k: statistics.median(x[k] for x in rs)
        summary.append({"pair": ks, "when": when, "samples": len(rs),
            "ku_vol24h_usd": rs[0]["ku_vol24h_usd"], "bn_vol24h_usd": rs[0]["bn_vol24h_usd"],
            "ku_spread_bps": med("ku_spread_bps"), "bn_spread_bps": med("bn_spread_bps"),
            "ku_depth10_usd": med("ku_depth10_usd"), "bn_depth10_usd": med("bn_depth10_usd"),
            "ku_depth50_usd": med("ku_depth50_usd"), "bn_depth50_usd": med("bn_depth50_usd"),
            "mid_gap_bps": med("mid_gap_bps")})
    with open(os.path.join(out, "kucoin_snapshot_summary.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys())); w.writeheader(); w.writerows(summary)
    lines = [f"# KuCoin vs Binance spot liquidity snapshot ({when})", "",
             f"{len(summary)} USDT pairs, {a.rounds} samples each, {a.interval:.0f} s apart. Medians.", "",
             "| Pair | KuCoin 24h vol $ | Binance 24h vol $ | KuCoin spread bps | Binance spread bps | KuCoin depth ±50bps $ | Binance depth ±50bps $ |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for s in sorted(summary, key=lambda r: -r["ku_spread_bps"]):
        lines.append(f"| {s['pair']} | {s['ku_vol24h_usd']:,.0f} | {s['bn_vol24h_usd']:,.0f} | {s['ku_spread_bps']:.1f} | {s['bn_spread_bps']:.1f} | {s['ku_depth50_usd']:,.0f} | {s['bn_depth50_usd']:,.0f} |")
    wider = sum(1 for s in summary if s["ku_spread_bps"] > s["bn_spread_bps"])
    lines += ["", f"KuCoin spread wider than Binance on {wider} of {len(summary)} pairs."]
    open(os.path.join(out, "kucoin_snapshot_summary.md"), "w").write("\n".join(lines))
    print("\n".join(lines)); print(f"\nFiles in {out}")

if __name__ == "__main__":
    main()
