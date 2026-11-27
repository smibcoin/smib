#!/usr/bin/env python3
"""Safety tests for payouts.py with a fake node (security review 2026-11-27).

    python3 contrib/smib-bridge/payouts_safety_test.py

Checks: damaged share-log lines are skipped; two block shares at one height are credited once; an RPC
failure never cancels credits (credit step and maturity step); address spellings share one balance;
a refused sendmany leaves nothing recorded; a sendmany with an unknown outcome stays recorded as paid
(no double payment on the next run); a second concurrent run is refused by the lock.
"""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import payouts as P  # noqa: E402

fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


class FakeNode:
    def __init__(self):
        self.height = 200
        self.mature = set()       # heights whose coinbase is mature
        self.fail = set()         # method names that raise a connection error
        self.refuse_send = False  # sendmany answered with an RPC error
        self.timeout_send = False # sendmany sent, but the answer was lost
        self.sent = []

    def call(self, method, params=None):
        if method in self.fail:
            raise ConnectionError("node not reachable")
        p = params or []
        if method == "getblockcount":
            return self.height
        if method == "getblockhash":
            return f"hash{p[0]:064d}"[-64:]
        if method == "getblock":
            h = int(p[0][-6:])
            return {"hash": p[0], "txid": [f"cb{h}"], "difficulty": 1e-6}
        if method == "gettransaction":
            h = int(p[0][2:])
            cat = "generate" if h in self.mature else "immature"
            return {"generated": True, "confirmations": 10, "details": [{"category": cat, "satoshi": 1000000000}]}
        if method == "validateaddress":
            a = p[0]
            ok = a.lower().startswith("smibtest:")
            return {"isvalid": ok, "address": a.lower()} if ok else {"isvalid": False}
        if method == "sendmany":
            if self.refuse_send:
                raise RuntimeError("sendmany: {'code': -6, 'message': 'Insufficient funds'}")
            self.sent.append(p[1])
            if self.timeout_send:
                raise TimeoutError("timed out")
            return "txid" + str(len(self.sent))
        raise RuntimeError(f"unexpected {method}")


def args_for(tmp, pay=True):
    return types.SimpleNamespace(share_log=os.path.join(tmp, "shares.jsonl"), db=os.path.join(tmp, "pool.db"),
                                 fee=0.02, window_factor=2.0, min_payout=1.0, settle=0, pay=pay)


def write_shares(path, lines):
    with open(path, "w") as f:
        for x in lines:
            f.write((x if isinstance(x, str) else json.dumps(x)) + "\n")


def main():
    tmp = tempfile.mkdtemp(prefix="smib-payouts-safety-")
    a = args_for(tmp)
    sh = lambda w, h, blk=False: {"t": 1000.0 + h, "worker": w, "diff": 1e-6, "achieved": 1e-6, "height": h,
                                  "job": "1", "block": blk}
    write_shares(a.share_log, [
        sh("smibtest:alice.rig", 100), sh("SMIBTEST:ALICE.rig2", 100), sh("smibtest:bob.rig", 100),
        sh("smibtest:alice.rig", 100, True),
        sh("smibtest:bob.rig", 100, True),      # a second block share at the same height
        '{"t": 5, "worker": "x", "di',          # a damaged (partial) last line
    ])
    node = FakeNode()
    po = P.Payouts(node, a)

    print("[credit step]")
    shares = po.load_shares()
    check(len(shares) == 5, f"damaged share-log line skipped ({len(shares)} shares loaded)")
    node.fail = {"gettransaction"}
    try:
        po.credit_new_blocks(shares)
        raised = False
    except Exception:
        raised = True
    rows = po.db.execute("SELECT COUNT(*) FROM blocks").fetchone()[0]
    check(raised and rows == 0, "RPC failure while crediting: run stops, nothing marked 'not ours'")
    node.fail = set()
    po.credit_new_blocks(shares)
    blocks = po.db.execute("SELECT height, status FROM blocks").fetchall()
    check(blocks == [(100, "immature")], f"two block shares at height 100: credited once ({blocks})")
    addrs = sorted(a for (a,) in po.db.execute("SELECT address FROM credits WHERE height=100"))
    check(addrs == ["smibtest:alice", "smibtest:bob"], f"address spellings share one balance ({addrs})")

    print("[maturity step]")
    node.fail = {"gettransaction"}
    po.update_maturity()
    st = po.db.execute("SELECT status FROM blocks WHERE height=100").fetchone()[0]
    n = po.db.execute("SELECT COUNT(*) FROM credits WHERE height=100").fetchone()[0]
    check(st == "immature" and n == 2, f"RPC failure while checking maturity: still immature, credits kept ({st}, {n})")
    node.fail = set()
    node.mature.add(100)
    po.update_maturity()
    check(po.db.execute("SELECT status FROM blocks WHERE height=100").fetchone()[0] == "mature", "matures normally")

    print("[payment step]")
    node.refuse_send = True
    po.pay()
    check(po.db.execute("SELECT COUNT(*) FROM payouts").fetchone()[0] == 0,
          "sendmany refused by the node: nothing recorded as paid")
    node.refuse_send, node.timeout_send = False, True
    po.pay()
    pend = po.db.execute("SELECT COUNT(*) FROM payouts WHERE txid LIKE 'pending:%'").fetchone()[0]
    check(len(node.sent) == 1 and pend == 2, f"sendmany outcome unknown: recorded as pending/paid ({pend} rows)")
    node.timeout_send = False
    po.pay()
    check(len(node.sent) == 1, f"next run does NOT pay again ({len(node.sent)} sendmany call(s) in total)")

    print("[lock]")
    lock = open(a.db + ".lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    r = subprocess.run([sys.executable, os.path.join(HERE, "payouts.py"), "--db", a.db, "--share-log", a.share_log],
                       capture_output=True, text=True, timeout=30)
    check(r.returncode != 0 and "in progress" in (r.stdout + r.stderr), "a second run while one holds the lock: refused")
    fcntl.flock(lock, fcntl.LOCK_UN)

    print()
    print("ALL PASSED" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
