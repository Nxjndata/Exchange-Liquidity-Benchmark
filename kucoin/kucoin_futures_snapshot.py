#!/usr/bin/env python3
# KuCoin perpetual futures vs Binance USDT-M perpetuals: long-tail liquidity snapshot. Public data only, no keys.
import argparse, csv, json, os, ssl, statistics, sys, time, urllib.request
from datetime import datetime, timezone

KF = "https://api-futures.kucoin.com"
BF = "https://fapi.binance.com"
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
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1 + i)

def pick_pairs(n, skip_majors=10, min_vol=500_000):
    ks = get(KF + "/api/v1/contracts/active")["data"]
    bn = {t["symbol"]: float(t["quoteVolume"]) for t in get(BF + "/fapi/v1/ticker/24hr")}
    rows = []
    for c in ks:
        sym = c.get("symbol", "")
        if c.get("quoteCurrency") != "USDT" or not sym.endswith("USDTM"):
            continue
        base = c.get("baseCurrency", "")
        base = "BTC" if base == "XBT" else base
        b = base + "USDT"
        kv = float(c.get("turnoverOf24h") or 0)
        mult = float(c.get("multiplier") or 0)
        if b in bn and kv >= min_vol and bn[b] > 0 and mult > 0:
            rows.append((sym, b, kv, bn[b], mult))
    rows.sort(key=lambda r: -r[2])
    tail = rows[skip_majors:]
    if len(tail) <= n:
        return tail
    step = len(tail) / n
    return [tail[int(i * step)] for i in range(n)]

def book_stats(bids, asks, mult=1.0):
    bids = [(float(p), float(q) * mult) for p, q in bids]
    asks = [(float(p), float(q) * mult) for p, q in asks]
    if not bids or not asks:
        return None
    bb, ba = bids[0][0], asks[0][0]
    mid = (bb + ba) / 2
    out = {"mid": mid, "spread_bps": (ba - bb) / mid * 1e4}
    for w in (10, 50):
        lo, hi = mid * (1 - w / 1e4), mid * (1 + w / 1e4)
        out[f"depth{w}_usd"] = sum(p * q for p, q in bids if p >= lo) + sum(p * q for p, q in asks if p <= hi)
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", type=int, default=20)
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--interval", type=float, default=30)
    a = ap.parse_args()
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out"); os.makedirs(out, exist_ok=True)
    pairs = pick_pairs(a.pairs)
    print(f"Picked {len(pairs)} perpetuals:", ", ".join(p[0] for p in pairs), flush=True)
    raw = []
    for r in range(a.rounds):
        t0 = time.time()
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        for ks, bs, kv, bv, mult in pairs:
            try:
                kd = get(f"{KF}/api/v1/level2/depth100?symbol={ks}")["data"]
                k = book_stats(kd["bids"], kd["asks"], mult)
                bd = get(f"{BF}/fapi/v1/depth?symbol={bs}&limit=100")
                b = book_stats(bd["bids"], bd["asks"])
            except Exception as e:
                print(f"  skip {ks}: {e}", flush=True); continue
            if not k or not b:
                continue
            raw.append({"ts_utc": ts, "pair": ks, "ku_vol24h_usd": kv, "bn_vol24h_usd": bv,
                        **{"ku_" + x: v for x, v in k.items()}, **{"bn_" + x: v for x, v in b.items()},
                        "mid_gap_bps": (k["mid"] - b["mid"]) / b["mid"] * 1e4})
            time.sleep(0.2)
        print(f"Round {r+1}/{a.rounds} done", flush=True)
        if r < a.rounds - 1:
            time.sleep(max(0, a.interval - (time.time() - t0)))
    if not raw:
        sys.exit("No data collected.")
    with open(os.path.join(out, "kucoin_futures_raw.csv"), "w", newline="") as f:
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
    with open(os.path.join(out, "kucoin_futures_summary.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys())); w.writeheader(); w.writerows(summary)
    lines = [f"KuCoin vs Binance perpetual futures snapshot ({when}), {len(summary)} perps, {a.rounds} samples, medians", "",
             "pair | KuCoin 24h vol $ | Binance 24h vol $ | KuCoin spread bps | Binance spread bps | KuCoin depth 50bps $ | Binance depth 50bps $"]
    for s in sorted(summary, key=lambda r: -r["ku_spread_bps"]):
        lines.append(f"{s['pair']} | {s['ku_vol24h_usd']:,.0f} | {s['bn_vol24h_usd']:,.0f} | {s['ku_spread_bps']:.1f} | {s['bn_spread_bps']:.1f} | {s['ku_depth50_usd']:,.0f} | {s['bn_depth50_usd']:,.0f}")
    print("\n".join(lines)); print(f"\nFiles in {out}")

if __name__ == "__main__":
    main()
