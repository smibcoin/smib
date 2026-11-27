"""
Stats page for the SMIB pool (served by echelon_bridge.py; standard library only).

    GET /            HTML page (refreshes itself every 30 s)
    GET /api/stats   the same data as JSON

Listens on 127.0.0.1 by default (--stats-listen). Worker names come from miners and are untrusted, so every
value is HTML-escaped. The payouts database is opened read-only.
"""
import asyncio
import collections
import html
import json
import os
import time

HASHRATE_WINDOW = 600  # seconds of shares used for hashrate estimates
MAX_BLOCKS_SHOWN = 50
WORKER_KEEP = 24 * 3600  # forget workers with no accepted share for this long
MAX_WORKERS_SHOWN = 500
SNAPSHOT_CACHE = 5.0  # seconds a built page/API answer is reused (page views can't load the pool)
REQUEST_DEADLINE = 10.0  # seconds a client gets to send its whole request
MAX_HEADER_LINES = 64


class Stats:
    def __init__(self, share_log_path):
        self.started = time.time()
        self.recent = collections.deque()  # (t, worker, diff) of accepted shares in the hashrate window
        self.workers = {}  # worker -> dict(accepted, rejected, last_share, diff)
        self.blocks = collections.deque(maxlen=MAX_BLOCKS_SHOWN)  # dicts, newest last
        self._load(share_log_path)

    def _load(self, path):
        """Rebuild recent shares and the block list from the share log after a restart."""
        path = os.path.expanduser(path)
        if not os.path.exists(path):
            return
        cutoff = time.time() - HASHRATE_WINDOW
        with open(path) as f:
            for line in f:
                try:  # skip damaged lines (e.g. a partial last line after a crash) instead of failing to start
                    s = json.loads(line)
                    t, worker, diff = float(s["t"]), str(s["worker"]), float(s["diff"])
                except (ValueError, KeyError, TypeError):
                    continue
                if s.get("block"):
                    self.blocks.append({"height": s.get("height"), "worker": worker, "t": t,
                                        "achieved": s.get("achieved")})
                if t >= cutoff:
                    self.recent.append((t, worker, diff))
                    w = self.workers.setdefault(worker, {"accepted": 0, "rejected": 0, "last_share": 0, "diff": 0})
                    w["accepted"] += 1
                    w["last_share"] = max(w["last_share"], t)
                    w["diff"] = diff

    def on_share(self, worker, diff, height, is_block, achieved):
        now = time.time()
        self.recent.append((now, worker, diff))
        w = self.workers.setdefault(worker, {"accepted": 0, "rejected": 0, "last_share": 0, "diff": 0})
        w["accepted"] += 1
        w["last_share"] = now
        w["diff"] = diff
        if is_block:
            self.blocks.append({"height": height, "worker": worker, "t": now, "achieved": achieved})

    def on_reject(self, worker):
        # Only count rejects for workers that already have an accepted share: rejected shares cost an attacker
        # nothing, so they must not create table entries (memory, page size).
        w = self.workers.get(worker)
        if w is not None:
            w["rejected"] += 1

    def prune(self, keep=WORKER_KEEP):
        """Forget workers whose last accepted share is older than `keep` seconds."""
        cutoff = time.time() - keep
        for name in [n for n, w in self.workers.items() if w["last_share"] < cutoff]:
            del self.workers[name]

    def hashrates(self):
        """(pool hashrate, {worker: hashrate}) in hashes/s over the last HASHRATE_WINDOW seconds."""
        now = time.time()
        while self.recent and self.recent[0][0] < now - HASHRATE_WINDOW:
            self.recent.popleft()
        span = min(HASHRATE_WINDOW, max(60.0, now - self.started)) if self.recent else HASHRATE_WINDOW
        by = {}
        for _, worker, diff in self.recent:
            by[worker] = by.get(worker, 0.0) + diff
        return sum(by.values()) * 2**32 / span, {w: d * 2**32 / span for w, d in by.items()}


def fmt_rate(h):
    for unit, div in (("TH/s", 1e12), ("GH/s", 1e9), ("MH/s", 1e6), ("kH/s", 1e3)):
        if h >= div:
            return f"{h / div:.2f} {unit}"
    return f"{h:.0f} H/s"


def fmt_ago(t):
    if not t:
        return "never"
    s = int(time.time() - t)
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60}m ago"
    return f"{s // 3600}h {s % 3600 // 60}m ago"


