"""
Public pool website for the SMIB pool (served by echelon_bridge.py; standard library only).

    GET /                     the pool site (web/index.html + web/app.js + web/style.css; no inline scripts)
    GET /api/pool             pool + round + network + latest block (for the banner)
    GET /api/hashrate         24 h of pool hashrate (5-minute buckets) and network difficulty samples
    GET /api/blocks           recent blocks found by the pool, with finder, effort (luck) and payout status
    GET /api/blocks/mature    the latest matured blocks (from the payouts database)
    GET /api/top              top miners over 24 h (addresses shortened on the server)
    GET /api/miner/<address>  one address: rigs (with offline warnings), hashrate history, balance, payouts

Listens on 127.0.0.1 by default (--stats-listen); publish it through an HTTPS reverse proxy or tunnel.
Everything shown comes from data the pool already has (share log, payouts.py database, node RPC).
Worker names are validated by the pool ([A-Za-z0-9:._-]); the page inserts all data as text, never as
HTML, and the strict Content-Security-Policy allows only the pool's own script/style files.
Balances are never listed publicly: an address's details are shown only when that address is looked up.
"""
import asyncio
import collections
import json
import os
import re
import sqlite3
import time
import urllib.parse

HASHRATE_WINDOW = 600       # seconds of shares for the "current" hashrate
BUCKET = 300                # history bucket (5 minutes)
HISTORY = 24 * 3600         # history kept (24 h)
OFFLINE_AFTER = 600         # a rig with no share for this long is shown as offline
MAX_BLOCKS = 200
WORKER_KEEP = 24 * 3600     # forget workers with no accepted share for this long
CACHE_SECONDS = 5.0
MAX_CACHE = 1000
REQUEST_DEADLINE = 10.0
MAX_HEADER_LINES = 64
ADDRESS_RE = re.compile(r"(smib|smibtest|smibreg):[02-9ac-hj-np-z]{20,120}")
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8"), "/logo.png": ("logo.png", "image/png"),
          "/favicon.ico": ("logo.png", "image/png")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def address_of(worker):
    """The payout address part of a worker name ("<address>.<rig>"), lower-case."""
    return worker.split(".", 1)[0].strip().lower()


def rig_of(worker):
    parts = worker.split(".", 1)
    return parts[1] if len(parts) > 1 and parts[1] else "default"


def short(address):
    """smib:nqtsq5g5...xyz -> smib:nqts…yz (public lists never show full addresses)."""
    if ":" not in address:
        return address[:6] + "…"
    prefix, rest = address.split(":", 1)
    return f"{prefix}:{rest[:4]}…{rest[-2:]}" if len(rest) > 8 else address


