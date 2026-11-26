#!/usr/bin/env python3
"""
SMIB Echelon stratum bridge (solo mining, for private testnets).

Lets NexaPow stratum miners (ASICs such as the "Matches"/Matchbox, or GPU
miners that speak Nexa's Echelon protocol) mine directly against a local SMIB
node, without pool software.

    miner  --(Echelon/stratum, TCP)-->  this bridge  --(JSON-RPC)-->  nexad

How it works
  * Work:   nexad RPC getminingcandidate -> {id, headerCommitment, nBits}
            -> mining.notify [job_id, headerCommitment, nBits, time, "true"]
  * Submit: mining.submit [user, job_id, nonce(16 bytes hex), time]
            -> nexad RPC submitminingsolution {"id": cand_id, "nonce": nonce}
            The node checks the proof of work itself. The bridge never decides
            what a valid block is.
  * Byte order (verified on real shares from an IniMiner/Matches ASIC with a
    Python NexaPow that reproduces the spec test vector): the miner hashes
    the notify commitment hex byte-for-byte, so the bridge sends the node's
    headerCommitment byte-REVERSED (nexad prints uint256 reversed). The nonce
    hex from mining.submit goes to submitminingsolution unchanged.
  * Wire details learned from nexapool.io (what IniMiner firmware expects):
    notify "clean" is a JSON boolean (not the string "true"); messages carry
    "jsonrpc": "2.0"; difficulty units match nexad's getblockchaininfo
    "difficulty" (Bitcoin-style, diff 1 ~ 2^32 hashes).
  * Solo mode (default): share difficulty is never below the current block
    difficulty, so every share is a real block candidate. (nexad discards a
    candidate after ANY submission, so easier shares would cause constant job
    churn and stale shares, losing blocks.) --pool-mode turns this off.
  * Share difficulty: the Echelon spec does not define the units, so the bridge
    adjusts it ("vardiff") until each miner submits about once every
    --share-interval seconds. On a young chain (block difficulty below the share
    difficulty) every share is a block, so this also caps the block rate.
  * nexad discards a candidate after any submission, so the bridge fetches new
    work right after every submit.

Python 3.8+ standard library only. Not for production pools: no share
accounting, no payouts, and it trusts the local network.
"""
import argparse
import asyncio
import base64
import json
import logging
import os
import time
import urllib.request

log = logging.getLogger("bridge")

DIFF1_TARGET = 0xFFFF * 2**208  # Bitcoin-style difficulty-1 target; matches nexad's "difficulty"


def bits_to_difficulty(bits):
    size, mant = bits >> 24, bits & 0x7FFFFF
    target = mant >> (8 * (3 - size)) if size <= 3 else mant << (8 * (size - 3))
    return DIFF1_TARGET / target if target else float("inf")


class Node:
    """Minimal JSON-RPC client for nexad (cookie or user/password auth)."""

    def __init__(self, url, cookie_file=None, user=None, password=None):
        self.url = url
        self.cookie_file = cookie_file
        self.user, self.password = user, password
        self._id = 0

    def _auth(self):
        if self.user is not None:
            cred = f"{self.user}:{self.password}"
        else:
            with open(self.cookie_file) as f:  # re-read: the cookie changes when nexad restarts
                cred = f.read().strip()
        return "Basic " + base64.b64encode(cred.encode()).decode()

    def call(self, method, params=None):
        self._id += 1
        body = json.dumps({"jsonrpc": "1.0", "id": self._id, "method": method, "params": params or []}).encode()
        req = urllib.request.Request(self.url, data=body, headers={
            "Content-Type": "application/json", "Authorization": self._auth()})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                resp = json.loads(r.read())
        except urllib.error.HTTPError as e:  # nexad returns HTTP 500 with a JSON error body
            resp = json.loads(e.read())
        if resp.get("error"):
            raise RuntimeError(f"{method}: {resp['error']}")
        return resp["result"]


