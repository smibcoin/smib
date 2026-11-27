#!/usr/bin/env python3
"""
SMIB Echelon stratum pool server (share-verifying; for testnets and as the base of the SMIB pool).

Lets NexaPow stratum miners (ASICs such as the "Matches"/Matchbox, or GPU miners that speak Nexa's
Echelon protocol) mine against a SMIB node:

    miner  --(Echelon/stratum, TCP)-->  this pool  --(JSON-RPC)-->  smibd

How it works
  * Work:   smibd RPC getminingcandidate -> {id, headerCommitment, nBits}
            -> mining.notify [job_id, headerCommitment (byte-reversed), nBits, time, true]
  * Shares: mining.submit [worker, job_id, nonce(16 bytes hex), time]
            The pool checks the NexaPow itself (nexapow.py) against the miner's share target.
            Only shares that also meet the block target go to smibd (submitminingsolution).
            smibd discards a candidate after ANY submission, so checking locally is what allows
            low share difficulty: jobs stay valid until the chain tip changes.
  * Wire details (verified on an IniMiner/Matches ASIC and against nexapool.io):
      - notify "clean" is a JSON boolean (IniMiner ignores the string "true");
      - the miner hashes the commitment hex byte-for-byte, so we send smibd's headerCommitment reversed;
      - the submitted nonce hex goes to submitminingsolution unchanged;
      - messages carry "jsonrpc": "2.0"; difficulty units match smibd's "difficulty" (diff 1 ~ 2^32 hashes).
  * Share difficulty: vardiff, aiming at one share per --share-interval seconds per miner.
  * Accounting: every accepted share is appended to --share-log as one JSON line
    {"t", "worker", "diff", "achieved", "height", "job", "block"} for a later payout step.
    No payouts yet: block rewards go to the node's wallet (or --address).

Python 3.9+ standard library only.
"""
import argparse
import asyncio
import base64
import json
import logging
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nexapow  # noqa: E402
import stats_page  # noqa: E402

log = logging.getLogger("pool")

# Jobs kept valid for the current chain tip. Must stay below smibd's mining.maxCandidates (default 10,
# DEFAULT_MAX_MINING_CANDIDATES in src/policy/policy.h): smibd forgets older candidates, and a block found on
# a forgotten candidate is refused ("id not found (stale candidate)").
JOBS_PER_TIP = 8
VARDIFF_MIN_SHARES = 8  # shares needed before vardiff judges a miner's rate (unless 4 retarget periods pass)


def bits_to_difficulty(bits):
    t = nexapow.bits_to_target(bits)
    return nexapow.DIFF1_TARGET / t if t else float("inf")


class Node:
    """Minimal JSON-RPC client for smibd (cookie or user/password auth)."""

    def __init__(self, url, cookie_file=None, user=None, password=None):
        self.url = url
        self.cookie_file = cookie_file
        self.user, self.password = user, password
        self._id = 0

    def _auth(self):
        if self.user is not None:
            cred = f"{self.user}:{self.password}"
        else:
            with open(self.cookie_file) as f:  # re-read: the cookie changes when smibd restarts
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
        except urllib.error.HTTPError as e:  # smibd returns HTTP 500 with a JSON error body
            resp = json.loads(e.read())
        if resp.get("error"):
            raise RuntimeError(f"{method}: {resp['error']}")
        return resp["result"]


class Job:
    __slots__ = ("job_id", "cand_id", "commitment", "nbits", "block_target", "height", "tip", "nonces", "notify")

    def __init__(self, job_id, cand, height, tip):
        self.job_id = job_id
        self.cand_id = cand["id"]
        self.commitment = bytes.fromhex(cand["headerCommitment"])[::-1]  # internal byte order
        self.nbits = int(cand["nBits"], 16)
        self.block_target = nexapow.bits_to_target(self.nbits)
        self.height = height  # height of the block this job would create
        self.tip = tip
        self.nonces = set()  # for duplicate detection
        # Miners hash the commitment hex byte-for-byte as sent, so send the internal byte order.
        # "clean" must be a JSON boolean: IniMiner firmware ignores jobs with the string "true".
        self.notify = [job_id, self.commitment.hex(), cand["nBits"], f"{int(time.time()):016x}", True]


