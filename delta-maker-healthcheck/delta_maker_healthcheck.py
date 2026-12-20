#!/usr/bin/env python3
"""
Delta Exchange India - maker connectivity health check.

Runs the checks a market maker needs before the first order, and prints
PASS / WARN / FAIL with the fix for each one. Read-only: it never places,
edits or cancels an order. Standard library only (Python 3.8+).

  python3 delta_maker_healthcheck.py                 # public checks only
  DELTA_KEY=... DELTA_SECRET=... python3 delta_maker_healthcheck.py
  python3 delta_maker_healthcheck.py --testnet --symbol ADAUSD --ws-seconds 20

Keys are read from environment variables only. Never paste them into a file
you commit, a chat or a ticket.
"""
import argparse, base64, hashlib, hmac, json, os, socket, ssl, statistics
import struct, sys, time, zlib
import http.client as httpclient
from email.utils import parsedate_to_datetime
from urllib import request, error
from urllib.parse import urlparse

VERSION = "1.3"
ENV = {
    "prod": {
        "rest": "https://api.india.delta.exchange",
        "ws_public": "wss://public-socket.india.delta.exchange",
        "ws_private": "wss://socket.india.delta.exchange",
    },
    "testnet": {
        "rest": "https://cdn-ind.testnet.deltaex.org",
        "ws_public": "wss://socket-ind-pub.testnet.deltaex.org",
        "ws_private": "wss://socket-ind.testnet.deltaex.org",
    },
}
GLOBAL_HOSTS = ("api.delta.exchange", "socket.delta.exchange",
                "testnet-api.delta.exchange", "cdn.testnet.deltaex.org")
UA = "delta-maker-healthcheck/" + VERSION

RESULTS = []
CHECKS = []          # structured copy of every line, for --json
META = {}
JSON_MODE = False
USE_COLOR = sys.stdout.isatty()


def report(status, name, detail="", fix=""):
    RESULTS.append(status)
    CHECKS.append({"status": status, "name": name, "detail": detail, "fix": fix})
    if JSON_MODE:
        return
    colors = {"PASS": "32", "WARN": "33", "FAIL": "31", "INFO": "36", "SKIP": "90"}
    tag = "[%s]" % status
    if USE_COLOR:
        tag = "\033[%sm%s\033[0m" % (colors.get(status, "0"), tag)
    print("%s %s" % (tag if USE_COLOR else "%-6s" % tag, name))
    if detail:
        print("        " + detail)
    if fix:
        print("        Fix: " + fix)


# ---------------------------------------------------------------- REST helpers
def http(method, url, headers=None, body=None, timeout=15):
    """Returns (status, headers, text, seconds). Never raises on HTTP errors."""
    data = body.encode() if isinstance(body, str) else body
    req = request.Request(url, data=data, method=method, headers=headers or {})
    t0 = time.perf_counter()
    try:
        with request.urlopen(req, timeout=timeout) as r:
            txt = r.read().decode("utf-8", "replace")
            return r.status, dict(r.headers), txt, time.perf_counter() - t0
    except error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")
        return e.code, dict(e.headers or {}), txt, time.perf_counter() - t0
    except (error.URLError, OSError) as e:
        return 0, {}, "network error: %s" % getattr(e, "reason", e), time.perf_counter() - t0


def sign(secret, method, ts, path, query="", body=""):
    msg = method + ts + path + (("?" + query) if query else "") + body
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


def parse_json(txt):
    try:
        return json.loads(txt)
    except Exception:
        return None


# ---------------------------------------------------------------- checks
def check_base_url(base):
    host = urlparse(base).hostname or ""
    if host in GLOBAL_HOSTS or (host.endswith("delta.exchange") and "india" not in host):
        report("FAIL", "Base URL is the India API",
               "You are pointing at %s, which is Delta Global." % host,
               "Delta India keys only work on https://api.india.delta.exchange "
               "(testnet: https://cdn-ind.testnet.deltaex.org). A global URL "
               "returns invalid_api_key even for a correct key.")
        return False
    report("PASS", "Base URL is the India API", base)
    return True