class Stats:
    def __init__(self, share_log_path):
        self.started = time.time()
        self.recent = collections.deque()          # (t, worker, diff) in the last HASHRATE_WINDOW
        self.workers = {}                          # worker -> {accepted, rejected, last_share, diff}
        self.blocks = collections.deque(maxlen=MAX_BLOCKS)  # {height, worker, t, achieved, effort, bdiff}
        self.blocks_found = 0                      # every block in the share log (the list above keeps only the latest)
        self.block_times = collections.deque()     # times of blocks found in the last 24 h
        self.pool_buckets = collections.OrderedDict()       # bucket start -> summed share difficulty
        self.addr_buckets = {}                     # address -> {bucket start: work}
        self.net_samples = collections.deque()     # (t, network difficulty)
        self.round_work = 0.0                      # share difficulty since the pool's last block
        self.first_recent = None                   # oldest share reloaded into the 10-minute window
        self._load(share_log_path)

    # ---------------------------------------------------------------- input
    def _load(self, path):
        """Rebuild history, rounds and blocks from the share log after a restart."""
        path = os.path.expanduser(path)
        if not os.path.exists(path):
            return
        now = time.time()
        cutoff = now - HISTORY
        with open(path) as f:
            for line in f:
                try:  # skip damaged lines (e.g. a partial last line after a crash) instead of failing to start
                    s = json.loads(line)
                    t, worker, diff = float(s["t"]), str(s["worker"]), float(s["diff"])
                except (ValueError, KeyError, TypeError):
                    continue
                if t >= cutoff:
                    recent = t >= now - HASHRATE_WINDOW
                    if recent and self.first_recent is None:
                        self.first_recent = t
                    self.on_share(worker, diff, t=t, keep_recent=recent)
                else:
                    self.round_work += diff
                if s.get("block"):
                    bdiff = s.get("bdiff")
                    self.on_block(s.get("height"), worker, s.get("achieved"),
                                  bdiff if isinstance(bdiff, (int, float)) and bdiff > 0 else None, t=t)

    def on_share(self, worker, diff, height=None, is_block=False, achieved=None, t=None, keep_recent=True):
        now = t if t is not None else time.time()
        if keep_recent:
            self.recent.append((now, worker, diff))
        w = self.workers.setdefault(worker, {"accepted": 0, "rejected": 0, "last_share": 0, "diff": 0})
        w["accepted"] += 1
        w["last_share"] = max(w["last_share"], now)
        w["diff"] = diff
        b = int(now // BUCKET) * BUCKET
        self.pool_buckets[b] = self.pool_buckets.get(b, 0.0) + diff
        ab = self.addr_buckets.setdefault(address_of(worker), {})
        ab[b] = ab.get(b, 0.0) + diff
        self.round_work += diff

    def on_block(self, height, worker, achieved, bdiff, t=None):
        """A block found by the pool: record its effort and start a new round."""
        effort = (self.round_work / bdiff) if bdiff else None
        bt = t if t is not None else time.time()
        self.blocks.append({"height": height, "worker": worker, "t": bt,
                            "achieved": achieved, "effort": effort, "bdiff": bdiff})
        self.blocks_found += 1
        self.block_times.append(bt)
        self.round_work = 0.0

    def blocks_since(self, cutoff):
        """Blocks found at or after `cutoff` (drops older times; only used with the 24 h cutoff)."""
        while self.block_times and self.block_times[0] < cutoff:
            self.block_times.popleft()
        return len(self.block_times)

    def on_reject(self, worker):
        # Only count rejects for workers that already have an accepted share: rejected shares cost an attacker
        # nothing, so they must not create table entries.
        w = self.workers.get(worker)
        if w is not None:
            w["rejected"] += 1

    def on_network(self, difficulty):
        now = time.time()
        if difficulty and (not self.net_samples or now - self.net_samples[-1][0] >= 60):
            self.net_samples.append((now, float(difficulty)))

    def prune(self):
        now = time.time()
        while self.recent and self.recent[0][0] < now - HASHRATE_WINDOW:
            self.recent.popleft()
        cutoff = int((now - HISTORY) // BUCKET) * BUCKET
        while self.pool_buckets and next(iter(self.pool_buckets)) < cutoff:
            self.pool_buckets.popitem(last=False)
        for a in list(self.addr_buckets):
            ab = self.addr_buckets[a]
            for b in [b for b in ab if b < cutoff]:
                del ab[b]
            if not ab:
                del self.addr_buckets[a]
        while self.net_samples and self.net_samples[0][0] < now - HISTORY:
            self.net_samples.popleft()
        for name in [n for n, w in self.workers.items() if w["last_share"] < now - WORKER_KEEP]:
            del self.workers[name]

    # ---------------------------------------------------------------- numbers
    def hashrates(self):
        """(pool hashrate, {worker: hashrate}) in hashes/s over the last HASHRATE_WINDOW seconds."""
        self.prune()
        now = time.time()
        # The window covers HASHRATE_WINDOW once the pool has run that long; right after a restart the shares
        # reloaded from the log still cover their own time span, so measure from the earlier of the two.
        begin = min(self.started, self.first_recent) if self.first_recent else self.started
        span = min(HASHRATE_WINDOW, max(60.0, now - begin))
        by = {}
        for _, worker, diff in self.recent:
            by[worker] = by.get(worker, 0.0) + diff
        return sum(by.values()) * 2**32 / span, {w: d * 2**32 / span for w, d in by.items()}

    def data_start(self, buckets=None):
        """Start of the data we have: the earliest bucket, or the pool's start time."""
        starts = [int(self.started // BUCKET) * BUCKET]
        if buckets:
            starts.append(min(buckets))
        return min(starts)

    def history(self, buckets, hours=24):
        """[[bucket start, hashes/s], ...] for the last `hours` (or since data starts), oldest first."""
        now = time.time()
        last = int(now // BUCKET) * BUCKET
        first = max(last - (int(hours * 3600) // BUCKET - 1) * BUCKET, self.data_start(self.pool_buckets))
        out = []
        b = first
        while b <= last:
            span = BUCKET if b < last else max(60.0, now - b)
            out.append([b, round(buckets.get(b, 0.0) * 2**32 / span)])
            b += BUCKET
        return out


def read_db(path, query, args=()):
    """Read-only query on the payouts database; [] if it doesn't exist (yet) or can't be read."""
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        return []
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            return db.execute(query, args).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return []


class Site:
    """Builds the JSON answers from the pool's live state."""

    def __init__(self, pool):
        self.pool = pool
        self.cache = {}

    def cached(self, key, build):
        hit = self.cache.get(key)
        now = time.time()
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
        body = json.dumps(build(), separators=(",", ":")).encode()
        if len(self.cache) >= MAX_CACHE:
            self.cache.clear()
        self.cache[key] = (now, body)
        return body

    def chain(self):
        c = self.pool.chain_info or {}
        diff = float(c.get("difficulty") or 0)
        return {"network": c.get("chain"), "height": c.get("blocks"), "difficulty": diff,
                "hashrate": diff * 2**32 / self.pool.args_spacing, "block_time": self.pool.args_spacing}

    def statuses(self):
        return dict(read_db(self.pool.args.payout_db, "SELECT height, status FROM blocks"))

    def api_pool(self):
        st, a = self.pool.stats_page, self.pool.args
        rate, rates = st.hashrates()
        net = self.chain()
        online = {w for w in rates}
        # "Miners online" counts rigs that sent work in the hashrate window, not open connections: a miner with
        # backup pool slots pointing here opens several connections (e.g. a Matchbox after a pool restart).
        connections = sum(1 for c in list(self.pool.clients) if getattr(c, "authorized", False))
        miners = len(online)
        now = time.time()
        blocks_24h = st.blocks_since(now - 86400)
        last = st.blocks[-1] if st.blocks else None
        status = self.statuses()
        return {
            "updated": now,
            "pool": {"hashrate": rate, "miners": miners, "connections": connections, "workers_online": len(online),
                     "addresses_online": len({address_of(w) for w in online}),
                     "blocks_24h": blocks_24h, "blocks_total": st.blocks_found, "fee_percent": a.fee_percent,
                     "min_payout": a.min_payout, "stratum_url": a.public_stratum_url or "",
                     "gpu_stratum_url": getattr(a, "public_gpu_stratum_url", "") or "",
                     "gpu_max_mhs": getattr(a, "gpu_max_mhs", 0) if getattr(a, "gpu_port", 0) else 0,
                     "explorer_url": a.explorer_url or "", "website_url": a.website_url or "",
                     # The network figure comes from the difficulty and lags behind sudden hashrate jumps; the pool can't be
                     # more than the whole network, so cap the share at 100% (the network figure itself stays as is).
                     "share_of_network": min(1.0, rate / net["hashrate"]) if net["hashrate"] else None},
            "round": {"work": st.round_work, "effort": (st.round_work / net["difficulty"]) if net["difficulty"] else None,
                      "expected_seconds": (net["difficulty"] * 2**32 / rate) if rate else None,
                      "since": last["t"] if last else st.started},
            "network": net,
            "last_block": ({"height": last["height"], "t": last["t"], "finder": short(address_of(last["worker"])),
                            "effort": last["effort"], "status": status.get(last["height"], "pending")} if last else None),
        }

    def api_hashrate(self):
        st = self.pool.stats_page
        st.prune()
        st.blocks_since(time.time() - 86400)  # drop block times older than 24 h
        return {"bucket": BUCKET, "pool": st.history(st.pool_buckets),
                "network": [[round(t), d * 2**32 / self.pool.args_spacing] for t, d in st.net_samples],
                "blocks": [round(t) for t in st.block_times]}  # when the pool found blocks (chart markers)

    def api_blocks(self):
        st = self.pool.stats_page
        status = self.statuses()
        rewards = dict(read_db(self.pool.args.payout_db, "SELECT height, reward FROM blocks"))
        return {"blocks": [{"height": b["height"], "t": b["t"], "finder": short(address_of(b["worker"])),
                            "effort": b["effort"], "status": status.get(b["height"], "pending"),
                            "reward": (rewards.get(b["height"]) or 0) / 100 if rewards.get(b["height"]) else None}
                           for b in list(reversed(st.blocks))[:30]]}

    def api_blocks_mature(self):
        """The latest matured blocks, from the payouts database (the in-memory list only holds recent blocks)."""
        rows = read_db(self.pool.args.payout_db, "SELECT height, share_t, worker, reward FROM blocks "
                                                 "WHERE status = 'mature' ORDER BY height DESC LIMIT 30")
        return {"blocks": [{"height": h, "t": t, "finder": short(address_of(w or "")), "effort": None,
                            "status": "mature", "reward": (r / 100) if r else None} for h, t, w, r in rows]}

    def api_top(self):
        st = self.pool.stats_page
        st.prune()
        now = time.time()
        span = min(HISTORY, max(BUCKET, now - st.data_start(st.pool_buckets)))
        rows = []
        for a, ab in st.addr_buckets.items():
            work = sum(ab.values())
            rigs = sum(1 for w, v in st.workers.items() if address_of(w) == a and v["last_share"] >= now - OFFLINE_AFTER)
            rows.append((work, a, rigs))
        rows.sort(reverse=True)
        return {"miners": [{"address": short(a), "hashrate": work * 2**32 / span, "rigs_online": rigs}
                           for work, a, rigs in rows[:10]]}

    def api_miner(self, address):
        st, a = self.pool.stats_page, self.pool.args
        address = address.lower()
        _, rates = st.hashrates()
        now = time.time()
        connected = {}
        for c in list(self.pool.clients):
            if getattr(c, "authorized", False) and address_of(c.worker) == address:
                connected[c.worker] = connected.get(c.worker, 0) + 1
        rigs = []
        for worker in sorted(set(w for w in st.workers if address_of(w) == address) | set(connected)):
            w = st.workers.get(worker, {"accepted": 0, "rejected": 0, "last_share": 0, "diff": 0})
            silent = now - w["last_share"] if w["last_share"] else None
            state = "online" if silent is not None and silent < OFFLINE_AFTER else \
                    ("no shares yet" if silent is None else "offline")
            rigs.append({"rig": rig_of(worker), "hashrate": rates.get(worker, 0.0), "last_share": w["last_share"] or None,
                         "accepted": w["accepted"], "rejected": w["rejected"], "share_difficulty": w["diff"],
                         "connections": connected.get(worker, 0), "state": state})
        bal = {"payable": 0, "immature": 0, "paid": 0}
        for status, amt in read_db(a.payout_db, "SELECT b.status, SUM(c.amount) FROM credits c JOIN blocks b "
                                                "ON b.height = c.height WHERE c.address = ? GROUP BY b.status", (address,)):
            if status == "mature":
                bal["payable"] += amt
            elif status == "immature":
                bal["immature"] += amt
        payouts = read_db(a.payout_db, "SELECT t, amount, txid FROM payouts WHERE address = ? ORDER BY t DESC LIMIT 50",
                          (address,))
        paid = sum(p[1] for p in read_db(a.payout_db, "SELECT t, amount FROM payouts WHERE address = ?", (address,)))
        bal["payable"] -= paid
        bal["paid"] = paid
        found = [b for b in st.blocks if address_of(b["worker"]) == address]
        return {"address": address, "known": bool(rigs or paid or bal["immature"] or bal["payable"]),
                "hashrate": sum(r["hashrate"] for r in rigs), "rigs": rigs,
                "history": st.history(st.addr_buckets.get(address, {})),
                "balance": {k: v / 100 for k, v in bal.items()}, "min_payout": a.min_payout,
                "payouts": [{"t": t, "amount": amt / 100, "txid": None if str(txid).startswith("pending:") else txid,
                             "pending": str(txid).startswith("pending:")} for t, amt, txid in payouts],
                "blocks_found": len(found)}


async def serve(pool, host, port, log):
    site = Site(pool)
    static = {}
    for path, (name, ctype) in STATIC.items():
        full = os.path.join(WEB_DIR, name)
        if os.path.exists(full):
            with open(full, "rb") as f:
                static[path] = (f.read(), ctype)

    async def read_request(reader):
        request = await reader.readline()
        for _ in range(MAX_HEADER_LINES):  # drain headers (bounded)
            line = await reader.readline()
            if line in (b"\r\n", b"\n", b""):
                return request
        raise ValueError("too many header lines")

    def route(path):
        path = path.split("?", 1)[0]
        if path in static:
            body, ctype = static[path]
            return "200 OK", ctype, body, "max-age=60"
        if path == "/api/pool":
            return "200 OK", "application/json", site.cached("pool", site.api_pool), "no-store"
        if path == "/api/hashrate":
            return "200 OK", "application/json", site.cached("hashrate", site.api_hashrate), "no-store"
        if path == "/api/blocks":
            return "200 OK", "application/json", site.cached("blocks", site.api_blocks), "no-store"
        if path == "/api/blocks/mature":
            return "200 OK", "application/json", site.cached("blocks_mature", site.api_blocks_mature), "no-store"
        if path == "/api/top":
            return "200 OK", "application/json", site.cached("top", site.api_top), "no-store"
        if path.startswith("/api/miner/"):
            addr = urllib.parse.unquote(path[len("/api/miner/"):])  # the page sends ":" as %3A
            if not ADDRESS_RE.fullmatch(addr):
                return "400 Bad Request", "application/json", b'{"error":"not a SMIB address"}', "no-store"
            return "200 OK", "application/json", site.cached("m:" + addr.lower(), lambda: site.api_miner(addr)), "no-store"
        return "404 Not Found", "application/json", b'{"error":"not found"}', "no-store"

    async def handle(reader, writer):
        try:
            request = await asyncio.wait_for(read_request(reader), timeout=REQUEST_DEADLINE)
            parts = request.decode(errors="replace").split()
            if len(parts) < 2 or parts[0] not in ("GET", "HEAD"):
                status, ctype, body, cache = "405 Method Not Allowed", "text/plain", b"GET only\n", "no-store"
            else:
                try:
                    status, ctype, body, cache = route(parts[1])
                except Exception as ex:
                    log.warning("pool site error on %r: %s", parts[1][:100], ex)
                    status, ctype, body, cache = "500 Internal Server Error", "application/json", b'{"error":"internal"}', "no-store"
            head = (f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                    f"Cache-Control: {cache}\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\n"
                    f"Content-Security-Policy: {CSP}\r\nConnection: close\r\n\r\n").encode()
            writer.write(head + (b"" if parts and parts[0] == "HEAD" else body))
            await writer.drain()
        except Exception as ex:  # never let a bad request disturb the pool
            log.debug("pool site request failed: %s", ex)
        finally:
            writer.close()

    server = await asyncio.start_server(handle, host, port)
    log.info("pool site on http://%s:%d/", host, port)
    return server