class Pool:
    def __init__(self, node, args):
        self.node = node
        self.args = args
        self.clients = set()
        self.jobs = {}  # job_id -> Job (only jobs for the current tip)
        self.current = None  # newest Job
        self.current_time = 0.0  # when self.current was made
        self.tip = None
        self.job_counter = 0
        self.extranonce_counter = 0
        self.refresh_event = asyncio.Event()
        self.block_diff = 0.0
        self.stats = {"shares": 0, "blocks": 0, "low": 0, "stale": 0, "dup": 0, "node_rejected": 0}
        self.work = {}  # worker -> credited difficulty since the last STATS line
        self.stats_page = stats_page.Stats(args.share_log)  # read the log before appending to it
        self.chain_info = None  # latest getblockchaininfo, for the stats page
        self.args_spacing = 120  # SMIB block time target, seconds
        self.share_log = open(os.path.expanduser(args.share_log), "a", buffering=1)

    # ---------- node side ----------
    async def rpc(self, method, params=None):
        return await asyncio.to_thread(self.node.call, method, params)

    async def refresh_job(self, force=False):
        """Make a new job when the chain tip changed, or (same tip) when the current job is older than
        --job-refresh seconds and the node's template changed (new transactions, newer time).

        Every job goes out with clean = true, which makes miners drop their current work. smibd builds a
        new candidate every ~30 s (mining.minCandidateInterval) even without a new block; passing each one
        on made the Matchbox restart every 30 s (wire fact 8), so same-tip refreshes are rate-limited."""
        params = [None, self.args.address] if self.args.address else []
        try:
            tip = await self.rpc("getbestblockhash")
        except Exception as e:
            log.warning("node RPC failed: %s", e)
            return
        new_tip = tip != self.tip
        if not new_tip and not force and self.current is not None and \
                (self.args.job_refresh <= 0 or time.time() - self.current_time < self.args.job_refresh):
            return
        try:
            cand = await self.rpc("getminingcandidate", params)
            height = await self.rpc("getblockcount") + 1
        except Exception as e:
            log.warning("node RPC failed: %s", e)
            return
        if not new_tip and not force and self.current is not None and \
                bytes.fromhex(cand["headerCommitment"])[::-1] == self.current.commitment:
            self.current_time = time.time()  # nothing new; check again after another --job-refresh
            return
        if new_tip:
            if self.tip is not None:
                log.info("new chain tip %s (height %d): older jobs are now stale", tip[:16], height - 1)
            self.jobs.clear()
            self.tip = tip
            try:  # keep the stats page's chain height/difficulty current
                self.chain_info = await self.rpc("getblockchaininfo")
            except Exception:
                pass
        self.job_counter += 1
        job = Job(f"{self.job_counter:x}", cand, height, tip)
        self.jobs[job.job_id] = job
        while len(self.jobs) > JOBS_PER_TIP:
            del self.jobs[next(iter(self.jobs))]
        self.current = job
        self.current_time = time.time()
        self.block_diff = bits_to_difficulty(job.nbits)
        log.info("new job %s  height=%d  nBits=%s (difficulty %.4g)  candidate=%s  (%s)",
                 job.job_id, height, cand["nBits"], self.block_diff, job.cand_id,
                 "new tip" if new_tip else "template refresh")
        for c in list(self.clients):
            c.notify_job(job)

    async def work_loop(self):
        force = False
        while True:
            await self.refresh_job(force)
            try:
                await asyncio.wait_for(self.refresh_event.wait(), timeout=self.args.poll)
                force = True  # a block was submitted: smibd dropped that candidate, get new work now
            except asyncio.TimeoutError:
                force = False
            self.refresh_event.clear()

    async def submit(self, client, job_id, nonce_hex):
        """Returns the stratum error for this share, or None if accepted."""
        self.stats["shares"] += 1
        job = self.jobs.get(job_id)
        if job is None:
            self.stats["stale"] += 1
            client.rejected += 1
            self.stats_page.on_reject(client.worker)
            log.info("stale share from %s (job %s no longer current)", client.worker, job_id)
            return [21, "Job not found (stale)", None]
        if nonce_hex in job.nonces:
            self.stats["dup"] += 1
            client.rejected += 1
            self.stats_page.on_reject(client.worker)
            log.info("duplicate share from %s (job %s)", client.worker, job_id)
            return [22, "Duplicate share", None]
        job.nonces.add(nonce_hex)

        try:
            nonce = bytes.fromhex(nonce_hex)
        except ValueError:
            return [20, "Malformed nonce", None]
        powv = await asyncio.to_thread(nexapow.pow_value, job.commitment, nonce)

        # Accept against the easier of the miner's current and previous share difficulty, since a
        # difficulty change and a share for the old difficulty can cross on the wire.
        share_diff = client.credit_diff()
        share_target = nexapow.target_for_difficulty(share_diff)
        if powv is None or powv > share_target:
            self.stats["low"] += 1
            client.rejected += 1
            self.stats_page.on_reject(client.worker)
            achieved = nexapow.difficulty_of(powv) if powv else 0.0
            log.info("low-difficulty share from %s: %.4g < %.4g", client.worker, achieved, share_diff)
            return [23, "Low difficulty share", None]

        achieved = nexapow.difficulty_of(powv)
        is_block = powv <= job.block_target
        client.accepted += 1
        self.work[client.worker] = self.work.get(client.worker, 0.0) + share_diff
        self.share_log.write(json.dumps({
            "t": round(time.time(), 3), "worker": client.worker, "diff": share_diff,
            "achieved": float(f"{achieved:.6g}"), "height": job.height, "job": job_id, "block": is_block}) + "\n")
        self.stats_page.on_share(client.worker, share_diff, job.height, False, achieved)
        log.debug("share from %s: diff %.4g achieved %.4g", client.worker, share_diff, achieved)

        if is_block:
            try:
                res = await self.rpc("submitminingsolution", [{"id": job.cand_id, "nonce": nonce_hex}])
            except Exception as e:
                res = f"rpc error: {e}"
            # smibd drops a candidate after any submission: hand out fresh work straight away
            self.jobs.pop(job_id, None)
            self.refresh_event.set()
            if res is None or (isinstance(res, dict) and not res.get("result")):
                self.stats["blocks"] += 1
                self.stats_page.blocks.append({"height": job.height, "worker": client.worker, "t": time.time(),
                                               "achieved": achieved})
                log.info("*** BLOCK ACCEPTED *** height=%d from %s  achieved difficulty %.4g (block %.4g)  nonce=%s",
                         job.height, client.worker, achieved, self.block_diff, nonce_hex)
            else:
                # The pool's own check said "block", so a node rejection means a bug, a race with another
                # block, or a candidate smibd already forgot (see JOBS_PER_TIP); log loudly. The miner still
                # gets credit for the share.
                self.stats["node_rejected"] += 1
                log.warning("node REJECTED a block that passed the pool's PoW check (job %s, candidate %s): %s",
                            job_id, job.cand_id, res)
        return None

    def new_extranonce(self):
        self.extranonce_counter += 1
        return f"{self.extranonce_counter:016x}"

    async def stats_loop(self):
        last = time.time()
        while True:
            await asyncio.sleep(60)
            now = time.time()
            span, last = now - last, now
            try:
                info = await self.rpc("getblockchaininfo")
                self.chain_info = info
                h, diff = info.get("blocks"), info.get("difficulty")
            except Exception:
                h = diff = "?"
            rates = ", ".join(f"{w} {d * 2**32 / span / 1e6:.0f} MH/s" for w, d in sorted(self.work.items()))
            self.work.clear()
            s = self.stats
            log.info("STATS miners=%d shares=%d blocks=%d low=%d stale=%d dup=%d node_rejected=%d | "
                     "chain height=%s difficulty=%s | last %.0fs: %s",
                     len(self.clients), s["shares"], s["blocks"], s["low"], s["stale"], s["dup"],
                     s["node_rejected"], h, diff, span, rates or "no shares")


