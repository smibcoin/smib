#!/usr/bin/env python3
"""
Tests for the pool's stale-share grace period (--stale-grace), without a node or network: the Pool's share
handling is driven directly with fake work and a fake miner.

After a new block, a share a miner sent just before it got the new work is real work: within the grace period
it is credited ("late"), but it must never be treated as a block. Checks:
  - normal shares are accepted and not late
  - after the tip moves on, shares for the previous work are credited as late (share log: late, block false)
  - a late share that would meet the block target is NOT submitted to the node and not counted as a block
  - a repeat of a credited share (also on previous-tip work) is answered OK but never credited twice
  - after the grace period, previous-tip shares are rejected as stale (21) and the old work is freed
  - --stale-grace 0 rejects them immediately
  - when the pool finds a block, other shares on that height's work are late (never a second block)
  - the tip changing while a share's PoW is being checked: credited as late, not stale, not a block
  - only one previous generation of work is kept
Usage: stale_grace_test.py
"""
import argparse
import asyncio
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import echelon_bridge  # noqa: E402
import nexapow  # noqa: E402

fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


EASY_BITS = "207fffff"   # every share meets this block target (regtest-style)
HARD_BITS = "1c00ea8f"   # no tiny-difficulty share meets this one
SHARE_DIFF = 1e-9        # every nonce passes the share target


class FakeClient:
    def __init__(self, name="smibtest:grace.rig1"):
        self.worker = name
        self.accepted = self.rejected = 0
        self.work = 0.0  # per-connection credited difficulty (the pool tracks it for the GPU port limit)

    def credit_diff(self):
        return SHARE_DIFF


def make_pool(grace):
    tmp = tempfile.mkdtemp(prefix="smib-grace-")
    args = argparse.Namespace(share_log=os.path.join(tmp, "shares.jsonl"), stale_grace=grace, address=None)
    pool = echelon_bridge.Pool(None, args)
    pool.rpc_calls = []

    async def fake_rpc(method, params=None):
        pool.rpc_calls.append(method)
        return None  # submitminingsolution: accepted
    pool.rpc = fake_rpc
    return pool, args.share_log


counter = [0]


def new_job(pool, bits, tip):
    counter[0] += 1
    cand = {"id": counter[0], "headerCommitment": os.urandom(32).hex(), "nBits": bits}
    job = echelon_bridge.Job(f"{counter[0]:x}", cand, 100 + counter[0], tip)
    pool.jobs[job.job_id] = job
    pool.current = job
    return job


def nonce(job):
    """Mine a nonce that meets the share target for this job (a few tries at this difficulty)."""
    target = nexapow.target_for_difficulty(SHARE_DIFF)
    while True:
        n = os.urandom(16)
        v = nexapow.pow_value(job.commitment, n)
        if v is not None and v <= target:
            return n


def log_lines(path):
    pool_log = []
    with open(path) as f:
        for line in f:
            pool_log.append(json.loads(line))
    return pool_log


