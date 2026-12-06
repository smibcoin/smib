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
  * GPU port (--gpu-port, off by default): same pool and payouts, but connections start at the low
    --gpu-start-diff so a GPU's first share comes quickly, and ASICs are turned away: by miner software
    name at subscribe (--gpu-block-agents), and by measured hashrate (over --gpu-max-mhs after
    --gpu-check-after seconds -> told to use the main port and disconnected). GPU miners such as lolMiner
    expect the commitment in smibd's display order, so the GPU port sends that (the ASIC port sends it reversed).
  * GPU miners on the main port: until a connection's first accepted share, a share that fails is checked again
    in the GPU byte order. If it passes there, the connection is switched to GPU-order jobs (that one share is
    still refused: it was hashed against the wrong header). So a GPU rig sent away from the GPU port by the
    hashrate limit can mine on the main port. ASIC shares pass the normal check and never reach this.
  * Accounting: every accepted share is appended to --share-log as one JSON line
    {"t", "worker", "diff", "achieved", "height", "job", "block"} for a later payout step.
    No payouts yet: block rewards go to the node's wallet (or --address).

Python 3.9+ standard library only.
"""
import argparse
import asyncio
import base64
import concurrent.futures
import json
import logging
import os
import re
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

# Untrusted-input rules (security review 2026-11-27).
WORKER_RE = re.compile(r"[A-Za-z0-9:._-]{1,128}")  # "<address>.<rig>"; shown on the stats page and in logs
NONCE_RE = re.compile(r"[0-9a-f]{32}")  # 16-byte nonce; bytes.fromhex() would skip whitespace, so match strictly
JOB_ID_RE = re.compile(r"[0-9a-f]{1,16}")

# GPU port: miner software names (the subscribe "agent") that belong to NexaPow ASICs. Matchbox and INIBOX
# firmware reports "IniMiner/v20.0.0". Case-insensitive regular expression; --gpu-block-agents replaces it.
DEFAULT_GPU_BLOCK_AGENTS = r"iniminer|inibox|matchbox|dragon ?ball"


def safe(text, limit=80):
    """Untrusted text for log lines: repr() escapes newlines/control characters; cut to a sane length."""
    return repr(str(text)[:limit])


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
    __slots__ = ("job_id", "cand_id", "commitment", "nbits", "block_target", "height", "tip", "nonces", "notify",
                 "notify_gpu")

    def __init__(self, job_id, cand, height, tip):
        self.job_id = job_id
        self.cand_id = cand["id"]
        self.commitment = bytes.fromhex(cand["headerCommitment"])[::-1]  # internal byte order
        self.nbits = int(cand["nBits"], 16)
        self.block_target = nexapow.bits_to_target(self.nbits)
        self.height = height  # height of the block this job would create
        self.tip = tip
        self.nonces = set()  # decoded 16-byte nonces already credited, for duplicate detection
        # Miners hash the commitment hex byte-for-byte as sent, so send the internal byte order.
        # "clean" must be a JSON boolean: IniMiner firmware ignores jobs with the string "true".
        self.notify = [job_id, self.commitment.hex(), cand["nBits"], f"{int(time.time()):016x}", True]
        # GPU miners (lolMiner, tested 2026-12-05) reverse the commitment hex before hashing, so the GPU port sends
        # smibd's display order. With the ASIC order every lolMiner share failed as "Low difficulty share".
        self.notify_gpu = [job_id, self.commitment[::-1].hex()] + self.notify[2:]


class Pool:
    def __init__(self, node, args):
        self.node = node
        self.args = args
        self.clients = set()
        self.jobs = {}  # job_id -> Job (only jobs for the current tip)
        # Jobs of the previous tip, kept for --stale-grace seconds after a new block: a share a miner sent just
        # before it got the new work is still real work, so it is credited ("late"), but it can never be a block.
        self.prev_jobs = {}
        self.prev_until = 0.0
        self.current = None  # newest Job
        self.current_time = 0.0  # when self.current was made
        self.tip = None
        self.job_counter = 0
        self.extranonce_counter = 0
        self.refresh_event = asyncio.Event()
        self.block_diff = 0.0
        self.stats = {"shares": 0, "blocks": 0, "low": 0, "stale": 0, "dup": 0, "late": 0, "node_rejected": 0, "gpu_switch": 0}
        self.work = {}  # worker -> credited difficulty since the last STATS line
        self.stats_page = stats_page.Stats(args.share_log)  # read the log before appending to it
        self.chain_info = None  # latest getblockchaininfo, for the stats page
        self.args_spacing = 120  # SMIB block time target, seconds
        self.share_log = open(os.path.expanduser(args.share_log), "a", buffering=1)
        # Share checks (pure-Python NexaPow, ~2 ms each) get their own threads, so a flood of shares can't
        # delay node RPC calls (new work, block submission), which use asyncio's default thread pool.
        self.pow_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="pow")
        self.conns_by_ip = {}  # ip -> open connections (for --max-conns-per-ip)
        self.refused_logged = 0.0  # last time a refused connection was logged (rate limit)

    def retire_jobs(self, extra=None):
        """The tip moved on: keep the current jobs (and `extra`) for the grace period, then start fresh."""
        old = dict(self.jobs)
        if extra is not None:
            old[extra.job_id] = extra
        self.jobs.clear()
        grace = getattr(self.args, "stale_grace", 0) or 0
        if grace > 0 and old:
            self.prev_jobs, self.prev_until = old, time.time() + grace
        else:
            self.prev_jobs, self.prev_until = {}, 0.0

    def grace_job(self, job_id):
        """A previous-tip job still inside the grace period, or None."""
        if not self.prev_jobs:
            return None
        if time.time() > self.prev_until:
            self.prev_jobs = {}  # grace over: free them
            return None
        return self.prev_jobs.get(job_id)

    def repeat_share(self, client, job_id):
        """The exact share this connection already sent (and was credited for). Some firmware (Matchbox) re-sends
        a share now and then, and a "Duplicate share" error alarms miners although nothing was lost. The nonce
        contains this connection's own extranonce, so only the miner that found it can repeat it: answer OK but
        credit nothing (no share log entry, no accepted/rejected count). Counted as "dup" in the STATS line."""
        self.stats["dup"] += 1
        log.info("repeat share from %s (job %s): answered OK, not credited again", client.worker, safe(job_id))
        return None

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
            if self.jobs:  # (if this pool found the block, its jobs were already retired in submit())
                self.retire_jobs()
            self.tip = tip
            try:  # keep the stats page's chain height/difficulty current
                self.chain_info = await self.rpc("getblockchaininfo")
                self.stats_page.on_network(self.chain_info.get("difficulty"))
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

    async def submit(self, client, job_id, nonce):
        """nonce: the validated 16-byte nonce. Returns the stratum error for this share, or None if accepted."""
        self.stats["shares"] += 1
        nonce_hex = nonce.hex()
        job = self.jobs.get(job_id)
        late = False
        if job is None:  # a previous-tip job still in its grace period: credit the work, never a block
            job = self.grace_job(job_id)
            late = job is not None
        if job is None:
            self.stats["stale"] += 1
            client.rejected += 1
            self.stats_page.on_reject(client.worker)
            log.debug("stale share from %s (job %s no longer current)", client.worker, safe(job_id))
            return [21, "Job not found (stale)", None]
        if nonce in job.nonces:
            return self.repeat_share(client, job_id)

        powv = await asyncio.get_running_loop().run_in_executor(self.pow_pool, nexapow.pow_value, job.commitment, nonce)
        if not late and job_id not in self.jobs:  # the tip changed while the PoW was being checked
            late = self.grace_job(job_id) is job
            if not late:
                self.stats["stale"] += 1
                client.rejected += 1
                self.stats_page.on_reject(client.worker)
                return [21, "Job not found (stale)", None]
        if late and self.grace_job(job_id) is not job:  # the grace period ended while the PoW was being checked
            self.stats["stale"] += 1
            client.rejected += 1
            self.stats_page.on_reject(client.worker)
            return [21, "Job not found (stale)", None]
        if nonce in job.nonces:  # the same nonce was submitted twice at once (checked in parallel)
            return self.repeat_share(client, job_id)

        # Accept against the easier of the miner's current and previous share difficulty, since a
        # difficulty change and a share for the old difficulty can cross on the wire.
        share_diff = client.credit_diff()
        share_target = nexapow.target_for_difficulty(share_diff)
        if (powv is None or powv > share_target) and not client.gpu_order and client.accepted == 0:
            # Main port: a GPU miner (lolMiner and others) reverses the commitment before hashing. If the share
            # meets the target in that order, switch this connection to GPU-order jobs. Tried only until the first
            # accepted share, so it costs at most --max-reject-streak extra hashes per connection.
            powv_gpu = await asyncio.get_running_loop().run_in_executor(
                self.pow_pool, nexapow.pow_value, job.commitment[::-1], nonce)
            if powv_gpu is not None and powv_gpu <= share_target:
                client.gpu_order = True
                self.stats["gpu_switch"] += 1
                log.info("%s (%s) hashes in GPU byte order: switched to GPU-order jobs", client.name, client.worker)
                if self.current:
                    client.notify_job(self.current)
                return [23, "Low difficulty share (GPU miner detected: sent a new job in GPU byte order)", None]
        if powv is None or powv > share_target:
            self.stats["low"] += 1
            client.rejected += 1
            self.stats_page.on_reject(client.worker)
            achieved = nexapow.difficulty_of(powv) if powv else 0.0
            log.debug("low-difficulty share from %s: %.4g < %.4g", client.worker, achieved, share_diff)
            return [23, "Low difficulty share", None]

        job.nonces.add(nonce)  # only valid shares are remembered (16 bytes each), so junk can't fill memory
        achieved = nexapow.difficulty_of(powv)
        is_block = powv <= job.block_target and not late  # a late share's block height is already taken
        client.accepted += 1
        if late:
            self.stats["late"] += 1
        self.work[client.worker] = self.work.get(client.worker, 0.0) + share_diff
        client.work += share_diff  # this connection's own total (GPU port hashrate limit)
        entry = {"t": round(time.time(), 3), "worker": client.worker, "diff": share_diff,
                 "achieved": float(f"{achieved:.6g}"), "height": job.height, "job": job_id, "block": is_block}
        if late:
            entry["late"] = True
        if is_block:
            entry["bdiff"] = self.block_diff  # network difficulty, for the round's effort (luck) on the pool site
        self.share_log.write(json.dumps(entry) + "\n")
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
                # The tip moves on: every other job for this height is stale now. Retiring them stops a second
                # "block" share at the same height from reaching the node or the share log (late shares on them
                # are still credited as work for the grace period, but are never blocks).
                self.retire_jobs(extra=job)
                self.stats["blocks"] += 1
                self.stats_page.on_block(job.height, client.worker, achieved, self.block_diff)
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
                self.stats_page.on_network(diff)
            except Exception:
                h = diff = "?"
            rates = ", ".join(f"{w} {d * 2**32 / span / 1e6:.0f} MH/s" for w, d in sorted(self.work.items()))
            self.work.clear()
            s = self.stats
            log.info("STATS miners=%d shares=%d blocks=%d low=%d stale=%d late=%d dup=%d node_rejected=%d | "
                     "chain height=%s difficulty=%s | last %.0fs: %s",
                     len(self.clients), s["shares"], s["blocks"], s["low"], s["stale"], s["late"], s["dup"],
                     s["node_rejected"], h, diff, span, rates or "no shares")


class Client:
    def __init__(self, pool, reader, writer, gpu=False):
        self.pool = pool
        self.reader, self.writer = reader, writer
        peer = writer.get_extra_info("peername")
        self.name = f"{peer[0]}:{peer[1]}" if peer else "?"
        self.worker = self.name  # replaced by the authorize name
        self.extranonce = pool.new_extranonce()
        self.gpu = gpu  # connected on the GPU port
        self.gpu_order = gpu  # send jobs in GPU byte order (always on the GPU port; on the main port once detected)
        self.difficulty = pool.args.gpu_start_diff if gpu else pool.args.start_diff
        self.work = 0.0  # accepted share difficulty on this connection
        self.started = time.time()
        self.sent_diff = None  # what the miner was last told
        self.prev_diff = None  # the value before that (grace for in-flight shares)
        self.window_start = time.time()
        self.window_shares = 0
        self.subscribed = False
        self.authorized = False
        self.accepted = self.rejected = 0
        self.reject_streak = 0  # rejects in a row; too many -> disconnect
        self.ip = peer[0] if peer else "?"
        self.tokens = float(pool.args.submit_burst)  # submit rate limit (token bucket)
        self.tokens_t = time.time()
        self.close_reason = None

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
            self.send({"id": None, "method": "mining.notify", "params": job.notify_gpu if self.gpu_order else job.notify})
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
                    cur = self.pool.current
                    self.send({"id": None, "method": "mining.notify", "params": cur.notify_gpu if self.gpu_order else cur.notify})
        self.window_start, self.window_shares = time.time(), 0

    def gpu_limit(self):
        """GPU port only: once --gpu-check-after seconds have passed, a connection whose accepted work comes to more
        than --gpu-max-mhs is told to use the main port and disconnected. ASIC firmware can't slow itself down, and
        a GPU rig that big gets the same payout per hash on the main port, so reconnecting to dodge the check gains
        nothing."""
        a = self.pool.args
        elapsed = time.time() - self.started
        if not self.gpu or a.gpu_max_mhs <= 0 or elapsed < a.gpu_check_after or self.close_reason:
            return
        mhs = self.work * 2**32 / elapsed / 1e6  # diff 1 ~ 2^32 hashes
        if mhs > a.gpu_max_mhs:
            shown = f"{mhs:,.0f}" if mhs >= 10 else f"{mhs:.2g}"
            msg = (f"This port is for GPU miners (up to {a.gpu_max_mhs:,g} MH/s per connection). Your miner did about "
                   f"{shown} MH/s: please use port {a.port}.")
            self.send({"id": None, "method": "client.show_message", "params": [msg]})
            self.close_reason = f"over the GPU port limit ({shown} > {a.gpu_max_mhs:g} MH/s)"
            log.info("%s (%s): %s", self.name, self.worker, self.close_reason)

    def take_token(self):
        """Submit rate limit: --submit-rate per second, bursts up to --submit-burst."""
        now = time.time()
        a = self.pool.args
        self.tokens = min(float(a.submit_burst), self.tokens + (now - self.tokens_t) * a.submit_rate)
        self.tokens_t = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True

    def parse_nonce(self, params):
        """The submitted 16-byte nonce, or an error string. Accepts the Echelon layout (worker, job, 32-hex nonce,
        ...) and the classic one (worker, job, extranonce2, ntime, nonce). The nonce must be exactly 32 hex
        digits and contain this connection's own extranonce at the start or the end (IniMiner puts it last;
        the classic layout puts it first), so a miner can only submit work from its own nonce space."""
        p2 = params[2] if len(params) > 2 else None
        if isinstance(p2, str) and len(p2) == 32:
            text = p2.lower()
        elif len(params) >= 5 and isinstance(p2, str) and isinstance(params[4], str):
            text = (self.extranonce + p2 + params[4]).lower()
        else:
            return "Malformed submit"
        if not NONCE_RE.fullmatch(text):
            return "Malformed nonce"
        if not (text.startswith(self.extranonce) or text.endswith(self.extranonce)):
            return "Nonce is not in this connection's extranonce space"
        return bytes.fromhex(text)

    async def handle(self, msg):
        if not isinstance(msg, dict):
            raise ValueError("message is not a JSON object")
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params")
        if params is None:
            params = []
        if not isinstance(params, list):
            raise ValueError("params is not a list")
        if method == "mining.subscribe":
            agent = str(params[0]) if params else ""
            if self.gpu and self.pool.args.gpu_block_re.search(agent):
                log.info("%s: ASIC miner software %s on the GPU port, refused", self.name, safe(agent, 60))
                self.send({"id": mid, "result": None,
                           "error": [24, f"This port is for GPU miners. ASICs: please use port {self.pool.args.port}", None]})
                self.close_reason = "ASIC miner software on the GPU port"
                return
            self.subscribed = True
            log.info("%s subscribed (agent %s), extranonce %s", self.name, safe(params[0] if params else "?", 60),
                     self.extranonce)
            self.send({"id": mid, "result": [[["mining.set_difficulty", self.difficulty], ["mining.notify", self.extranonce]],
                                             self.extranonce, 8], "error": None})
            self.push_diff()
            if self.pool.current:
                self.notify_job(self.pool.current)
        elif method == "mining.authorize":
            name = params[0] if params else None
            if not isinstance(name, str) or not WORKER_RE.fullmatch(name):
                log.info("%s: refused worker name %s", self.name, safe(name))
                self.send({"id": mid, "result": False,
                           "error": [24, "Worker name must be <address>.<rig>: letters, digits, : . _ - (max 128)", None]})
            elif self.authorized and name != self.worker:
                self.send({"id": mid, "result": False, "error": [24, "Already authorized as another worker", None]})
            else:
                self.worker, self.authorized = name, True
                log.info("%s authorized as %s", self.name, self.worker)
                self.send({"id": mid, "result": True, "error": None})
                # GPU port: send the difficulty and job again now. BzMiner (tested 2026-12-05) ignores both while it
                # is not yet authorized, and otherwise sat idle until the next block. lolMiner and Rigel don't mind.
                if self.gpu and self.subscribed and self.pool.current:
                    self.send({"id": None, "method": "mining.set_difficulty", "params": [self.difficulty]})
                    self.notify_job(self.pool.current)
        elif method in ("mining.extranonce.subscribe", "mining.configure", "mining.suggest_difficulty"):
            self.send({"id": mid, "result": True, "error": None})
        elif method == "mining.submit":
            log.debug("submit from %s: %s", self.worker, safe(params, 200))
            job_id = params[1] if len(params) > 1 else None
            nonce = self.parse_nonce(params)
            if not (self.subscribed and self.authorized):
                err = [24, "Subscribe and authorize first", None]
            elif not self.take_token():
                err = [20, "Too many submits", None]
            elif not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
                err = [20, "Malformed job id", None]
            elif isinstance(nonce, str):
                err = [20, nonce, None]
            else:
                self.window_shares += 1
                err = await self.pool.submit(self, job_id, nonce)
            if err is not None and err[0] in (20, 24):
                self.rejected += 1
            self.send({"id": mid, "result": err is None, "error": err})
            self.reject_streak = self.reject_streak + 1 if err else 0
            if self.reject_streak >= self.pool.args.max_reject_streak:
                self.close_reason = f"{self.reject_streak} rejected submits in a row"
            self.gpu_limit()
            self.vardiff()
        else:
            log.info("%s sent unhandled method %s", self.name, safe(method, 40))
            if mid is not None:
                self.send({"id": mid, "result": None, "error": [20, "Unsupported method", None]})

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
        pool, a = self.pool, self.pool.args
        if len(pool.clients) >= a.max_conns or pool.conns_by_ip.get(self.ip, 0) >= a.max_conns_per_ip:
            if time.time() - pool.refused_logged > 60:  # don't let a connection flood fill the log
                pool.refused_logged = time.time()
                log.warning("refusing connections (limit reached: %d total, %d from %s)", len(pool.clients),
                            pool.conns_by_ip.get(self.ip, 0), self.ip)
            self.writer.close()
            return
        log.info("miner connected: %s", self.name)
        pool.clients.add(self)
        pool.conns_by_ip[self.ip] = pool.conns_by_ip.get(self.ip, 0) + 1
        timer = asyncio.create_task(self.vardiff_timer())
        bad = 0
        try:
            while self.close_reason is None:
                timeout = a.idle_timeout if self.subscribed else a.first_msg_timeout
                try:
                    line = await asyncio.wait_for(self.reader.readline(), timeout=timeout)
                except asyncio.TimeoutError:
                    self.close_reason = f"silent for {timeout:.0f} s"
                    break
                except ValueError:  # line longer than the stream limit (64 KiB)
                    self.close_reason = "line too long"
                    break
                if not line:
                    break
                log.debug("<- %s %s", self.name, line.decode(errors="replace").strip()[:500])
                msg = None
                try:
                    msg = json.loads(line)
                    await self.handle(msg)
                except Exception as ex:  # malformed message: answer if possible, never drop the whole pool
                    bad += 1
                    log.info("%s sent a bad message (%s): %s", self.name, type(ex).__name__, safe(line, 120))
                    if isinstance(msg, dict) and msg.get("id") is not None:
                        self.send({"id": msg.get("id"), "result": None, "error": [20, "Malformed request", None]})
                    if bad >= 20:
                        self.close_reason = "too many malformed messages"
                await self.writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            timer.cancel()
            pool.clients.discard(self)
            n = pool.conns_by_ip.get(self.ip, 1) - 1
            if n > 0:
                pool.conns_by_ip[self.ip] = n
            else:
                pool.conns_by_ip.pop(self.ip, None)
            log.info("miner disconnected: %s (%s): %d accepted, %d rejected%s", self.name, self.worker,
                     self.accepted, self.rejected, f" [{self.close_reason}]" if self.close_reason else "")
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
    p.add_argument("--stale-grace", type=float, default=5,
                   help="after a new block, still credit shares for the previous block's work for this many seconds "
                        "(late shares: credited as work, never submitted as blocks); 0 = reject them as stale")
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
    p.add_argument("--public-stratum-url", default="",
                   help="stratum URL shown to miners on the pool site, e.g. stratum+tcp://pool.smibcoin.com:7350")
    p.add_argument("--explorer-url", default="", help="block explorer linked from the pool site")
    p.add_argument("--website-url", default="https://smibcoin.com", help="project website linked from the pool site")
    # Limits for untrusted connections (security review 2026-11-27)
    p.add_argument("--max-conns", type=int, default=1000, help="most open stratum connections in total")
    p.add_argument("--max-conns-per-ip", type=int, default=32, help="most open connections from one IP address")
    p.add_argument("--first-msg-timeout", type=float, default=30, help="close if no subscribe within this many s")
    p.add_argument("--idle-timeout", type=float, default=900, help="close a subscribed miner silent this many s")
    p.add_argument("--submit-rate", type=float, default=20, help="submits per second allowed per connection")
    p.add_argument("--submit-burst", type=int, default=100, help="burst of submits allowed per connection")
    p.add_argument("--max-reject-streak", type=int, default=50, help="disconnect after this many rejects in a row")
    # GPU port: same pool, gentler start, no ASICs (2026-12-04)
    p.add_argument("--gpu-port", type=int, default=0, help="second stratum port for GPU miners only (0 = off; SMIB uses 7353: 7351 is the stats page, "
                        "7352 the explorer)")
    p.add_argument("--gpu-start-diff", type=float, default=0.05,
                   help="initial share difficulty on the GPU port (default 0.05: a 20 MH/s card's first share in ~11 s)")
    p.add_argument("--gpu-max-mhs", type=float, default=500,
                   help="GPU port: disconnect a connection averaging more than this many MH/s (0 = no limit; "
                        "a Matchbox does ~850, an INIBOX ~2,000)")
    p.add_argument("--gpu-check-after", type=float, default=180,
                   help="GPU port: seconds of mining before the hashrate limit is judged (default 180)")
    p.add_argument("--gpu-block-agents", default=DEFAULT_GPU_BLOCK_AGENTS,
                   help="GPU port: refuse miners whose software name matches this regular expression (case-insensitive)")
    p.add_argument("--public-gpu-stratum-url", default="",
                   help="GPU port URL shown on the pool site, e.g. stratum+tcp://pool.smibcoin.com:7353")
    p.add_argument("--debug", action="store_true", help="log every stratum message")
    args = p.parse_args()
    try:
        args.gpu_block_re = re.compile(args.gpu_block_agents, re.I)
    except re.error as e:
        sys.exit(f"--gpu-block-agents is not a valid regular expression: {e}")
    if args.gpu_port and args.gpu_port in (args.port, args.stats_port):
        sys.exit(f"--gpu-port {args.gpu_port} clashes with the stratum or stats port")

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
    gpu_server = None
    if args.gpu_port:
        gpu_server = await asyncio.start_server(lambda r, w: Client(pool, r, w, gpu=True).run(), args.listen, args.gpu_port)
        log.info("GPU stratum listening on %s:%d (start difficulty %g, limit %g MH/s after %g s, refusing agents /%s/)",
                 args.listen, args.gpu_port, args.gpu_start_diff, args.gpu_max_mhs, args.gpu_check_after,
                 args.gpu_block_agents)
    if args.stats_port:
        pool.stats_server = await stats_page.serve(pool, args.stats_listen, args.stats_port, log)
    asyncio.create_task(pool.work_loop())
    asyncio.create_task(pool.stats_loop())
    if gpu_server:
        asyncio.create_task(gpu_server.serve_forever())
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
