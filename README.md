# Exchange Liquidity Benchmark

Python scripts that measure **where an exchange's order books trail Binance**: bid-ask spread and depth, market by market, for spot pairs and USDT perpetual futures. The output is a target list for market makers and quant firms, and a weekly scorecard once they quote.

Public market data only. No API keys, no accounts, no trading. Standard library only (`certifi` optional).

## What it measures

For each market listed on both venues, sampled several times and reduced to medians:

- **Spread** in basis points: (best ask − best bid) / mid.
- **Depth** in USD within 0.1% and 0.5% of the mid price, both sides.
- **Mid-price gap** between the two venues, in basis points.

Markets are picked mechanically: USDT markets on both venues above a minimum 24-hour volume, the top 10 by volume set aside as a baseline (majors), and N markets spread evenly through the rest.

## Scripts

| Script | Venue vs Binance | Markets |
|---|---|---|
| `bitget/bitget_snapshot.py --market futures` | Bitget | USDT-M perpetuals |
| `bitget/bitget_snapshot.py --market spot` | Bitget | Spot |
| `kucoin/kucoin_futures_snapshot.py` | KuCoin | USDT-M perpetuals |
| `kucoin/kucoin_snapshot.py` | KuCoin | Spot |

```bash
python3 bitget/bitget_snapshot.py --market futures --pairs 20 --rounds 10 --interval 30
```

Each run takes about 5 to 8 minutes and writes raw samples and per-market medians as CSV to `out/` next to the script, then prints a summary.

## Results, 14 December 2026 (evening, India time)

**Bitget** (20 perpetuals, 18 spot pairs): majors and equity perpetuals at parity with Binance. Mid-cap crypto perpetuals are the gap: wider on 10 of 11, median spread 7.0 vs 4.2 bps, about 68% of Binance's depth within 0.5% (as low as 25% on ZETA). Spot: wider on 9 of 18, median 7.9 vs 4.8 bps.

**KuCoin** (20 perpetuals, 20 spot pairs): perpetuals wider on 20 of 20, median 16.7 vs 3.4 bps, depth about 11% of Binance; spot wider on 13 of 20, median 11.8 vs 7.2 bps, depth about 16%.

Summaries and charts are in `results/`.

![Bitget perpetuals](results/bitget_2026-12-14/chart_futures.png)

## Limits

- One short window is a snapshot, not a trend. A real baseline needs several days and times of day.
- REST books are capped at 100 levels, so depth on BTC and ETH is a floor.
- "About equal" means within 10%.