class Bridge:
    def __init__(self, node, args):
        self.node = node
        self.args = args
        self.clients = set()
        self.jobs = {}            # job_id -> node candidate id
        self.job = None           # current notify params
        self.commitment = None
        self.job_counter = 0
        self.extranonce_counter = 0
        self.refresh_event = asyncio.Event()
        self.block_diff = 0.0      # difficulty of the current job's nBits (same units as share difficulty)
        self.stats = {"shares": 0, "blocks": 0, "rejected": 0, "stale": 0}

    # ---------- node side ----------
    async def rpc(self, method, params=None):
        return await asyncio.to_thread(self.node.call, method, params)

    async def refresh_job(self, force=False):
        params = [None, self.args.address] if self.args.address else []
        try:
            cand = await self.rpc("getminingcandidate", params)
        except Exception as e:
            log.warning("getminingcandidate failed: %s", e)
            return
        if not force and cand["headerCommitment"] == self.commitment:
            return
        self.commitment = cand["headerCommitment"]
        self.block_diff = bits_to_difficulty(int(cand["nBits"], 16))
        self.job_counter += 1
        job_id = f"{self.job_counter:x}"
        self.jobs[job_id] = cand["id"]
        if len(self.jobs) > 64:  # forget very old jobs
            for k in list(self.jobs)[:-64]:
                del self.jobs[k]
        now_hex = f"{int(time.time()):016x}"
        # Miners hash the commitment hex byte-for-byte as sent, so send the node's internal byte order:
        # nexad prints uint256 reversed (GetHex), hence reverse it here. (Verified on real IniMiner shares.)
        commitment_wire = bytes.fromhex(cand["headerCommitment"])[::-1].hex()
        # "clean" must be a JSON boolean: IniMiner (Matches/Matchbox) firmware ignores jobs with the string "true"
        self.job = [job_id, commitment_wire, cand["nBits"], now_hex, True]
        log.info("new job %s  nBits=%s  candidate=%s", job_id, cand["nBits"], cand["id"])
        for c in list(self.clients):
            c.notify_job(self.job)

    async def work_loop(self):
        while True:
            await self.refresh_job()
            try:
                await asyncio.wait_for(self.refresh_event.wait(), timeout=self.args.poll)
            except asyncio.TimeoutError:
                pass
            self.refresh_event.clear()

    async def submit(self, client, job_id, nonce_hex):
        self.stats["shares"] += 1
        cand_id = self.jobs.get(job_id)
        if cand_id is None:
            self.stats["stale"] += 1
            log.info("share from %s for unknown/old job %s (stale)", client.name, job_id)
            return False, [21, "Job not found", None]
        try:
            res = await self.rpc("submitminingsolution", [{"id": cand_id, "nonce": nonce_hex}])
        except Exception as e:
            res = f"rpc error: {e}"
        # The node dropped this candidate: hand out fresh work straight away
        self.jobs.pop(job_id, None)
        self.refresh_event.set()
        if res is None or (isinstance(res, dict) and not res.get("result")):
            self.stats["blocks"] += 1
            height = ""
            try:
                height = await self.rpc("getblockcount")
            except Exception:
                pass
            log.info("*** BLOCK ACCEPTED *** from %s  height=%s  nonce=%s  (total blocks %d)",
                     client.name, height, nonce_hex, self.stats["blocks"])
            return True, None
        if isinstance(res, str) and "stale" in res:
            self.stats["stale"] += 1
        else:
            self.stats["rejected"] += 1
        log.info("share from %s not a block: %s", client.name, res)
        # Below block difficulty is normal once the chain's difficulty passes the share difficulty
        return True, None

    def new_extranonce(self):
        self.extranonce_counter += 1
        return f"{self.extranonce_counter:016x}"

    async def stats_loop(self):
        while True:
            await asyncio.sleep(60)
            try:
                info = await self.rpc("getblockchaininfo")
                h, diff = info.get("blocks"), info.get("difficulty")
            except Exception:
                h = diff = "?"
            log.info("STATS miners=%d shares=%d blocks=%d rejected=%d stale=%d | chain height=%s difficulty=%s",
                     len(self.clients), self.stats["shares"], self.stats["blocks"], self.stats["rejected"],
                     self.stats["stale"], h, diff)