class Client:
    def __init__(self, pool, reader, writer):
        self.pool = pool
        self.reader, self.writer = reader, writer
        peer = writer.get_extra_info("peername")
        self.name = f"{peer[0]}:{peer[1]}" if peer else "?"
        self.worker = self.name  # replaced by the authorize name
        self.extranonce = pool.new_extranonce()
        self.difficulty = pool.args.start_diff
        self.sent_diff = None  # what the miner was last told
        self.prev_diff = None  # the value before that (grace for in-flight shares)
        self.window_start = time.time()
        self.window_shares = 0
        self.subscribed = False
        self.accepted = self.rejected = 0

    def send(self, obj):
        obj = dict(obj, jsonrpc="2.0")  # nexapool.io includes this; harmless for other miners
        line = json.dumps(obj) + "\n"
        log.debug("-> %s %s", self.name, line.strip())
        self.writer.write(line.encode())

    def credit_diff(self):
        if self.prev_diff is None:
            return self.sent_diff
        return min(self.sent_diff, self.prev_diff)

    def push_diff(self):
        if self.sent_diff is None or abs(self.difficulty - self.sent_diff) > 1e-12 * max(self.difficulty, 1):
            self.prev_diff, self.sent_diff = self.sent_diff, self.difficulty
            self.send({"id": None, "method": "mining.set_difficulty", "params": [self.difficulty]})
            return True
        return False

    def notify_job(self, job):
        if self.subscribed:
            self.push_diff()
            self.send({"id": None, "method": "mining.notify", "params": job.notify})
            self.prev_diff = None  # shares from here on are for the current difficulty

    def vardiff(self):
        """Scale share difficulty toward one share per --share-interval seconds.

        Share counts are noisy (Poisson), and every change makes the miner restart its work, so: judge
        only after at least VARDIFF_MIN_SHARES shares or 4 retarget periods, change only when the rate
        is more than 2x off, and by at most 2x per step. (The first Matchbox test with a 30 s window
        and 4x steps swung 2.5 -> 1.67 -> 0.56 -> 2.22 -> 0.74 in two minutes.)"""
        a = self.pool.args
        elapsed = time.time() - self.window_start
        if elapsed < a.retarget or (self.window_shares < VARDIFF_MIN_SHARES and elapsed < 4 * a.retarget):
            return
        rate = self.window_shares / elapsed
        want = 1.0 / a.share_interval
        factor = 0.5 if rate == 0 else max(0.5, min(2.0, rate / want))
        if rate == 0 or not (0.5 <= rate / want <= 2.0):
            self.difficulty = max(a.min_diff, self.difficulty * factor)
            if self.push_diff():
                log.info("vardiff %s: %.2f shares/min -> share difficulty %.6g", self.worker, rate * 60, self.sent_diff)
                if self.pool.current:  # IniMiner applies a new difficulty with the next job
                    self.send({"id": None, "method": "mining.notify", "params": self.pool.current.notify})
        self.window_start, self.window_shares = time.time(), 0

    async def handle(self, msg):
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or []
        if method == "mining.subscribe":
            self.subscribed = True
            log.info("%s subscribed (agent %s), extranonce %s", self.name, params[0] if params else "?", self.extranonce)
            self.send({"id": mid, "result": [[["mining.set_difficulty", self.difficulty], ["mining.notify", self.extranonce]],
                                             self.extranonce, 8], "error": None})
            self.push_diff()
            if self.pool.current:
                self.notify_job(self.pool.current)
        elif method == "mining.authorize":
            self.worker = str(params[0]) if params else self.name
            log.info("%s authorized as %s", self.name, self.worker)
            self.send({"id": mid, "result": True, "error": None})
        elif method in ("mining.extranonce.subscribe", "mining.configure", "mining.suggest_difficulty"):
            self.send({"id": mid, "result": True, "error": None})
        elif method == "mining.submit":
            log.debug("submit from %s: %s", self.worker, params)
            if len(params) >= 3 and len(str(params[2])) == 32:
                nonce = str(params[2]).lower()
            elif len(params) >= 5:  # classic stratum layout: extranonce2, ntime, nonce
                nonce = (self.extranonce + str(params[2]) + str(params[4])).lower()
            else:
                self.send({"id": mid, "result": None, "error": [20, "Malformed submit", None]})
                return
            self.window_shares += 1
            err = await self.pool.submit(self, str(params[1]), nonce)
            self.send({"id": mid, "result": err is None, "error": err})
            self.vardiff()
        else:
            log.info("%s sent unhandled method %s %s", self.name, method, params)
            if mid is not None:
                self.send({"id": mid, "result": None, "error": [20, f"Unsupported method {method}", None]})

    async def vardiff_timer(self):
        """Run vardiff even when the miner sends nothing (share difficulty set too high)."""
        while True:
            await asyncio.sleep(self.pool.args.retarget)
            self.vardiff()
            try:
                await self.writer.drain()
            except (ConnectionResetError, BrokenPipeError):
                return

    async def run(self):
        log.info("miner connected: %s", self.name)
        self.pool.clients.add(self)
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
            self.pool.clients.discard(self)
            log.info("miner disconnected: %s (%s): %d accepted, %d rejected",
                     self.name, self.worker, self.accepted, self.rejected)
            self.writer.close()


