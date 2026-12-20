# Delta Exchange India: maker health check

A one-file, read-only check that a market maker can run on their own server
before the first order on Delta Exchange India. It tests the things that cost
me the most time when I connected my own market-making bot, and prints
**PASS / WARN / FAIL with the fix** for each one.

It never places, edits or cancels an order. Standard library only (Python 3.8+),
so there is nothing to install.

## Run it

```bash
# Public checks only (no key needed)
python3 delta_maker_healthcheck.py

# Add the key checks (a read-only key is enough)
export DELTA_KEY=your_key
export DELTA_SECRET=your_secret
python3 delta_maker_healthcheck.py

# Testnet, a different market, watch the book for longer
python3 delta_maker_healthcheck.py --testnet --symbol ADAUSD --ws-seconds 20
```

Keys are read from environment variables only. Do not put them in a file you
commit, a chat or a support ticket.

## What it checks

| # | Check | Why it matters |
|---|-------|----------------|
| 1 | Base URL is the India API | Delta India keys fail on the global URL with `invalid_api_key`, which looks like a bad key. |
| 2 | DNS, and whether traffic can leave over IPv6 | If your server prefers IPv6, Delta sees a different address from the IPv4 one you whitelisted. |
| 3 | Public REST reachable, and the User-Agent rule | A request with no User-Agent can be blocked before it reaches the API, with no JSON error. |
| 4 | Clock drift against Delta | Signatures expire after 5 seconds. Measured only on replies the CDN did not cache (a cached reply carries an old Date header). |
| 5 | REST round trip | Uncached calls only. Delta sits behind a CDN, so this includes the CDN hop. Makers usually host in Mumbai. |
| 6 | Product details | Tick size, contract value and fees for the market you test, straight from the API. |
| 7 | Public WebSocket and `ob_updates` | Connects, subscribes, rebuilds the book, checks sequence numbers and the CRC32 checksum of the top 10 levels, and resubscribes on a gap or mismatch the way a bot must. (`l2_updates` was retired on 31 October 2026.) |
| 8 | Signed request (`GET /v2/wallet/balances`) | Proves key, IP whitelist and signing together. On failure it maps the error to a fix, and shows the IP Delta saw for `ip_not_whitelisted`. |
| 9 | Private WebSocket key-auth | Needed for order, position and fill updates. |

## Sample output

```
[PASS] Base URL is the India API
[PASS] DNS resolves api.india.delta.exchange
[PASS] Traffic goes over IPv4 only
[PASS] Public REST reachable
[PASS] Clock drift
        Your clock is +0.4 s versus Delta (median of 6 uncached replies).
[PASS] ob_updates snapshot
[PASS] Book checksum (CRC32, top 10)
[FAIL] Signed request (GET /v2/wallet/balances)
        HTTP 401, error ip_not_whitelisted | context {"client_ip": "..."}
        Fix: Add the IP shown above to the API key on Delta ...
```

The last line says what was and was not tested (public checks only, or keys too). The exit code is 0 when nothing failed and 1 otherwise, so it can run in a
deploy script or a cron job.

## Notes

- Delta allows only Indian IP addresses on API keys. Run this from the server
  your bot will use.
- Clock drift is measured from the HTTP Date header, so it is accurate to about
  one second. That is enough for a 5-second signature window.
- Built from what I learned connecting my own market-making engine (Vector) to
  Delta India in December 2026. Not an official Delta tool. Corrections welcome.