async def main():
    print("[grace period on (5 s)]")
    pool, path = make_pool(5)
    c = FakeClient()
    j1 = new_job(pool, HARD_BITS, "tipA")
    r = await pool.submit(c, j1.job_id, nonce(j1))
    check(r is None and c.accepted == 1, "normal share accepted")
    check(not log_lines(path)[-1].get("late"), "normal share is not marked late")

    pool.retire_jobs()                       # a new block arrived: tip moved on
    j2 = new_job(pool, HARD_BITS, "tipB")
    n_late = nonce(j1)
    r = await pool.submit(c, j1.job_id, n_late)
    e = log_lines(path)[-1]
    check(r is None and pool.stats["late"] == 1, "share for the previous block's work is credited (late)")
    check(e.get("late") is True and e.get("block") is False and e["job"] == j1.job_id,
          "share log: late=true, block=false, previous job")
    n_log, acc = len(log_lines(path)), c.accepted
    r = await pool.submit(c, j1.job_id, n_late)
    check(r is None and len(log_lines(path)) == n_log and c.accepted == acc and pool.stats["dup"] == 1,
          f"same late share again -> answered OK but not credited again ({r})")
    r = await pool.submit(c, j2.job_id, nonce(j2))
    check(r is None and not log_lines(path)[-1].get("late"), "share for the new work: normal, not late")

    pool.prev_until = time.time() - 0.01    # the grace period is over
    r = await pool.submit(c, j1.job_id, nonce(j1))
    check(r and r[0] == 21, f"after the grace period -> 21 stale ({r})")
    check(pool.prev_jobs == {}, "previous-tip work is freed after the grace period")

    print("[late shares are never blocks]")
    pool, path = make_pool(5)
    j1 = new_job(pool, EASY_BITS, "tipA")    # any share on this job would be a block
    pool.retire_jobs()
    new_job(pool, HARD_BITS, "tipB")
    blocks0 = pool.stats["blocks"]
    r = await pool.submit(c, j1.job_id, nonce(j1))
    e = log_lines(path)[-1]
    check(r is None and e.get("late") and e.get("block") is False, "late share meeting the old block target: credited, block=false")
    check("submitminingsolution" not in pool.rpc_calls and pool.stats["blocks"] == blocks0,
          "late share is not submitted to the node and not counted as a block")

    print("[the pool finds a block]")
    pool, path = make_pool(5)
    jb = new_job(pool, EASY_BITS, "tipA")
    other = new_job(pool, EASY_BITS, "tipA")  # a second job for the same height
    r = await pool.submit(c, jb.job_id, nonce(jb))
    check(r is None and pool.stats["blocks"] == 1 and pool.rpc_calls.count("submitminingsolution") == 1,
          "block share submitted once")
    check(jb.job_id in pool.prev_jobs and other.job_id in pool.prev_jobs and not pool.jobs,
          "that height's work is kept for the grace period")
    r1 = await pool.submit(c, jb.job_id, nonce(jb))
    r2 = await pool.submit(c, other.job_id, nonce(other))
    check(r1 is None and r2 is None and pool.stats["blocks"] == 1 and pool.rpc_calls.count("submitminingsolution") == 1,
          "more shares on that height's work: credited as late, never a second block")

    print("[tip changes while a share is being checked]")
    pool, path = make_pool(5)
    j1 = new_job(pool, EASY_BITS, "tipA")
    real = nexapow.pow_value
    n_mid = nonce(j1)  # mined before the patch below

    def pow_then_new_tip(commitment, n):
        pool.retire_jobs()                   # the new block lands mid-check (runs in the PoW thread)
        return real(commitment, n)
    echelon_bridge.nexapow.pow_value = pow_then_new_tip
    try:
        r = await pool.submit(c, j1.job_id, n_mid)
    finally:
        echelon_bridge.nexapow.pow_value = real
    e = log_lines(path)[-1]
    check(r is None and e.get("late") is True and e.get("block") is False and "submitminingsolution" not in pool.rpc_calls,
          "credited as late, not stale, and not submitted as a block")

    print("[only one previous generation is kept]")
    pool, path = make_pool(5)
    ja = new_job(pool, HARD_BITS, "tipA")
    pool.retire_jobs()
    jb2 = new_job(pool, HARD_BITS, "tipB")
    pool.retire_jobs()
    new_job(pool, HARD_BITS, "tipC")
    r = await pool.submit(c, ja.job_id, nonce(ja))
    check(r and r[0] == 21, f"work from two blocks ago -> 21 stale ({r})")
    r = await pool.submit(c, jb2.job_id, nonce(jb2))
    check(r is None and log_lines(path)[-1].get("late"), "work from the previous block -> late")

    print("[grace period off (--stale-grace 0)]")
    pool, path = make_pool(0)
    j1 = new_job(pool, HARD_BITS, "tipA")
    pool.retire_jobs()
    new_job(pool, HARD_BITS, "tipB")
    r = await pool.submit(c, j1.job_id, nonce(j1))
    check(r and r[0] == 21 and pool.stats["late"] == 0, f"previous-tip share -> 21 stale ({r})")


asyncio.run(main())
print()
print("ALL PASSED" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