async def main():
    p = argparse.ArgumentParser(description="SMIB Echelon stratum pool (share-verifying)")
    p.add_argument("--listen", default="0.0.0.0", help="address to listen on (default 0.0.0.0)")
    p.add_argument("--port", type=int, default=7350, help="stratum port (default 7350)")
    p.add_argument("--rpc-url", default="http://127.0.0.1:7329", help="smibd RPC URL (SMIB testnet: 7329)")
    p.add_argument("--datadir", default=os.path.expanduser("~/.smib/testnet"),
                   help="node data dir holding .cookie (default ~/.smib/testnet)")
    p.add_argument("--rpc-user"), p.add_argument("--rpc-password")
    p.add_argument("--address", help="pay block rewards here (default: node wallet)")
    # Units match the node's "difficulty" (diff 1 ~ 2^32 hashes). nexapool.io gives a ~1 GH/s Matchbox ~2.56.
    p.add_argument("--start-diff", type=float, default=2.5, help="initial share difficulty")
    p.add_argument("--min-diff", type=float, default=0.001)
    p.add_argument("--share-interval", type=float, default=10, help="target seconds between shares per miner")
    p.add_argument("--retarget", type=float, default=30, help="seconds between vardiff adjustments")
    p.add_argument("--poll", type=float, default=2, help="seconds between chain-tip checks")
    p.add_argument("--job-refresh", type=float, default=120,
                   help="with no new block, send a refreshed template (new transactions) at most this often, "
                        "in seconds; 0 = only on a new block (default 120)")
    p.add_argument("--share-log", default="~/smib-shares.jsonl", help="append accepted shares here (JSON lines)")
    p.add_argument("--stats-listen", default="127.0.0.1",
                   help="stats page address (default 127.0.0.1 = this machine only)")
    p.add_argument("--stats-port", type=int, default=7351, help="stats page port (default 7351; 0 = off)")
    p.add_argument("--payout-db", default="~/smib-pool.db", help="payouts.py database, read-only, for balances")
    p.add_argument("--fee-percent", type=float, default=2.0, help="pool fee shown on the stats page (default 2)")
    p.add_argument("--min-payout", type=float, default=1000, help="minimum payout shown on the stats page (SMIB)")
    p.add_argument("--debug", action="store_true", help="log every stratum message")
    args = p.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if not nexapow.self_test(verbose=False):
        sys.exit("nexapow self-test FAILED: refusing to start")
    node = Node(args.rpc_url, os.path.join(args.datadir, ".cookie"), args.rpc_user, args.rpc_password)
    info = await asyncio.to_thread(node.call, "getblockchaininfo")
    log.info("connected to node: chain=%s height=%s", info.get("chain"), info.get("blocks"))

    pool = Pool(node, args)
    pool.chain_info = info
    server = await asyncio.start_server(lambda r, w: Client(pool, r, w).run(), args.listen, args.port)
    log.info("Echelon stratum listening on %s:%d (share log %s)", args.listen, args.port, args.share_log)
    if args.stats_port:
        pool.stats_server = await stats_page.serve(pool, args.stats_listen, args.stats_port, log)
    asyncio.create_task(pool.work_loop())
    asyncio.create_task(pool.stats_loop())
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