class Client:
    def __init__(self, bridge, reader, writer):
        self.bridge = bridge
        self.reader, self.writer = reader, writer
        peer = writer.get_extra_info("peername")
        self.name = f"{peer[0]}:{peer[1]}" if peer else "?"
        self.extranonce = bridge.new_extranonce()
        self.difficulty = bridge.args.start_diff   # vardiff's own value
        self.sent_diff = None                       # what the miner was last told
        self.window_start = time.time()
        self.window_shares = 0
        self.subscribed = False

    def send(self, obj):
        obj = dict(obj, jsonrpc="2.0")  # nexapool.io includes this; harmless for other miners
        line = json.dumps(obj) + "\n"
        log.debug("-> %s %s", self.name, line.strip())
        self.writer.write(line.encode())

    def effective_diff(self):
        # Solo mode: never ask for shares easier than a block. Every share is then a real block
        # candidate, so nexad never discards work for a non-block share (no job churn, no stale shares).
        # vardiff still acts as a floor that throttles a chain sitting at a tiny difficulty.
        if self.bridge.args.pool_mode:
            return self.difficulty
        return max(self.difficulty, self.bridge.block_diff)

    def push_diff(self):
        eff = self.effective_diff()
        if self.sent_diff is None or abs(eff - self.sent_diff) > 1e-12 * max(eff, 1):
            self.sent_diff = eff
            self.send({"id": None, "method": "mining.set_difficulty", "params": [eff]})

    def notify_job(self, job):
        if self.subscribed:
            self.push_diff()
            self.send({"id": None, "method": "mining.notify", "params": job})

    def set_difficulty(self, d):
        self.difficulty = d
        self.push_diff()

    def vardiff(self):
        """Every --retarget seconds, scale share difficulty toward one share per --share-interval seconds."""
        a = self.bridge.args
        elapsed = time.time() - self.window_start
        if elapsed < a.retarget:
            return
        rate = self.window_shares / elapsed
        want = 1.0 / a.share_interval
        factor = 0.25 if rate == 0 else max(0.25, min(4.0, rate / want))
        if not (0.8 < factor < 1.25):
            new = max(a.min_diff, self.difficulty * factor)
            before = self.sent_diff
            self.set_difficulty(new)
            if self.sent_diff != before:  # only disturb the miner if its share difficulty really changed
                log.info("vardiff %s: %.2f shares/min -> share difficulty %.6g", self.name, rate * 60, self.sent_diff)
                if self.bridge.job:
                    self.notify_job(self.bridge.job)
        self.window_start, self.window_shares = time.time(), 0

    async def handle(self, msg):
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or []
        if method == "mining.subscribe":
            self.subscribed = True
            log.info("%s subscribed (agent %s), extranonce %s", self.name, params[0] if params else "?", self.extranonce)
            self.send({"id": mid, "result": [[["mining.set_difficulty", self.effective_diff()], ["mining.notify", self.extranonce]],
                                             self.extranonce, 8], "error": None})
            self.push_diff()
            if self.bridge.job:
                self.notify_job(self.bridge.job)
        elif method == "mining.authorize":
            log.info("%s authorized as %s", self.name, params[0] if params else "?")
            self.send({"id": mid, "result": True, "error": None})
        elif method in ("mining.extranonce.subscribe", "mining.configure"):
            self.send({"id": mid, "result": True, "error": None})
        elif method == "mining.suggest_difficulty":
            self.send({"id": mid, "result": True, "error": None})
        elif method == "mining.submit":
            log.info("submit from %s: %s", self.name, params)
            if len(params) >= 3 and len(str(params[2])) == 32:
                nonce = str(params[2]).lower()
            elif len(params) >= 5:  # classic stratum layout: extranonce2, ntime, nonce
                nonce = (self.extranonce + str(params[2]) + str(params[4])).lower()
                log.info("classic-stratum style submit; built nonce %s", nonce)
            else:
                self.send({"id": mid, "result": None, "error": [20, "Malformed submit", None]})
                return
            if not nonce.startswith(self.extranonce):
                log.info("note: nonce does not start with this miner's extranonce %s", self.extranonce)
            self.window_shares += 1
            ok, err = await self.bridge.submit(self, str(params[1]), nonce)
            self.send({"id": mid, "result": ok if err is None else None, "error": err})
            self.vardiff()
        else:
            log.info("%s sent unhandled method %s %s", self.name, method, params)
            if mid is not None:
                self.send({"id": mid, "result": None, "error": [20, f"Unsupported method {method}", None]})

    async def vardiff_timer(self):
        """Run vardiff even when the miner sends nothing (e.g. share difficulty set too high)."""
        while True:
            await asyncio.sleep(self.bridge.args.retarget)
            self.vardiff()
            try:
                await self.writer.drain()
            except (ConnectionResetError, BrokenPipeError):
                return

    async def run(self):
        log.info("miner connected: %s", self.name)
        self.bridge.clients.add(self)
        timer = asyncio.create_task(self.vardiff_timer())
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                log.debug("<- %s %s", self.name, line.decode(errors="replace").strip())
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    log.info("%s sent non-JSON: %r", self.name, line[:200])
                    continue
                await self.handle(msg)
                await self.writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            timer.cancel()
            self.bridge.clients.discard(self)
            log.info("miner disconnected: %s", self.name)
            self.writer.close()