def build_snapshot(pool):
    """Everything the page shows, as plain JSON-able data."""
    st = pool.stats_page
    st.prune()
    pool_rate, rates = st.hashrates()
    connected = {}
    for c in list(pool.clients):
        if getattr(c, "authorized", True):  # unauthorized connections have no worker name yet
            connected[c.worker] = connected.get(c.worker, 0) + 1
    workers = []
    names = set(st.workers) | set(connected)
    if len(names) > MAX_WORKERS_SHOWN:  # keep the busiest/most recent
        names = set(sorted(names, key=lambda n: (rates.get(n, 0.0), st.workers.get(n, {}).get("last_share", 0)),
                           reverse=True)[:MAX_WORKERS_SHOWN])
    for name in sorted(names):
        w = st.workers.get(name, {"accepted": 0, "rejected": 0, "last_share": 0, "diff": 0})
        workers.append({"worker": name, "connections": connected.get(name, 0), "hashrate": rates.get(name, 0.0),
                        "accepted": w["accepted"], "rejected": w["rejected"], "share_difficulty": w["diff"],
                        "last_share": w["last_share"]})
    chain = pool.chain_info or {}
    net_rate = chain.get("difficulty", 0) * 2**32 / pool.args_spacing if chain else 0
    state = None
    try:
        from payouts import read_state  # lazy: payouts imports this module's sibling echelon_bridge
        state = read_state(pool.args.payout_db)
    except Exception:
        state = None
    statuses = state[1] if state else {}
    blocks = [{**b, "status": statuses.get(b["height"], "pending payout run" if state else "unknown")}
              for b in reversed(st.blocks)]
    balances = []
    if state:
        for a, (payable, immature, paid) in sorted(state[0].items()):
            balances.append({"address": a, "payable": payable / 100, "immature": immature / 100, "paid": paid / 100})
    return {
        "time": time.time(),
        "pool": {"hashrate": pool_rate, "miners": len(pool.clients), "workers_seen": len(workers),
                 "shares": pool.stats["shares"], "low": pool.stats["low"], "stale": pool.stats["stale"],
                 "duplicate": pool.stats["dup"], "blocks_found": len(st.blocks),
                 "fee_percent": pool.args.fee_percent, "min_payout": pool.args.min_payout,
                 "uptime": time.time() - st.started},
        "chain": {"network": chain.get("chain"), "height": chain.get("blocks"), "difficulty": chain.get("difficulty"),
                  "network_hashrate": net_rate, "block_time_target": pool.args_spacing},
        "workers": workers,
        "blocks": blocks,
        "balances": balances,
        "pool_fee_kept": (state[2] / 100) if state else None,
    }


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="30">
<title>SMIB pool</title><style>
:root{{--bg:#fff;--fg:#1d1d1f;--muted:#6e6e73;--line:#e5e5ea;--card:#f5f5f7;--accent:#0a7d4f}}
@media (prefers-color-scheme:dark){{:root{{--bg:#111;--fg:#eee;--muted:#999;--line:#2c2c2e;--card:#1c1c1e;--accent:#3ccf8e}}}}
body{{margin:0;padding:16px;font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--fg)}}
main{{max-width:1100px;margin:auto}} h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:16px;margin:24px 0 8px}}
.muted{{color:var(--muted)}} .cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}}
.card{{background:var(--card);border-radius:10px;padding:10px 12px}} .card b{{display:block;font-size:20px}}
.wrap{{overflow-x:auto}} table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}
th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);white-space:nowrap}}
th{{color:var(--muted);font-weight:600}} td.num,th.num{{text-align:right}} .ok{{color:var(--accent)}}
.addr{{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px}}
</style></head><body><main>
<h1>SMIB pool</h1><div class="muted">{network} · PPLNS · {fee}% fee · minimum payout {minpay} SMIB · updated {updated} UTC</div>
<div class="cards" style="margin-top:12px">
<div class="card"><span class="muted">Pool hashrate</span><b>{pool_rate}</b></div>
<div class="card"><span class="muted">Miners connected</span><b>{miners}</b></div>
<div class="card"><span class="muted">Blocks found</span><b>{blocks_found}</b></div>
<div class="card"><span class="muted">Chain height</span><b>{height}</b></div>
<div class="card"><span class="muted">Network difficulty</span><b>{difficulty}</b></div>
<div class="card"><span class="muted">Network hashrate (est.)</span><b>{net_rate}</b></div>
</div>
<h2>Workers</h2><div class="wrap"><table><tr><th>Worker</th><th class="num">Hashrate (10 min)</th><th class="num">Share diff</th>
<th class="num">Accepted</th><th class="num">Rejected</th><th>Last share</th><th class="num">Conn.</th></tr>{worker_rows}</table></div>
<h2>Blocks found</h2><div class="wrap"><table><tr><th class="num">Height</th><th>Found by</th><th>When</th><th class="num">Share difficulty reached</th><th>Status</th></tr>{block_rows}</table></div>
<h2>Balances</h2>{balances}
<p class="muted">Shares since start: {shares} · rejected low {low}, stale {stale}, duplicate {dup}. JSON: <a href="/api/stats">/api/stats</a></p>
</main></body></html>"""


def render_html(s):
    e = html.escape
    p, c = s["pool"], s["chain"]
    worker_rows = "".join(
        f"<tr><td class='addr'>{e(w['worker'])}</td><td class='num'>{fmt_rate(w['hashrate'])}</td>"
        f"<td class='num'>{w['share_difficulty']:.4g}</td><td class='num'>{w['accepted']}</td>"
        f"<td class='num'>{w['rejected']}</td><td>{fmt_ago(w['last_share'])}</td><td class='num'>{w['connections']}</td></tr>"
        for w in s["workers"]) or "<tr><td colspan=7 class='muted'>No workers yet</td></tr>"
    block_rows = "".join(
        f"<tr><td class='num'>{b['height']}</td><td class='addr'>{e(b['worker'])}</td><td>{fmt_ago(b['t'])}</td>"
        f"<td class='num'>{(b['achieved'] or 0):.4g}</td><td{' class=ok' if b['status'] == 'mature' else ''}>{e(b['status'])}</td></tr>"
        for b in s["blocks"]) or "<tr><td colspan=5 class='muted'>No blocks yet</td></tr>"
    if s["balances"]:
        balances = ("<div class='wrap'><table><tr><th>Address</th><th class='num'>Payable</th><th class='num'>Immature</th>"
                    "<th class='num'>Paid</th></tr>" + "".join(
                        f"<tr><td class='addr'>{e(b['address'])}</td><td class='num'>{b['payable']:,.2f}</td>"
                        f"<td class='num'>{b['immature']:,.2f}</td><td class='num'>{b['paid']:,.2f}</td></tr>"
                        for b in s["balances"]) + "</table></div>")
        if s["pool_fee_kept"] is not None:
            balances += f"<p class='muted'>Pool fee kept: {s['pool_fee_kept']:,.2f} SMIB</p>"
    else:
        balances = "<p class='muted'>No payout data yet (payouts.py has not run).</p>"
    return PAGE.format(
        network=e(str(c["network"] or "?")), fee=e(f"{p['fee_percent']:g}"), minpay=e(f"{p['min_payout']:,.0f}"),
        updated=time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(s["time"])), pool_rate=fmt_rate(p["hashrate"]),
        miners=p["miners"], blocks_found=p["blocks_found"], height=e(str(c["height"])),
        difficulty=e(f"{c['difficulty']:.4g}" if c["difficulty"] is not None else "?"),
        net_rate=fmt_rate(c["network_hashrate"] or 0), worker_rows=worker_rows, block_rows=block_rows,
        balances=balances, shares=p["shares"], low=p["low"], stale=p["stale"], dup=p["duplicate"])


async def serve(pool, host, port, log):
    cache = {}  # kind -> (time built, body)

    def cached(kind):
        hit = cache.get(kind)
        if hit and time.time() - hit[0] < SNAPSHOT_CACHE:
            return hit[1]
        snap = build_snapshot(pool)
        body = json.dumps(snap).encode() if kind == "json" else render_html(snap).encode()
        cache[kind] = (time.time(), body)
        return body

    async def read_request(reader):
        request = await reader.readline()
        for _ in range(MAX_HEADER_LINES):  # drain headers (bounded)
            line = await reader.readline()
            if line in (b"\r\n", b"\n", b""):
                return request
        raise ValueError("too many header lines")

    async def handle(reader, writer):
        try:
            request = await asyncio.wait_for(read_request(reader), timeout=REQUEST_DEADLINE)
            parts = request.decode(errors="replace").split()
            path = parts[1] if len(parts) >= 2 else "/"
            if parts and parts[0] != "GET":
                status, ctype, body = "405 Method Not Allowed", "text/plain", b"GET only\n"
            elif path.split("?")[0] == "/api/stats":
                status, ctype = "200 OK", "application/json"
                body = cached("json")
            elif path.split("?")[0] == "/":
                status, ctype = "200 OK", "text/html; charset=utf-8"
                body = cached("html")
            else:
                status, ctype, body = "404 Not Found", "text/plain", b"not found\n"
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                         "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
                         "Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'\r\n"
                         "Connection: close\r\n\r\n".encode() + body)
            await writer.drain()
        except Exception as ex:  # never let a bad request disturb the pool
            log.debug("stats page request failed: %s", ex)
        finally:
            writer.close()

    server = await asyncio.start_server(handle, host, port)
    log.info("stats page on http://%s:%d/", host, port)
    return server
