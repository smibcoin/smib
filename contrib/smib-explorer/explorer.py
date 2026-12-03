#!/usr/bin/env python3
"""SMIB block explorer: indexes a smibd node into SQLite and serves HTML pages and a JSON API.

    python3 contrib/smib-explorer/explorer.py --network testnet
    then open http://127.0.0.1:7352/

Python 3 standard library only. The node needs no extra options (no -txindex): the explorer
reads every block with `getblock <hash> 2` and keeps its own index of outputs (outpoint ->
address, value, spent by), which is what makes address pages possible. Reorgs are handled by
comparing stored block hashes with the node's and rolling back.

Pages: /  /block/<height|hash>  /tx/<txidem|txid>  /address/<address>  /search?q=...
JSON:  /api/stats  /api/block/<..>  /api/tx/<..>  /api/address/<..>

Listens on 127.0.0.1 only by default. To publish it, put it behind a reverse proxy or tunnel
with HTTPS; don't open the port directly. All values from the chain (addresses, OP_RETURN
text, ...) are HTML-escaped, and pages carry a strict Content-Security-Policy (no scripts).
"""
import argparse
import base64
import decimal
import html
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

COIN = 100  # SMIB has 2 decimal places
NETWORKS = {  # rpc port, data dir, address prefix
    "mainnet": (7327, "~/.smib", "smib"),
    "testnet": (7329, "~/.smib/testnet", "smibtest"),
    "regtest": (18532, "~/.smib/regtest", "smibreg"),
}
HALVING_INTERVAL = {"mainnet": 1_050_000, "testnet": 1_050_000, "regtest": 150}  # nSubsidyHalvingInterval
INITIAL_SUBSIDY = 10_000_000 * COIN  # consensus.initialSubsidy (base units), same on all three networks
TARGET_SPACING = 120  # seconds (nPowTargetSpacing)
AVG_WINDOW = 720  # blocks used for the recent average block time (about a day)
HEX64 = re.compile(r"[0-9a-fA-F]{64}")  # always used with fullmatch (a "$" would also accept a trailing newline)
ADDRESS = re.compile(r"(smib|smibtest|smibreg):[02-9ac-hj-np-z]{20,200}")
HEIGHT = re.compile(r"[0-9]{1,10}")
MAX_PAGE = 1000  # address history pages (50 transactions each)
STATS_CACHE = 10.0  # seconds the home-page stats (3 node RPC calls) are reused
WEB_RPC_SLOTS = 4  # web requests that may call the node at the same time
MAX_REQUESTS = 64  # HTTP requests handled at the same time; more connections are closed
log = logging.getLogger("explorer")


class SyncError(Exception):
    """The index can't be extended safely (chain changed under us, or data inconsistent): retry later."""


