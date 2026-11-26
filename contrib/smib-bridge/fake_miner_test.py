#!/usr/bin/env python3
"""Plumbing test for echelon_bridge.py: acts like a miner, submits a deliberately
invalid nonce, and prints what came back. Expect the bridge log to show the
node rejecting it (e.g. "high-hash"). That proves stratum -> bridge -> RPC -> node PoW check works."""
import json, socket, sys

host, port = (sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"), 7350
s = socket.create_connection((host, port), timeout=10)
f = s.makefile("rw")

def send(o):
    f.write(json.dumps(o) + "\n"); f.flush()

last_job = None

def recv_until(pred, limit=20):
    global last_job
    for _ in range(limit):
        m = json.loads(f.readline())
        print("<-", m)
        if m.get("method") == "mining.notify":  # the bridge may send a job before answering authorize
            last_job = m["params"]
        if pred(m):
            return m
    raise SystemExit("did not get expected message")

send({"id": 1, "method": "mining.subscribe", "params": ["fake-test/1.0"]})
sub = recv_until(lambda m: m.get("id") == 1)
extranonce = sub["result"][1]
send({"id": 2, "method": "mining.authorize", "params": ["smibtest:test.worker", "x"]})
recv_until(lambda m: m.get("id") == 2)
job = last_job or recv_until(lambda m: m.get("method") == "mining.notify")["params"]
nonce = extranonce + "00" * 8          # 16 bytes, almost certainly not a valid PoW
send({"id": 3, "method": "mining.submit", "params": ["smibtest:test.worker", job[0], nonce, job[3]]})
r = recv_until(lambda m: m.get("id") == 3)
print("submit answered:", r)
print("PLUMBING OK" if r.get("error") is None else "submit returned an error (see bridge log)")
