#!/usr/bin/env python3
"""
CPU test miner for the SMIB Echelon pool. Mines real (tiny-difficulty) shares with the Python NexaPow
and checks the pool's answers. Run the pool with a tiny share difficulty, e.g.
    echelon_bridge.py --start-diff 1e-7 --min-diff 1e-9 --retarget 3600
Usage: cpu_miner_test.py [host] [port] [shares]
Checks: valid share accepted; same share again -> 22 duplicate; random nonce -> 23 low difficulty;
after the tip changes, a share for the old job -> 21 stale (only checked when a share was a block).
"""
import json
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nexapow  # noqa: E402

host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
port = int(sys.argv[2]) if len(sys.argv) > 2 else 7350
want = int(sys.argv[3]) if len(sys.argv) > 3 else 3
WORKER = sys.argv[4] if len(sys.argv) > 4 else "smibtest:cputest.worker1"

s = socket.create_connection((host, port), timeout=30)
state = {"job": None, "diff": None}
msg_id = [0]
failures = []
_buf = bytearray()


class _Lines:
    """readline() over a raw socket that survives timeouts (socket.makefile() does not)."""

    def readline(self):
        while b"\n" not in _buf:
            chunk = s.recv(65536)  # raises socket.timeout; the buffer is kept
            if not chunk:
                raise ConnectionError("pool closed the connection")
            _buf.extend(chunk)
        i = _buf.index(b"\n")
        line = bytes(_buf[:i + 1])
        del _buf[:i + 1]
        return line.decode()


f = _Lines()


def send(method, params):
    msg_id[0] += 1
    s.sendall((json.dumps({"id": msg_id[0], "method": method, "params": params}) + "\n").encode())
    return msg_id[0]


def handle_push(m):
    if m.get("method") == "mining.notify":
        state["job"] = m["params"]
    elif m.get("method") == "mining.set_difficulty":
        state["diff"] = m["params"][0]


def reply(mid):
    while True:
        m = json.loads(f.readline())
        if m.get("id") == mid and "result" in m:
            return m
        handle_push(m)


def check(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  ({detail})" if detail else ""))
    if not cond:
        failures.append(label)


sub = reply(send("mining.subscribe", ["cpu-test/1.0"]))
extranonce = sub["result"][1]
reply(send("mining.authorize", [WORKER, "x"]))
# Wait for the first job and difficulty (up to 30 s: a pool that just started may still be waiting for its
# node to find a peer, like a real miner would wait).
deadline = time.time() + 30
s.settimeout(1)
while (state["job"] is None or state["diff"] is None) and time.time() < deadline:
    try:
        handle_push(json.loads(f.readline()))
    except (socket.timeout, TimeoutError):
        pass
s.settimeout(30)
if state["job"] is None:
    print("FAIL no job from the pool within 30 s")
    sys.exit(1)
print(f"extranonce {extranonce}, share difficulty {state['diff']}, job {state['job'][0]}")


def mine(job, diff):
    commitment = bytes.fromhex(job[1])  # sent byte-for-byte; this is what the miner hashes
    target = nexapow.target_for_difficulty(diff)
    counter = int(time.time() * 1000) & 0xFFFFFFFF
    tries = 0
    while True:
        counter += 1
        tries += 1
        nonce = bytes.fromhex(extranonce) + counter.to_bytes(8, "little")
        v = nexapow.pow_value(commitment, nonce)
        if v is not None and v <= target:
            return nonce.hex(), tries, nexapow.difficulty_of(v)


blocks_job = None
for i in range(want):
    job = state["job"]
    t0 = time.time()
    nonce_hex, tries, achieved = mine(job, state["diff"])
    r = reply(send("mining.submit", [WORKER, job[0], nonce_hex, job[3]]))
    check(f"share {i + 1} accepted", r.get("result") is True and r.get("error") is None,
          f"{tries} tries, {time.time() - t0:.1f}s, achieved diff {achieved:.3g}, reply {r.get('error')}")
    if i == 0:
        # If that share was also a block (regtest), the pool retires its job: then the right answer to
        # anything else on that job is 21 (stale), not 22/23.
        was_block = nexapow.pow_value(bytes.fromhex(job[1]), bytes.fromhex(nonce_hex)) <= \
            nexapow.bits_to_target(int(job[2], 16))
        dup_code, low_code = (21, 21) if was_block else (22, 23)
        r = reply(send("mining.submit", [WORKER, job[0], nonce_hex, job[3]]))
        check(f"same share again -> {dup_code} {'stale (job used by the block)' if was_block else 'duplicate'}",
              (r.get("error") or [None])[0] == dup_code, str(r.get("error")))
        bad = extranonce + os.urandom(8).hex()
        v = nexapow.pow_value(bytes.fromhex(job[1]), bytes.fromhex(bad))
        if v is not None and v > nexapow.target_for_difficulty(state["diff"]):
            r = reply(send("mining.submit", [WORKER, job[0], bad, job[3]]))
            check(f"random nonce -> {low_code} {'stale (job used by the block)' if was_block else 'low difficulty'}",
                  (r.get("error") or [None])[0] == low_code, str(r.get("error")))
    # Was it a block? Then the pool fetches new work for a new tip; collect it.
    s.settimeout(3)
    try:
        while True:
            handle_push(json.loads(f.readline()))
    except (socket.timeout, TimeoutError):
        pass
    s.settimeout(30)
    if state["job"][0] != job[0] and blocks_job is None:
        blocks_job = job

if blocks_job is not None:
    nonce_hex, _, _ = mine(blocks_job, state["diff"])
    r = reply(send("mining.submit", [WORKER, blocks_job[0], nonce_hex, blocks_job[3]]))
    check("share for a job from before the new tip -> 21 stale", (r.get("error") or [None])[0] == 21, str(r.get("error")))

print("ALL PASSED" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