def check_dns_and_ip_family(base):
    host = urlparse(base).hostname
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        report("FAIL", "DNS resolves " + host, str(e),
               "Check the server's DNS resolver and outbound internet access.")
        return False
    v4 = sorted({i[4][0] for i in infos if i[0] == socket.AF_INET})
    v6 = sorted({i[4][0] for i in infos if i[0] == socket.AF_INET6})
    report("PASS", "DNS resolves " + host,
           "IPv4: %s | IPv6: %s" % (", ".join(v4[:3]) or "none", ", ".join(v6[:2]) or "none"))
    if v6:
        try:
            s = socket.create_connection((v6[0], 443), timeout=3)
            s.close()
            report("WARN", "Your server can reach Delta over IPv6",
                   "Requests may leave over IPv6, so Delta can see a different "
                   "address from the IPv4 one you whitelisted.",
                   "Whitelist both your IPv4 and IPv6 addresses on the API key, "
                   "or turn IPv6 off on this machine.")
        except OSError:
            report("PASS", "Traffic goes over IPv4 only",
                   "No IPv6 route, so the IPv4 whitelist is the one that matters.")
    return True


def get_without_user_agent(base, path):
    """http.client sends no User-Agent unless told to (urllib always adds one)."""
    u = urlparse(base)
    try:
        conn = httpclient.HTTPSConnection(u.hostname, u.port or 443, timeout=15,
                                           context=ssl.create_default_context())
        conn.putrequest("GET", path, skip_accept_encoding=True)
        conn.putheader("Accept", "application/json")
        conn.endheaders()
        r = conn.getresponse()
        r.read()
        conn.close()
        return r.status
    except OSError as e:
        return "error (%s)" % e


def check_user_agent(base, symbol):
    url = "%s/v2/tickers/%s" % (base, symbol)
    st_no = get_without_user_agent(base, "/v2/tickers/%s" % symbol)
    st_ua, hdrs, txt_ua, _ = http("GET", url, headers={"User-Agent": UA, "Accept": "application/json"})
    if st_ua != 200:
        report("FAIL", "Public REST reachable", "GET %s -> HTTP %s %s" % (url, st_ua, txt_ua[:160]),
               "Check outbound HTTPS from this server and the symbol name.")
        return None, None
    report("PASS", "Public REST reachable", "GET /v2/tickers/%s -> 200" % symbol)
    if st_no != 200:
        report("INFO", "User-Agent header is required",
               "The same request with no User-Agent got HTTP %s." % st_no,
               "Always send a User-Agent header on every REST call.")
    else:
        report("INFO", "User-Agent header",
               "A request with no User-Agent also got 200 today. Send one anyway.")
    return hdrs, parse_json(txt_ua)


def hget(hdrs, name):
    for k, v in (hdrs or {}).items():
        if k.lower() == name.lower():
            return v
    return None


def is_cached(hdrs):
    """Delta's REST sits behind CloudFront; cached replies carry an old Date."""
    return hget(hdrs, "Age") is not None or "hit" in (hget(hdrs, "X-Cache") or "").lower()