async def main():
    p = argparse.ArgumentParser(description="SMIB Echelon stratum bridge (solo, testnet)")
    p.add_argument("--listen", default="0.0.0.0", help="address to listen on (default 0.0.0.0)")
    p.add_argument("--port", type=int, default=7350, help="stratum port (default 7350)")
    p.add_argument("--rpc-url", default="http://127.0.0.1:7329", help="nexad RPC URL (SMIB testnet: 7329)")
    p.add_argument("--datadir", default=os.path.expanduser("~/.smib/testnet"),
                   help="node data dir holding .cookie (default ~/.smib/testnet)")
    p.add_argument("--rpc-user"), p.add_argument("--rpc-password")
    p.add_argument("--address", help="pay block rewards here (default: node wallet)")
    # Units match the node's "difficulty" (diff 1 ~ 2^32 hashes). nexapool.io gives a ~1 GH/s Matchbox ~2.5.
    p.add_argument("--start-diff", type=float, default=2.5, help="initial share difficulty")
    p.add_argument("--min-diff", type=float, default=0.001)
    p.add_argument("--share-interval", type=float, default=10, help="target seconds between shares per miner")
    p.add_argument("--retarget", type=float, default=30, help="seconds between vardiff adjustments")
    p.add_argument("--poll", type=float, default=2, help="seconds between new-work checks")
    p.add_argument("--pool-mode", action="store_true",
                   help="let share difficulty go below block difficulty (vardiff only). Default is solo mode: "
                        "share difficulty >= block difficulty, so every share is a block candidate")
    p.add_argument("--debug", action="store_true", help="log every stratum message")
    args = p.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    node = Node(args.rpc_url, os.path.join(args.datadir, ".cookie"), args.rpc_user, args.rpc_password)
    info = await asyncio.to_thread(node.call, "getblockchaininfo")
    log.info("connected to node: chain=%s height=%s", info.get("chain"), info.get("blocks"))

    bridge = Bridge(node, args)
    server = await asyncio.start_server(lambda r, w: Client(bridge, r, w).run(), args.listen, args.port)
    log.info("Echelon stratum listening on %s:%d", args.listen, args.port)
    asyncio.create_task(bridge.work_loop())
    asyncio.create_task(bridge.stats_loop())
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