# ------------------------------------------------------------------------------------------ node
class Node:
    """Minimal JSON-RPC client for smibd (cookie or user/password auth). Numbers come back as Decimal."""

    def __init__(self, url, cookie_file=None, user=None, password=None):
        self.url, self.cookie_file, self.user, self.password = url, cookie_file, user, password
        self._id = 0
        self._lock = threading.Lock()

    def _auth(self):
        if self.user is not None:
            cred = f"{self.user}:{self.password}"
        else:
            with open(self.cookie_file) as f:  # re-read: the cookie changes when smibd restarts
                cred = f.read().strip()
        return "Basic " + base64.b64encode(cred.encode()).decode()

    def call(self, method, *params):
        with self._lock:
            self._id += 1
            rid = self._id
        body = json.dumps({"jsonrpc": "1.0", "id": rid, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.url, data=body, headers={
            "Content-Type": "application/json", "Authorization": self._auth()})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                resp = json.loads(r.read(), parse_float=decimal.Decimal)
        except urllib.error.HTTPError as e:  # smibd answers errors with HTTP 500 + JSON body
            resp = json.loads(e.read(), parse_float=decimal.Decimal)
        if resp.get("error"):
            raise RuntimeError(f"{method}: {resp['error'].get('message', resp['error'])}")
        return resp["result"]


def to_sat(v):
    return int((decimal.Decimal(str(v)) * COIN).to_integral_value(rounding=decimal.ROUND_HALF_EVEN))


def fmt_smib(sat):
    sign = "-" if sat < 0 else ""
    sat = abs(int(sat))
    return f"{sign}{sat // COIN:,}.{sat % COIN:02d}"


# ------------------------------------------------------------------------------------------ index
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS blocks(
  height INTEGER PRIMARY KEY, hash TEXT UNIQUE NOT NULL, time INTEGER, txcount INTEGER,
  size INTEGER, bits TEXT, difficulty REAL, reward INTEGER, fees INTEGER);
CREATE TABLE IF NOT EXISTS txs(
  idem TEXT PRIMARY KEY, txid TEXT, height INTEGER NOT NULL, pos INTEGER, size INTEGER,
  fee INTEGER, sends INTEGER, coinbase INTEGER);
CREATE INDEX IF NOT EXISTS txs_txid ON txs(txid);
CREATE INDEX IF NOT EXISTS txs_height ON txs(height);
CREATE TABLE IF NOT EXISTS outputs(
  outpoint TEXT PRIMARY KEY, idem TEXT NOT NULL, n INTEGER, address TEXT, value INTEGER,
  height INTEGER, spent_by TEXT, spent_vin INTEGER, spent_height INTEGER);
CREATE INDEX IF NOT EXISTS outputs_idem ON outputs(idem);
CREATE INDEX IF NOT EXISTS outputs_address ON outputs(address);
CREATE INDEX IF NOT EXISTS outputs_height ON outputs(height);
CREATE INDEX IF NOT EXISTS outputs_spent_by ON outputs(spent_by);
CREATE INDEX IF NOT EXISTS outputs_spent_height ON outputs(spent_height);
CREATE TABLE IF NOT EXISTS addr_tx(
  address TEXT NOT NULL, idem TEXT NOT NULL, height INTEGER NOT NULL, delta INTEGER NOT NULL,
  PRIMARY KEY(address, idem));
CREATE INDEX IF NOT EXISTS addr_tx_height ON addr_tx(address, height);
"""


def open_db(path, readonly=False):
    if readonly:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30, check_same_thread=False)
    else:
        # Created on the main thread, then used only by the indexer thread.
        db = sqlite3.connect(path, timeout=30, check_same_thread=False)
        db.executescript(SCHEMA)
    db.row_factory = sqlite3.Row
    return db


def output_address(vout):
    spk = vout.get("scriptPubKey") or {}
    addrs = spk.get("addresses") or []
    return addrs[0] if len(addrs) == 1 else None


class Indexer:
    def __init__(self, node, db_path):
        self.node = node
        self.db = open_db(db_path)
        self.status = {"node_ok": False, "node_height": None, "error": None, "last_sync": None}

    def db_tip(self):
        r = self.db.execute("SELECT MAX(height) FROM blocks").fetchone()[0]
        return -1 if r is None else r

    def hash_at(self, height):
        r = self.db.execute("SELECT hash FROM blocks WHERE height=?", (height,)).fetchone()
        return r[0] if r else None

    def rollback_from(self, height):
        """Remove blocks >= height (reorg)."""
        log.warning("reorg: rolling back blocks from height %d", height)
        with self.db:
            self.db.execute("UPDATE outputs SET spent_by=NULL, spent_vin=NULL, spent_height=NULL "
                            "WHERE spent_height>=?", (height,))
            self.db.execute("DELETE FROM outputs WHERE height>=?", (height,))
            self.db.execute("DELETE FROM addr_tx WHERE height>=?", (height,))
            self.db.execute("DELETE FROM txs WHERE height>=?", (height,))
            self.db.execute("DELETE FROM blocks WHERE height>=?", (height,))

    def index_block(self, height):
        bhash = self.node.call("getblockhash", height)
        b = self.node.call("getblock", bhash, 2)
        # The new block must sit on the block we stored below it; if not, the chain changed during this sync.
        if height > 0 and b.get("previousblockhash") != self.hash_at(height - 1):
            raise SyncError(f"block {height} does not build on the indexed block {height - 1} (reorg during sync)")
        reward = fees = 0
        with self.db:
            # Pass 1: every new output in the block. Nexa sorts a block's transactions by id, so a
            # transaction can come BEFORE the one that created the coins it spends.
            for tx in b["tx"]:
                for out in tx.get("vout") or []:
                    self.db.execute("INSERT OR REPLACE INTO outputs(outpoint, idem, n, address, value, height) "
                                    "VALUES (?,?,?,?,?,?)", (out["outpoint"], tx["txidem"], out.get("n"),
                                                             output_address(out), to_sat(out.get("value", 0)), height))
            # Pass 2: spends, per-transaction totals and per-address changes.
            for pos, tx in enumerate(b["tx"]):
                idem, vin, vout = tx["txidem"], tx.get("vin") or [], tx.get("vout") or []
                coinbase = 1 if not vin else 0
                deltas = {}
                for i, inp in enumerate(vin):
                    op = inp.get("outpoint")
                    row = self.db.execute("SELECT address, value FROM outputs WHERE outpoint=?", (op,)).fetchone()
                    if row is None:  # can't happen on a consistent index: abort this block (rolled back)
                        raise SyncError(f"block {height} tx {idem} spends unknown outpoint {op}")
                    self.db.execute("UPDATE outputs SET spent_by=?, spent_vin=?, spent_height=? WHERE outpoint=?",
                                    (idem, i, height, op))
                    if row["address"]:
                        deltas[row["address"]] = deltas.get(row["address"], 0) - row["value"]
                sends = 0
                for out in vout:
                    value = to_sat(out.get("value", 0))
                    sends += value
                    addr = output_address(out)
                    if addr:
                        deltas[addr] = deltas.get(addr, 0) + value
                fee = to_sat(tx.get("fee", 0))
                if coinbase:
                    reward += sends
                else:
                    fees += fee
                self.db.execute("INSERT OR REPLACE INTO txs(idem, txid, height, pos, size, fee, sends, coinbase) "
                                "VALUES (?,?,?,?,?,?,?,?)",
                                (idem, tx.get("txid"), height, pos, tx.get("size"), fee, sends, coinbase))
                for addr, d in deltas.items():
                    self.db.execute("INSERT OR REPLACE INTO addr_tx(address, idem, height, delta) VALUES (?,?,?,?)",
                                    (addr, idem, height, d))
            self.db.execute("INSERT OR REPLACE INTO blocks(height, hash, time, txcount, size, bits, difficulty, "
                            "reward, fees) VALUES (?,?,?,?,?,?,?,?,?)",
                            (height, bhash, b.get("time"), b.get("txcount", len(b["tx"])), b.get("size"),
                             b.get("bits"), float(b.get("difficulty", 0)), reward, fees))

    def sync_once(self, max_blocks=500):
        """Catch up with the node (at most max_blocks per call). Returns the number of blocks indexed."""
        tip = self.node.call("getblockcount")
        self.status.update(node_ok=True, node_height=tip, error=None)
        h = min(self.db_tip(), tip)
        if self.db_tip() > tip:  # node's chain got shorter
            self.rollback_from(tip + 1)
        while h >= 0 and self.hash_at(h) != self.node.call("getblockhash", h):
            h -= 1
        if h < self.db_tip():
            self.rollback_from(h + 1)
        done = 0
        for height in range(h + 1, min(tip, h + max_blocks) + 1):
            try:
                self.index_block(height)
            except SyncError as e:
                # Roll back the block below too: the next call's walk-back then finds the real fork point.
                log.warning("%s: rolling back and retrying", e)
                self.rollback_from(max(0, height - 1))
                return done
            done += 1
        self.status["last_sync"] = time.time()
        return done

    def run_forever(self, poll):
        while True:
            try:
                n = self.sync_once()
                if n:
                    log.info("indexed %d block(s), now at height %d", n, self.db_tip())
                    continue  # more to do: don't sleep
            except Exception as e:  # node down, restarting, ...
                self.status.update(node_ok=False, error=str(e))
                log.warning("sync: %s", e)
            time.sleep(poll)


# ------------------------------------------------------------------------------------------ web
CSS = """
:root{--bg:#0F1E38;--bg2:#142849;--panel:#18305A;--gold:#C9A227;--gold2:#E3C866;--text:#E8ECF4;--muted:#A9B6CE;--line:rgba(255,255,255,.08)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
a{color:var(--gold2);text-decoration:none}a:hover{text-decoration:underline}
header{border-bottom:1px solid rgba(201,162,39,.3);background:var(--bg2)}
.wrap{max-width:1100px;margin:0 auto;padding:0 16px}
header .wrap{display:flex;gap:16px;align-items:center;justify-content:space-between;flex-wrap:wrap;min-height:58px;padding-top:8px;padding-bottom:8px}
.brand{font:700 1.2rem Georgia,serif;color:var(--text);letter-spacing:.04em}.brand span{color:var(--gold)}
form{display:flex;gap:6px;flex:1;max-width:520px;min-width:240px}
input[type=search]{flex:1;min-width:0;padding:8px 10px;border-radius:6px;border:1px solid var(--line);background:#0b1730;color:var(--text);font-size:14px}
button{padding:8px 14px;border-radius:6px;border:1px solid var(--gold);background:var(--gold);color:#111;font-weight:600;cursor:pointer}
main{padding:22px 0 40px}h1{font:600 1.5rem Georgia,serif;margin:0 0 14px}h2{font:600 1.15rem Georgia,serif;margin:26px 0 10px;color:var(--gold2)}
.stats{display:grid;gap:10px;grid-template-columns:repeat(3,1fr)}
.stat{background:var(--panel);border-radius:8px;padding:12px 14px;border-top:2px solid var(--gold)}
.stat .k{color:var(--muted);font-size:.8rem;text-transform:uppercase;letter-spacing:.06em}.stat .v{font-size:1.15rem;font-weight:600;overflow-wrap:anywhere}
.scroll{overflow-x:auto;background:var(--panel);border-radius:8px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:500;font-size:.85rem;white-space:nowrap}tr:last-child td{border-bottom:0}
.kv th{width:200px}.num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,Consolas,"Liberation Mono",monospace;font-size:.88em;overflow-wrap:anywhere;word-break:break-all}
.muted{color:var(--muted)}.pos{color:#7fd18b}.neg{color:#f08a7e}.tag{display:inline-block;padding:1px 7px;border-radius:9px;font-size:.78rem;background:rgba(201,162,39,.15);color:var(--gold2)}
.note{background:rgba(201,162,39,.08);border-left:3px solid var(--gold);padding:10px 14px;border-radius:0 6px 6px 0;color:var(--muted)}
.pager{margin-top:10px;display:flex;gap:14px}
footer{border-top:1px solid var(--line);color:var(--muted);font-size:.85rem;padding:18px 0}
@media(max-width:640px){.stats{grid-template-columns:repeat(2,1fr)}.hide-sm{display:none}.kv th{width:auto}.kv th,.kv td{display:block;border:0;padding:4px 12px}.kv th{padding-top:10px}.kv td{border-bottom:1px solid var(--line);padding-bottom:10px}}
"""
CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
e = html.escape


def ago(t):
    if not t:
        return ""
    d = int(time.time() - t)
    if d < 0:
        return "in the future"
    for size, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if d >= size:
            return f"{d // size} {unit} ago"
    return f"{d} s ago"


def fmt_span(sec):
    """Rough duration: '3 y 362 d', '12 d 4 h', '5 h 20 min', '7 min'."""
    sec = max(0, int(sec))
    d, rem = divmod(sec, 86400)
    if d >= 365:
        y, d = divmod(d, 365)
        return f"{y} y {d} d"
    if d:
        return f"{d} d {rem // 3600} h"
    if sec >= 3600:
        return f"{sec // 3600} h {sec % 3600 // 60} min"
    return f"{max(1, sec // 60)} min"


def subsidy(height, interval):
    halvings = height // interval
    return 0 if halvings >= 64 else INITIAL_SUBSIDY >> halvings


def utc(t):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(t)) if t else ""


def fmt_diff(d):
    d = float(d or 0)
    return f"{d:,.2f}" if d >= 1 else f"{d:.3g}"


def fmt_rate(h):
    h = float(h or 0)
    for unit in ("H/s", "kH/s", "MH/s", "GH/s", "TH/s", "PH/s"):
        if h < 1000:
            return f"{h:.2f} {unit}"
        h /= 1000
    return f"{h:.2f} EH/s"


def link_block(h):
    return f'<a href="/block/{int(h)}">{int(h):,}</a>'


def link_tx(idem, short=True):
    s = e(idem[:16] + "…" if short else idem)
    return f'<a class="mono" href="/tx/{e(idem)}">{s}</a>'


def link_addr(a):
    return f'<a class="mono" href="/address/{e(urllib.parse.quote(a, safe=":"))}">{e(a)}</a>' if a else '<span class="muted">(no address)</span>'


class Busy(Exception):
    """Too many web requests are waiting for the node: answer 503."""


class Explorer:
    def __init__(self, node, db_path, indexer, network):
        self.node, self.db_path, self.indexer, self.network = node, db_path, indexer, network
        self.rpc_slots = threading.BoundedSemaphore(WEB_RPC_SLOTS)
        self.stats_cache = (0.0, None)
        self.addr_cache = {}  # (address, tip hash) -> totals; cleared when it grows
        self.cache_lock = threading.Lock()

    def db(self):
        return open_db(self.db_path, readonly=True)

    def web_rpc(self, method, *params):
        """Node calls made for web requests: at most WEB_RPC_SLOTS at once, so page floods can't starve the
        node (or the indexer)."""
        if not self.rpc_slots.acquire(timeout=5):
            raise Busy()
        try:
            return self.node.call(method, *params)
        finally:
            self.rpc_slots.release()

    # ---------------------------------------------------------------- data
    def stats(self):
        with self.cache_lock:
            t, cached = self.stats_cache
            if cached is not None and time.time() - t < STATS_CACHE:
                return cached
        s = self._stats()
        with self.cache_lock:
            self.stats_cache = (time.time(), s)
        return s

    def _stats(self):
        db = self.db()
        tip = db.execute("SELECT * FROM blocks ORDER BY height DESC LIMIT 1").fetchone()
        s = {"network": self.network, "indexed_height": tip["height"] if tip else None,
             "node_height": self.indexer.status.get("node_height"), "node_ok": self.indexer.status.get("node_ok"),
             "tip_hash": tip["hash"] if tip else None, "tip_time": tip["time"] if tip else None,
             "difficulty": tip["difficulty"] if tip else None}
        s["halving"] = self.halving(db, tip)
        try:
            info = self.web_rpc("getblockchaininfo")
            s["supply_sat"] = int(info.get("coinsupply", 0))
            s["hashrate"] = float(self.web_rpc("getnetworkhashps"))
            s["txpool"] = int(self.web_rpc("gettxpoolinfo").get("size", 0))
            s["node_ok"] = True
        except Exception:
            s["node_ok"] = False
        return s

    def halving(self, db, tip):
        """Next halving from the index alone: its height, blocks to go, and an ETA from the recent average block
        time (the last AVG_WINDOW blocks; the 2-minute target until there are 10 blocks to average)."""
        interval = HALVING_INTERVAL.get(self.network)
        if not tip or not interval:
            return None
        h = tip["height"]
        at = (h // interval + 1) * interval
        left = at - h
        avg, measured = TARGET_SPACING, False
        h0 = max(0, h - AVG_WINDOW)
        old = db.execute("SELECT time FROM blocks WHERE height=?", (h0,)).fetchone()
        if old and h - h0 >= 10 and tip["time"] and old["time"] and tip["time"] > old["time"]:
            avg, measured = (tip["time"] - old["time"]) / (h - h0), True
        return {"height": at, "blocks_left": left, "avg_block_time": round(avg, 1), "avg_measured": measured,
                "avg_window": h - h0 if measured else 0, "eta": int(tip["time"] + left * avg) if tip["time"] else None,
                "reward_now_sat": subsidy(h + 1, interval), "reward_after_sat": subsidy(at, interval)}

    def block(self, key):
        db = self.db()
        if HEIGHT.fullmatch(str(key)):
            b = db.execute("SELECT * FROM blocks WHERE height=?", (int(key),)).fetchone()
        elif HEX64.fullmatch(str(key)):
            b = db.execute("SELECT * FROM blocks WHERE hash=?", (key.lower(),)).fetchone()
        else:
            return None
        if not b:
            return None
        txs = db.execute("SELECT * FROM txs WHERE height=? ORDER BY pos", (b["height"],)).fetchall()
        nxt = db.execute("SELECT hash FROM blocks WHERE height=?", (b["height"] + 1,)).fetchone()
        return {"block": dict(b), "txs": [dict(t) for t in txs], "has_next": bool(nxt)}

    def tx(self, key):
        if not HEX64.fullmatch(key or ""):
            return None
        key = key.lower()
        db = self.db()
        t = db.execute("SELECT * FROM txs WHERE idem=? OR txid=?", (key, key)).fetchone()
        if t is None:  # maybe an outpoint: show the transaction that created it
            o = db.execute("SELECT idem FROM outputs WHERE outpoint=?", (key,)).fetchone()
            if o:
                t = db.execute("SELECT * FROM txs WHERE idem=?", (o["idem"],)).fetchone()
        if t is not None:
            brow = db.execute("SELECT hash, time FROM blocks WHERE height=?", (t["height"],)).fetchone()
            if brow is None:  # rolled back by the indexer between the two reads
                return None
            raw = self.web_rpc("getrawtransaction", t["idem"], True, brow["hash"])
            confirmed = True
        else:  # unconfirmed (txpool) transaction
            try:
                raw = self.web_rpc("getrawtransaction", key, True)
            except Busy:
                raise
            except Exception:
                return None
            confirmed = False
        inputs = []
        for inp in raw.get("vin") or []:
            o = db.execute("SELECT * FROM outputs WHERE outpoint=?", (inp.get("outpoint"),)).fetchone()
            inputs.append({"outpoint": inp.get("outpoint"), "value": to_sat(inp.get("amount", 0)),
                           "address": o["address"] if o else None, "from_tx": o["idem"] if o else None})
        outputs = []
        for out in raw.get("vout") or []:
            o = db.execute("SELECT * FROM outputs WHERE outpoint=?", (out.get("outpoint"),)).fetchone()
            spk = out.get("scriptPubKey") or {}
            outputs.append({"n": out.get("n"), "outpoint": out.get("outpoint"), "value": to_sat(out.get("value", 0)),
                            "address": output_address(out), "type": spk.get("type"), "asm": spk.get("asm", ""),
                            "group": spk.get("group") or spk.get("groupId"),
                            "spent_by": o["spent_by"] if o else None})
        tip = db.execute("SELECT MAX(height) FROM blocks").fetchone()[0]
        return {"txidem": raw.get("txidem"), "txid": raw.get("txid"), "size": raw.get("size"),
                "fee": to_sat(raw.get("fee", 0)), "locktime": raw.get("locktime"),
                "height": t["height"] if t else None, "confirmed": confirmed,
                "confirmations": (tip - t["height"] + 1) if t and tip is not None else 0,
                "time": brow["time"] if t else None,
                "coinbase": not (raw.get("vin") or []), "inputs": inputs, "outputs": outputs}

    def address(self, addr, page=0, per_page=50):
        if not ADDRESS.fullmatch(addr or ""):
            return None
        page = min(max(0, page), MAX_PAGE)
        db = self.db()
        tip = db.execute("SELECT hash FROM blocks ORDER BY height DESC LIMIT 1").fetchone()
        key = (addr, tip[0] if tip else None)
        with self.cache_lock:
            totals = self.addr_cache.get(key)
        if totals is None:  # full scans of the address's outputs: once per address per block
            bal = db.execute("SELECT COALESCE(SUM(value),0), COUNT(*) FROM outputs WHERE address=? AND spent_by IS NULL",
                             (addr,)).fetchone()
            rec = db.execute("SELECT COALESCE(SUM(value),0) FROM outputs WHERE address=?", (addr,)).fetchone()[0]
            ntx = db.execute("SELECT COUNT(*) FROM addr_tx WHERE address=?", (addr,)).fetchone()[0]
            totals = (bal[0], bal[1], rec, ntx)
            with self.cache_lock:
                if len(self.addr_cache) > 10000:
                    self.addr_cache.clear()
                self.addr_cache[key] = totals
        bal, rec, ntx = (totals[0], totals[1]), totals[2], totals[3]
        rows = db.execute("SELECT a.idem, a.height, a.delta, b.time FROM addr_tx a JOIN blocks b ON b.height=a.height "
                          "WHERE a.address=? ORDER BY a.height DESC, a.idem LIMIT ? OFFSET ?",
                          (addr, per_page, page * per_page)).fetchall()
        return {"address": addr, "balance": bal[0], "utxos": bal[1], "received": rec, "tx_count": ntx,
                "page": page, "per_page": per_page, "txs": [dict(r) for r in rows]}

    def search(self, q):
        q = (q or "").strip()
        if HEIGHT.fullmatch(q):
            return f"/block/{int(q)}"
        if ADDRESS.fullmatch(q):
            return "/address/" + urllib.parse.quote(q, safe=":")
        if HEX64.fullmatch(q):
            db = self.db()
            ql = q.lower()
            if db.execute("SELECT 1 FROM blocks WHERE hash=?", (ql,)).fetchone():
                return f"/block/{ql}"
            if (db.execute("SELECT 1 FROM txs WHERE idem=? OR txid=?", (ql, ql)).fetchone()
                    or db.execute("SELECT 1 FROM outputs WHERE outpoint=?", (ql,)).fetchone()):
                return f"/tx/{ql}"
            return f"/tx/{ql}"  # maybe in the txpool
        return None

    # ---------------------------------------------------------------- html
    def page(self, title, body):
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="referrer" content="no-referrer">
<title>{e(title)} · SMIB Explorer</title><style>{CSS}</style></head><body>
<header><div class="wrap"><a class="brand" href="/"><span>SMIB</span> Explorer</a>
<form action="/search" method="get" role="search"><input type="search" name="q" placeholder="Block height or hash, transaction, address" aria-label="Search">
<button type="submit">Search</button></form></div></header>
<main><div class="wrap">{body}</div></main>
<footer><div class="wrap">SMIB {e(self.network)} · data from a SMIB full node · <a href="https://smibcoin.com">smibcoin.com</a></div></footer>
</body></html>"""

    def html_home(self):
        s = self.stats()
        db = self.db()
        blocks = db.execute("SELECT * FROM blocks ORDER BY height DESC LIMIT 20").fetchall()
        behind = ""
        if s["node_height"] is not None and s["indexed_height"] is not None and s["node_height"] > s["indexed_height"]:
            behind = f'<p class="note">Indexing: {s["indexed_height"]:,} of {s["node_height"]:,} blocks so far.</p>'
        if not s["node_ok"]:
            behind += '<p class="note">The node is not answering right now; showing indexed data.</p>'
        stat = lambda k, v: f'<div class="stat"><div class="k">{k}</div><div class="v">{v}</div></div>'
        cards = "".join([
            stat("Height", f'{s["indexed_height"]:,}' if s["indexed_height"] is not None else "–"),
            stat("Difficulty", fmt_diff(s["difficulty"])),
            stat("Hashrate (est.)", fmt_rate(s.get("hashrate")) if s.get("hashrate") is not None else "–"),
            stat("Supply", fmt_smib(s["supply_sat"]) + " SMIB" if s.get("supply_sat") is not None else "–"),
            stat("Unconfirmed txs", s.get("txpool", "–")),
            stat("Last block", ago(s["tip_time"]) or "–"),
        ])
        hv = s.get("halving")
        halving = ""
        if hv:
            when = f'in about {fmt_span(hv["eta"] - time.time())}, around {time.strftime("%Y-%m-%d", time.gmtime(hv["eta"]))}' if hv["eta"] else ""
            basis = (f'average block time {hv["avg_block_time"] / 60:.1f} min over the last {hv["avg_window"]:,} blocks'
                     if hv["avg_measured"] else "assuming 2-minute blocks")
            halving = (f'<h2>Next halving</h2><p class="note">Block {link_block(hv["height"])}: <strong>{hv["blocks_left"]:,}</strong> blocks to go, '
                       f'{e(when)} ({e(basis)}). Block reward then: {fmt_smib(hv["reward_now_sat"])} → '
                       f'{fmt_smib(hv["reward_after_sat"])} SMIB.</p>')
        rows = "".join(
            f'<tr><td>{link_block(b["height"])}</td><td class="mono hide-sm"><a href="/block/{e(b["hash"])}">{e(b["hash"][:20])}…</a></td>'
            f'<td>{e(ago(b["time"]))}</td><td class="num">{b["txcount"]}</td><td class="num">{fmt_smib(b["reward"])}</td>'
            f'<td class="num hide-sm">{b["size"]:,} B</td></tr>' for b in blocks)
        body = (f'<h1>SMIB {e(self.network)}</h1>{behind}<div class="stats">{cards}</div>{halving}<h2>Latest blocks</h2>'
                f'<div class="scroll"><table><tr><th>Height</th><th class="hide-sm">Hash</th><th>Age</th><th class="num">Txs</th>'
                f'<th class="num">Reward (SMIB)</th><th class="num hide-sm">Size</th></tr>{rows}</table></div>')
        return self.page("Home", body)

    def html_block(self, d):
        b = d["block"]
        nav = []
        if b["height"] > 0:
            nav.append(f'<a href="/block/{b["height"] - 1}">← Block {b["height"] - 1:,}</a>')
        if d["has_next"]:
            nav.append(f'<a href="/block/{b["height"] + 1}">Block {b["height"] + 1:,} →</a>')
        kv = [("Hash", f'<span class="mono">{e(b["hash"])}</span>'), ("Time", f'{e(utc(b["time"]))} <span class="muted">({e(ago(b["time"]))})</span>'),
              ("Transactions", b["txcount"]), ("Size", f'{b["size"]:,} bytes'), ("Difficulty", fmt_diff(b["difficulty"])),
              ("Bits", f'<span class="mono">{e(b["bits"] or "")}</span>'), ("Block reward", f'{fmt_smib(b["reward"])} SMIB'),
              ("Fees", f'{fmt_smib(b["fees"])} SMIB')]
        rows = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in kv)
        txrows = "".join(
            f'<tr><td>{link_tx(t["idem"], short=False)}{" <span class=tag>coinbase</span>" if t["coinbase"] else ""}</td>'
            f'<td class="num">{fmt_smib(t["sends"])}</td><td class="num">{fmt_smib(t["fee"])}</td></tr>' for t in d["txs"])
        body = (f'<h1>Block {b["height"]:,}</h1><div class="scroll"><table class="kv">{rows}</table></div>'
                f'<div class="pager">{" ".join(nav)}</div><h2>Transactions</h2><div class="scroll"><table>'
                f'<tr><th>Transaction</th><th class="num">Output total (SMIB)</th><th class="num">Fee</th></tr>{txrows}</table></div>')
        return self.page(f"Block {b['height']}", body)

    def html_tx(self, t):
        status = (f'{link_block(t["height"])} · {t["confirmations"]:,} confirmation{"s" if t["confirmations"] != 1 else ""}'
                  if t["confirmed"] else '<span class="tag">unconfirmed</span>')
        kv = [("Transaction (idem)", f'<span class="mono">{e(t["txidem"] or "")}</span>'),
              ("Txid", f'<span class="mono">{e(t["txid"] or "")}</span>'), ("Block", status)]
        if t["time"]:
            kv.append(("Time", f'{e(utc(t["time"]))} <span class="muted">({e(ago(t["time"]))})</span>'))
        kv += [("Size", f'{t["size"]:,} bytes' if t["size"] else "–"),
               ("Fee", "– (new coins)" if t["coinbase"] else f'{fmt_smib(t["fee"])} SMIB')]
        rows = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in kv)
        if t["coinbase"]:
            ins = '<tr><td colspan="2" class="muted">Newly mined coins (block reward)</td></tr>'
        else:
            ins = "".join(
                f'<tr><td>{link_addr(i["address"])}<br><span class="muted">from </span>'
                f'{link_tx(i["from_tx"]) if i["from_tx"] else e(i["outpoint"] or "")}</td><td class="num">{fmt_smib(i["value"])}</td></tr>'
                for i in t["inputs"])
        outs = []
        for o in t["outputs"]:
            if o["address"]:
                who = link_addr(o["address"])
            elif o["type"] == "nulldata":
                who = f'<span class="tag">data</span> <span class="mono muted">{e(o["asm"][:200])}</span>'
            else:
                who = f'<span class="tag">{e(o["type"] or "script")}</span> <span class="mono muted">{e(o["asm"][:200])}</span>'
            if o["group"]:
                who += ' <span class="tag">token</span>'
            spent = (f'<br><span class="muted">spent in </span>{link_tx(o["spent_by"])}' if o["spent_by"]
                     else ('<br><span class="muted">unspent</span>' if o["address"] else ""))
            outs.append(f'<tr><td>{who}{spent}</td><td class="num">{fmt_smib(o["value"])}</td></tr>')
        body = (f'<h1>Transaction</h1><div class="scroll"><table class="kv">{rows}</table></div>'
                f'<h2>From</h2><div class="scroll"><table><tr><th>Address</th><th class="num">SMIB</th></tr>{ins}</table></div>'
                f'<h2>To</h2><div class="scroll"><table><tr><th>Address</th><th class="num">SMIB</th></tr>{"".join(outs)}</table></div>')
        return self.page("Transaction", body)

    def html_address(self, a):
        kv = [("Address", f'<span class="mono">{e(a["address"])}</span>'), ("Balance", f'<strong>{fmt_smib(a["balance"])} SMIB</strong>'),
              ("Total received", f'{fmt_smib(a["received"])} SMIB'), ("Transactions", f'{a["tx_count"]:,}'),
              ("Unspent outputs", f'{a["utxos"]:,}')]
        rows = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in kv)
        txrows = "".join(
            f'<tr><td>{link_tx(t["idem"])}</td><td>{link_block(t["height"])}</td><td>{e(ago(t["time"]))}</td>'
            f'<td class="num {"pos" if t["delta"] >= 0 else "neg"}">{"+" if t["delta"] >= 0 else ""}{fmt_smib(t["delta"])}</td></tr>'
            for t in a["txs"])
        q = urllib.parse.quote(a["address"], safe=":")
        nav = []
        if a["page"] > 0:
            nav.append(f'<a href="/address/{e(q)}?page={a["page"] - 1}">← Newer</a>')
        if (a["page"] + 1) * a["per_page"] < a["tx_count"]:
            nav.append(f'<a href="/address/{e(q)}?page={a["page"] + 1}">Older →</a>')
        body = (f'<h1>Address</h1><div class="scroll"><table class="kv">{rows}</table></div><h2>Transactions</h2>'
                f'<div class="scroll"><table><tr><th>Transaction</th><th>Block</th><th>Age</th><th class="num">Change (SMIB)</th></tr>'
                f'{txrows or "<tr><td colspan=4 class=muted>No confirmed transactions.</td></tr>"}</table></div>'
                f'<div class="pager">{" ".join(nav)}</div>'
                f'<p class="muted">Confirmed transactions only. Balances include coins that are not yet mature.</p>')
        return self.page("Address", body)

    def html_not_found(self, what):
        return self.page("Not found", f'<h1>Not found</h1><p class="note">Nothing found for <span class="mono">{e(what[:200])}</span>. '
                                      f'Try a block height or hash, a transaction id or a SMIB address.</p>')


def make_handler(ex):
    class Handler(BaseHTTPRequestHandler):
        server_version = "SMIBExplorer"
        sys_version = ""
        timeout = 15  # seconds per socket operation: slow or idle clients are dropped

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def send_json(self, obj, code=200):
            self.send(code, json.dumps(obj, default=str, indent=1), "application/json")

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            api = self.path.startswith("/api/")
            try:
                self.route()
            except Busy:
                if api:
                    return self.send_json({"error": "busy, try again"}, 503)
                self.send(503, ex.page("Busy", '<h1>Busy</h1><p class="note">Too many requests right now. '
                                                'Please try again in a moment.</p>'), extra={"Retry-After": "10"})
            except Exception:  # details go to the log only (they can contain paths and internals)
                log.exception("error serving %s", self.path[:200])
                if api:
                    return self.send_json({"error": "internal error"}, 500)
                self.send(500, ex.page("Error", '<h1>Something went wrong</h1><p class="note">'
                                                'Please try again in a moment.</p>'))

        def route(self):
            u = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(u.path)
            qs = urllib.parse.parse_qs(u.query)
            parts = [p for p in path.split("/") if p]
            api = parts[:1] == ["api"]
            if api:
                parts = parts[1:]
            if not parts:
                return self.send_json(ex.stats()) if api else self.send(200, ex.html_home())
            kind, arg = parts[0], "/".join(parts[1:])
            if kind == "stats" and api:
                return self.send_json(ex.stats())
            if kind == "search" and not api:
                to = ex.search(qs.get("q", [""])[0])
                if to:
                    return self.send(302, "", extra={"Location": to})
                return self.send(404, ex.html_not_found(qs.get("q", [""])[0]))
            if kind == "block":
                d = ex.block(arg)
                if d:
                    return self.send_json(d) if api else self.send(200, ex.html_block(d))
            elif kind == "tx":
                d = ex.tx(arg)
                if d:
                    return self.send_json(d) if api else self.send(200, ex.html_tx(d))
            elif kind == "address":
                p = qs.get("page", ["0"])[0]
                page = min(int(p), MAX_PAGE) if HEIGHT.fullmatch(p) else 0
                d = ex.address(arg, page)
                if d:
                    return self.send_json(d) if api else self.send(200, ex.html_address(d))
            if api:
                return self.send_json({"error": "not found"}, 404)
            return self.send(404, ex.html_not_found(arg or path))

    return Handler


class Server(ThreadingHTTPServer):
    """ThreadingHTTPServer with a cap on requests handled at once (one thread each): extra connections are
    closed straight away instead of piling up threads."""
    daemon_threads = True

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.slots = threading.BoundedSemaphore(MAX_REQUESTS)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def main():
    p = argparse.ArgumentParser(description="SMIB block explorer")
    p.add_argument("--network", choices=NETWORKS, default="mainnet")
    p.add_argument("--rpc-url", help="smibd RPC URL (default: 127.0.0.1 and the network's RPC port)")
    p.add_argument("--datadir", help="node data dir holding .cookie (default: the network's)")
    p.add_argument("--rpc-user")
    p.add_argument("--rpc-password")
    p.add_argument("--db", help="index database (default ~/.smib/explorer-<network>.db)")
    p.add_argument("--listen", default="127.0.0.1", help="address to serve on (default 127.0.0.1 only)")
    p.add_argument("--port", type=int, default=7352)
    p.add_argument("--poll", type=float, default=5, help="seconds between checks for new blocks")
    p.add_argument("--debug", action="store_true")
    a = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.debug else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    port, datadir, _ = NETWORKS[a.network]
    datadir = os.path.expanduser(a.datadir or datadir)
    sub = {"testnet": "testnet", "regtest": "regtest"}.get(a.network)
    if sub and not os.path.exists(os.path.join(datadir, ".cookie")) and os.path.exists(os.path.join(datadir, sub)):
        datadir = os.path.join(datadir, sub)  # given the node's -datadir: its cookie is in the network subfolder
    node = Node(a.rpc_url or f"http://127.0.0.1:{port}", os.path.join(datadir, ".cookie"), a.rpc_user, a.rpc_password)
    db_path = os.path.expanduser(a.db or f"~/.smib/explorer-{a.network}.db")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    indexer = Indexer(node, db_path)
    threading.Thread(target=indexer.run_forever, args=(a.poll,), daemon=True).start()
    ex = Explorer(node, db_path, indexer, a.network)
    srv = Server((a.listen, a.port), make_handler(ex))
    log.info("SMIB explorer (%s) on http://%s:%d/  index: %s", a.network, a.listen, a.port, db_path)
    srv.serve_forever()


if __name__ == "__main__":
    main()