def check_clock_and_latency(base, symbol, n=6):
    """Clock drift and round trip, measured only on replies the CDN did not cache.
    Each request carries a unique query string; an unauthenticated private call
    (which returns 401 and is not cached) is used as a second source."""
    samples, cached = [], 0
    paths = ["/v2/tickers/%s?nocache=%d%04d" % (symbol, time.time_ns(), i) for i in range(n)]
    paths += ["/v2/wallet/balances"] * 2
    for path in paths:
        t_send = time.time()
        st, hdrs, _, sec = http("GET", base + path, headers={"User-Agent": UA})
        if st == 0 or not hget(hdrs, "Date"):
            continue
        if is_cached(hdrs):
            cached += 1
            continue
        server = parsedate_to_datetime(hget(hdrs, "Date")).timestamp() + 0.5  # mid of the 1 s tick
        samples.append((t_send + sec / 2 - server, sec * 1000))
    if not samples:
        report("SKIP", "Clock drift and round trip",
               "Every reply came from the CDN cache (%d), so neither can be measured honestly." % cached)
        return
    drift = statistics.median(d for d, _ in samples)
    detail = ("Your clock is %+.1f s versus Delta (median of %d uncached replies; "
              "the Date header has 1 s resolution, so +/-1 s is noise)." % (drift, len(samples)))
    if abs(drift) >= 4:
        report("FAIL", "Clock drift", detail,
               "Signatures expire after 5 seconds. Turn on NTP "
               "(Linux: timedatectl set-ntp true; macOS: Settings > General > Date & Time).")
    elif abs(drift) >= 2.5:
        report("WARN", "Clock drift", detail, "Check NTP before going live.")
    else:
        report("PASS", "Clock drift", detail)
    rtts = [r for _, r in samples]
    detail = ("median %.0f ms, worst %.0f ms over %d uncached calls, each on a new "
              "HTTPS connection (so it includes connection setup; a bot that keeps its "
              "connection open sees less). Delta's REST API is behind a CDN, so this is not a "
              "pure distance to the matching engine." % (statistics.median(rtts), max(rtts), len(rtts)))
    if statistics.median(rtts) > 300:
        report("WARN", "REST round trip", detail,
               "Far from Delta. Makers usually host in Mumbai (for example AWS ap-south-1).")
    else:
        report("PASS", "REST round trip", detail)


def check_product(base, symbol):
    st, _, txt, _ = http("GET", "%s/v2/products/%s" % (base, symbol), headers={"User-Agent": UA})
    j = parse_json(txt) or {}
    p = j.get("result") or {}
    if st != 200 or not p:
        report("WARN", "Product details", "Could not read /v2/products/%s" % symbol)
        return
    report("INFO", "Product %s" % symbol,
           "tick %s | contract value %s %s | maker fee %s | taker fee %s | state %s" % (
               p.get("tick_size"), p.get("contract_value"),
               (p.get("underlying_asset") or {}).get("symbol", ""),
               p.get("maker_commission_rate"), p.get("taker_commission_rate"),
               p.get("state")))


ERROR_FIXES = {
    "ip_not_whitelisted": "Add the IP shown above to the API key on Delta "
                          "(Account > API keys). Only Indian IPs can be whitelisted. "
                          "Home connections change IP, so a fixed server is safer.",
    "invalid_api_key": "Check the key is a Delta INDIA key for this environment "
                       "(production keys fail on testnet and the reverse), "
                       "and that it has not been deleted.",
    "unauthorizedaction": "The key lacks the permission for this call. Create it with "
                          "Read Data (and Trading, for the bot).",
    "signature": "Sign exactly: method + timestamp + path (with /v2) + ?query + body. "
                 "Timestamp in seconds, hex HMAC-SHA256 with your secret.",
    "expired": "Your clock is off or the request was slow. Turn on NTP.",
}


def check_signed(base, key, secret):
    path = "/v2/wallet/balances"
    ts = str(int(time.time()))
    hdrs = {"api-key": key, "timestamp": ts, "User-Agent": UA,
            "signature": sign(secret, "GET", ts, path), "Accept": "application/json"}
    st, _, txt, _ = http("GET", base + path, headers=hdrs)
    j = parse_json(txt) or {}
    if st == 200 and j.get("success"):
        bal = [b for b in j.get("result", []) if float(b.get("balance") or 0) > 0]
        detail = ", ".join("%s %s" % (b.get("asset_symbol"), b.get("balance")) for b in bal[:5])
        report("PASS", "Signed request (GET /v2/wallet/balances)",
               "Key, IP whitelist and signing all work. " + (detail or "No balances yet."))
        return True
    err = j.get("error") or {}
    code = str(err.get("code") or txt[:120])
    ctx = err.get("context")
    detail = "HTTP %s, error %s%s" % (st, code, (" | context " + json.dumps(ctx)) if ctx else "")
    low = code.lower()
    fix = next((v for k, v in ERROR_FIXES.items() if k in low), "See the error above.")
    report("FAIL", "Signed request (GET /v2/wallet/balances)", detail, fix)
    return False


# ---------------------------------------------------------------- tiny WebSocket client
class WS:
    """Minimal RFC 6455 client: text frames, ping/pong, close. Enough for a check."""

    def __init__(self, url, timeout=10):
        u = urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port or 443), timeout=timeout)
        self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=u.hostname)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nUser-Agent: %s\r\n\r\n"
               % (u.path or "/", u.hostname, key, UA))
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise ConnectionError("closed during handshake")
            head += chunk
        head, self.buf = head.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n")[0].decode()
        if " 101 " not in status + " ":
            raise ConnectionError("handshake failed: " + status)

    def _recv_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("socket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, text, opcode=1):
        payload = text.encode() if isinstance(text, str) else text
        hdr = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            hdr += bytes([0x80 | n])
        elif n < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        self.sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def recv(self):
        """Returns the next text message as str, or None on close."""
        parts = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin, opcode, n = b1 & 0x80, b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if b2 & 0x80 else None
            data = self._recv_exact(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 9:            # ping
                self.send(data, opcode=10)
                continue
            if opcode == 8:            # close
                return None
            if opcode in (0, 1, 2):
                parts.append(data)
                if fin:
                    return b"".join(parts).decode("utf-8", "replace")

    def close(self):
        try:
            self.send(b"", opcode=8)
            self.sock.close()
        except OSError:
            pass


def book_checksum(asks, bids):
    """CRC32 of top-10 asks 'p:s' joined ',' + '|' + top-10 bids, raw strings."""
    a = sorted(asks.items(), key=lambda kv: float(kv[0]))[:10]
    b = sorted(bids.items(), key=lambda kv: -float(kv[0]))[:10]
    s = ",".join("%s:%s" % kv for kv in a) + "|" + ",".join("%s:%s" % kv for kv in b)
    return zlib.crc32(s.encode()) & 0xFFFFFFFF


def apply_levels(side, levels):
    for lvl in levels or []:
        p, s = str(lvl[0]), str(lvl[1])
        if float(s) == 0:
            side.pop(p, None)
        else:
            side[p] = s


def check_public_ws(url, symbol, seconds):
    t0 = time.perf_counter()
    try:
        ws = WS(url)
    except Exception as e:
        report("FAIL", "Public WebSocket connects", "%s: %s" % (url, e),
               "Allow outbound wss:// on port 443. Use the India public socket.")
        return
    report("PASS", "Public WebSocket connects", "%s in %.0f ms" % (url, (time.perf_counter() - t0) * 1000))
    sub = {"channels": [{"name": "ob_updates", "symbols": [symbol]}]}
    ws.send(json.dumps({"type": "enable_heartbeat"}))
    ws.send(json.dumps({"type": "subscribe", "payload": sub}))

    def resync():
        # What a maker's bot must do: drop the book, get a fresh snapshot.
        ws.send(json.dumps({"type": "unsubscribe", "payload": sub}))
        ws.send(json.dumps({"type": "subscribe", "payload": sub}))

    asks, bids = {}, {}
    last_seq, n_upd, gaps, cs_ok, cs_bad, snap, hb, errors = None, 0, 0, 0, 0, False, 0, []
    resyncs, recovered, ever_snap, ok_after_resync, pending = 0, 0, False, 0, False
    first_msg_ms = None
    ws.sock.settimeout(seconds + 5)
    end = time.time() + seconds
    try:
        while time.time() < end:
            raw = ws.recv()
            if raw is None:
                errors.append("server closed the socket")
                break
            m = parse_json(raw) or {}
            typ = m.get("type")
            if typ == "heartbeat":
                hb += 1
                continue
            if typ == "subscriptions":
                rejected = [c for c in (m.get("payload") or {}).get("channels", []) if c.get("error")]
                if rejected:
                    errors.append(json.dumps(rejected)[:200])
                continue
            if typ == "error" or m.get("action") == "error":
                errors.append(raw[:200])
                continue
            if typ != "ob_updates":
                continue
            if first_msg_ms is None:
                first_msg_ms = (time.perf_counter() - t0) * 1000
            seq = m.get("seq") if "seq" in m else m.get("sequence_no")
            if m.get("action") == "snapshot":
                asks, bids, snap, ever_snap = {}, {}, True, True
                if pending:
                    recovered, pending = recovered + 1, False
            elif not snap:
                continue                      # waiting for the fresh snapshot
            elif last_seq is not None and seq is not None and seq != last_seq + 1:
                gaps += 1
                snap, last_seq, pending, ok_after_resync = False, None, True, 0
                resyncs += 1
                resync()
                continue
            last_seq = seq
            apply_levels(asks, m.get("a") or m.get("asks"))
            apply_levels(bids, m.get("b") or m.get("bids"))
            n_upd += 1
            cs = m.get("cs")
            if cs is not None:
                if book_checksum(asks, bids) == int(cs):
                    cs_ok += 1
                    if resyncs and not pending:
                        ok_after_resync += 1
                else:
                    cs_bad += 1
                    snap, last_seq, pending, ok_after_resync = False, None, True, 0
                    resyncs += 1
                    resync()
    except socket.timeout:
        pass
    except Exception as e:
        errors.append(str(e))
    finally:
        ws.close()

    if errors:
        report("FAIL", "ob_updates subscription", "; ".join(errors)[:300],
               "Use channel ob_updates on the public socket (l2_updates was retired "
               "31 Oct 2026). On an error action, resubscribe for a fresh snapshot.")
        return
    if not ever_snap:
        report("FAIL", "ob_updates snapshot", "No snapshot for %s in %d s." % (symbol, seconds),
               "Check the symbol (for example BTCUSD, ADAUSD) and try a longer --ws-seconds.")
        return
    report("PASS", "ob_updates snapshot",
           "%d messages in %d s, first after %.0f ms, %d heartbeats" % (n_upd, seconds, first_msg_ms or 0, hb))
    if resyncs and pending:
        report("WARN", "Book recovery",
               "Resubscribed %d time(s); %d fresh snapshot(s) arrived, the last one did not "
               "arrive before the check ended." % (resyncs, recovered),
               "Run again with a longer --ws-seconds. A bot must not quote until the new snapshot arrives.")
    elif resyncs:
        report("INFO", "Book recovery",
               "Resubscribed %d time(s) and got a fresh snapshot each time." % resyncs,
               "Your bot must do the same: drop the book, resubscribe, wait for the snapshot.")
    if gaps:
        report("INFO", "Sequence numbers", "%d gap(s) in %d s (see Book recovery)." % (gaps, seconds))
    else:
        report("PASS", "Sequence numbers", "No gaps.")
    if cs_bad:
        good = ok_after_resync > 0 and not pending
        report("INFO" if good else "WARN", "Book checksum (CRC32, top 10)",
               "%d match, %d mismatch; %s." % (
                   cs_ok, cs_bad, "matched again after resubscribing" if good else "not confirmed after resubscribing"),
               "Keep prices and sizes as the raw strings Delta sends; resubscribe on mismatch.")
    elif cs_ok and resyncs and pending:
        report("WARN", "Book checksum (CRC32, top 10)",
               "%d matched before the gap; no checksum after it." % cs_ok)
    elif cs_ok:
        report("PASS", "Book checksum (CRC32, top 10)", "%d of %d matched" % (cs_ok, cs_ok))
    else:
        report("SKIP", "Book checksum", "No checksum field received.")
    if bids and asks:
        bb = max(bids, key=float)
        ba = min(asks, key=float)
        mid = (float(bb) + float(ba)) / 2
        report("INFO", "Top of book %s" % symbol,
               "bid %s / ask %s, spread %.1f bps" % (bb, ba, (float(ba) - float(bb)) / mid * 1e4))


def check_private_ws(url, key, secret):
    try:
        ws = WS(url)
    except Exception as e:
        report("FAIL", "Private WebSocket connects", "%s: %s" % (url, e))
        return
    ts = str(int(time.time()))
    ws.send(json.dumps({"type": "key-auth", "payload": {
        "api-key": key, "timestamp": ts, "signature": sign(secret, "GET", ts, "/live")}}))
    ws.sock.settimeout(10)
    verdict = None
    try:
        for _ in range(20):
            raw = ws.recv()
            if raw is None:
                break
            m = parse_json(raw) or {}
            if m.get("type") in ("key-auth", "auth") or "success" in m:
                verdict = m
                break
    except Exception as e:
        verdict = {"error": str(e)}
    finally:
        ws.close()
    if verdict and (verdict.get("success") is True or verdict.get("message") == "Authenticated"):
        report("PASS", "Private WebSocket key-auth", "Authenticated; orders/positions/fills channels available.")
    else:
        report("FAIL", "Private WebSocket key-auth", json.dumps(verdict)[:250] if verdict else "No reply.",
               "Sign 'GET' + timestamp + '/live' with your secret; same key and IP rules as REST.")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Delta Exchange India maker health check (read-only).")
    ap.add_argument("--testnet", action="store_true", help="use the India testnet (demo keys)")
    ap.add_argument("--symbol", default="BTCUSD", help="perp to test the book on (default BTCUSD)")
    ap.add_argument("--ws-seconds", type=int, default=10, help="seconds to watch ob_updates")
    ap.add_argument("--base-url", help="override the REST URL (to test a URL you already use)")
    ap.add_argument("--public-only", action="store_true", help="skip the key checks even if keys are set")
    ap.add_argument("--json", action="store_true", help="print one JSON object instead of text")
    args = ap.parse_args()
    global JSON_MODE
    JSON_MODE = args.json
    META.update({"version": VERSION, "env": "testnet" if args.testnet else "production",
                 "symbol": args.symbol, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")})

    env = ENV["testnet" if args.testnet else "prod"]
    base = (args.base_url or env["rest"]).rstrip("/")
    key, secret = os.environ.get("DELTA_KEY", ""), os.environ.get("DELTA_SECRET", "")

    if not JSON_MODE:
      print("Delta India maker health check v%s | %s | %s | %s" % (
        VERSION, "testnet" if args.testnet else "production", args.symbol,
        time.strftime("%Y-%m-%d %H:%M:%S %Z")))
      print("Read-only: no orders are placed, edited or cancelled.\n")

    if not check_base_url(base):
        return finish()
    if not check_dns_and_ip_family(base):
        return finish()
    hdrs, _ = check_user_agent(base, args.symbol)
    if hdrs is None:
        return finish()
    check_clock_and_latency(base, args.symbol)
    check_product(base, args.symbol)
    check_public_ws(env["ws_public"], args.symbol, args.ws_seconds)

    keys_tested = False
    if args.public_only:
        report("SKIP", "Key checks", "--public-only set.")
    elif not (key and secret):
        report("SKIP", "Key checks", "DELTA_KEY / DELTA_SECRET not set.",
               "export DELTA_KEY=... DELTA_SECRET=... (a read-only key is enough).")
    else:
        keys_tested = True
        if check_signed(base, key, secret):
            check_private_ws(env["ws_private"], key, secret)
    return finish(keys_tested)


def finish(keys_tested=False):
    fails, warns = RESULTS.count("FAIL"), RESULTS.count("WARN")
    if fails:
        verdict = "Fix the FAIL items before going live."
    elif not keys_tested:
        verdict = ("Public checks passed%s. Key, whitelist and signing not tested: "
                   "set DELTA_KEY and DELTA_SECRET and run again." % (" with warnings" if warns else ""))
    elif warns:
        verdict = "Connection checks passed with warnings. Read the WARN items before going live."
    else:
        verdict = "Connection checks passed. This does not test your strategy or risk limits."
    if JSON_MODE:
        print(json.dumps(dict(META, finished=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                              keys_tested=keys_tested,
                              summary={"pass": RESULTS.count("PASS"), "warn": warns, "fail": fails},
                              verdict=verdict, checks=CHECKS), indent=2))
    else:
        print("\nSummary: %d pass, %d warn, %d fail" % (RESULTS.count("PASS"), warns, fails))
        print(verdict)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
