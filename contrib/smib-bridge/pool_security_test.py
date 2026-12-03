#!/usr/bin/env python3
"""Attack tests for the SMIB pool (security review 2026-11-27).

    contrib/smib-bridge/testnet.sh start          # the 2-node testnet must be running
    python3 contrib/smib-bridge/pool_security_test.py

Starts its own pool (stratum 127.0.0.1:17350, stats 17351, temp share log) with small limits so the
tests are quick, then tries: share replay with whitespace and other spellings, foreign extranonce,
huge junk nonces, submitting before authorize, bad worker names, re-authorizing, malformed JSON,
submit floods, silent connections, too many connections per IP, and abuse of the stats page.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nexapow  # noqa: E402

PORT, STATS = 17350, 17351
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


class Miner:
    def __init__(self, timeout=10):
        self.s = socket.create_connection(("127.0.0.1", PORT), timeout=timeout)
        self.buf = bytearray()
        self.mid = 0
        self.job = self.diff = self.extranonce = None

    def raw(self, data):
        self.s.sendall(data if isinstance(data, bytes) else data.encode())

    def line(self):
        while b"\n" not in self.buf:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("closed by pool")
            self.buf.extend(chunk)
        i = self.buf.index(b"\n")
        out = bytes(self.buf[:i + 1])
        del self.buf[:i + 1]
        return json.loads(out)

    def call(self, method, params):
        self.mid += 1
        self.raw(json.dumps({"id": self.mid, "method": method, "params": params}) + "\n")
        return self.reply(self.mid)

    def reply(self, mid):
        while True:
            m = self.line()
            if m.get("method") == "mining.notify":
                self.job = m["params"]
            elif m.get("method") == "mining.set_difficulty":
                self.diff = m["params"][0]
            elif m.get("id") == mid:
                return m

    def login(self, worker="smibtest:sectest.rig1"):
        r = self.call("mining.subscribe", ["sec-test/1.0"])
        self.extranonce = r["result"][1]
        a = self.call("mining.authorize", [worker, "x"])
        deadline = time.time() + 30
        while (self.job is None or self.diff is None) and time.time() < deadline:
            self.s.settimeout(1)
            try:
                m = self.line()
                if m.get("method") == "mining.notify":
                    self.job = m["params"]
                elif m.get("method") == "mining.set_difficulty":
                    self.diff = m["params"][0]
            except (socket.timeout, TimeoutError):
                pass
        self.s.settimeout(10)
        return a

    def mine(self):
        commitment, target = bytes.fromhex(self.job[1]), nexapow.target_for_difficulty(self.diff)
        counter = int(time.time() * 1000) & 0xFFFFFFFF
        while True:
            counter += 1
            nonce = bytes.fromhex(self.extranonce) + counter.to_bytes(8, "little")
            v = nexapow.pow_value(commitment, nonce)
            if v is not None and v <= target:
                return nonce.hex()

    def submit(self, *params):
        return self.call("mining.submit", ["smibtest:sectest.rig1", *params])

    def closed_within(self, seconds):
        self.s.settimeout(seconds)
        try:
            while True:
                if not self.s.recv(65536):
                    return True
        except (socket.timeout, TimeoutError):
            return False
        except OSError:
            return True


def err_code(r):
    return (r.get("error") or [None])[0]


def http(raw, timeout=15):
    s = socket.create_connection(("127.0.0.1", STATS), timeout=timeout)
    s.sendall(raw)
    data = b""
    try:
        while True:
            c = s.recv(65536)
            if not c:
                break
            data += c
    except (socket.timeout, TimeoutError):
        data += b"<<timeout>>"
    return data


def main():
    tmp = tempfile.mkdtemp(prefix="smib-pool-sec-")
    share_log = os.path.join(tmp, "shares.jsonl")
    pool = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "echelon_bridge.py"), "--listen", "127.0.0.1",
                             "--port", str(PORT), "--stats-port", str(STATS), "--share-log", share_log,
                             "--payout-db", os.path.join(tmp, "pool.db"), "--start-diff", "1e-7", "--min-diff", "1e-9",
                             "--retarget", "3600", "--first-msg-timeout", "3", "--max-conns-per-ip", "6",
                             "--submit-rate", "2", "--submit-burst", "8", "--max-reject-streak", "12"],
                            stdout=open(os.path.join(tmp, "pool.log"), "w"), stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            try:
                socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
                break
            except OSError:
                time.sleep(1)
        print("[share fraud]")
        m = Miner()
        check(m.login()["result"] is True, "subscribe + authorize with a normal worker name")
        good = m.mine()
        job = m.job[0]
        check(m.submit(job, good, m.job[3])["result"] is True, "a real share is accepted")
        # A repeat is answered OK (firmware re-sends; an error would alarm miners) but must never be credited twice.
        check(m.submit(job, good, m.job[3])["result"] is True, "the same share again: answered OK (credit checked below)")
        ext, rest = good[:16], good[16:]
        variants = {
            "classic layout with a space": [job, "", "t", " " + rest],
            "classic layout with a tab": [job, "\t", "t", rest],
            "spaces inside the nonce": [job, "", "t", rest[:4] + " " + rest[4:]],
            "upper-case nonce": [job, good.upper(), m.job[3]],
            "classic layout, same bytes": [job, rest[:8], "t", rest[8:]],
        }
        for label, params in variants.items():
            r = m.submit(*params)
            with open(share_log) as f:
                credited = sum(1 for line in f if line.strip())
            check(credited == 1, f"replay ({label}): not credited again (reply {r.get('result')}/{err_code(r)})")
        with open(share_log) as f:
            credited = sum(1 for line in f if line.strip())
        check(credited == 1, f"the share was credited exactly once in the share log (lines: {credited})")
        foreign = "1234567890abcdef" + rest
        check("extranonce" in str(m.submit(job, foreign, m.job[3]).get("error")),
              "nonce outside this connection's extranonce space: refused")

        print("[junk and protocol abuse]")
        m2 = Miner()
        m2.call("mining.subscribe", ["x"])
        r = m2.submit(job, good, "t")
        check(err_code(r) == 24, "submit without authorize: refused (24)")
        for name in ("<script>alert(1)</script>.rig", "a" * 200, "smibtest:x.rig\nINJECTED LOG LINE", ""):
            r = m2.call("mining.authorize", [name, "x"])
            check(r["result"] is False, f"bad worker name {name[:20]!r}: refused")
        check(m2.call("mining.authorize", ["smibtest:other.rig", "x"])["result"] is True, "a valid name is accepted")
        check(m2.call("mining.authorize", ["smibtest:third.rig", "x"])["result"] is False,
              "re-authorizing as another worker on the same connection: refused")
        r = m2.submit(job, "ab" * 30000, "t")
        check(r["result"] is not True and err_code(r) == 20, "60 KB junk nonce: refused as malformed")
        m2.raw("[1, 2, 3]\n")
        m2.raw(json.dumps({"id": 900, "method": "mining.submit", "params": {"a": 1}}) + "\n")
        r = m2.reply(900)
        check(err_code(r) == 20, "params as an object: error reply, connection stays open")
        m2.raw(b"\xff\xfe not json\n")
        check(m2.call("mining.extranonce.subscribe", [])["result"] is True, "connection still works after junk")

        print("[floods and limits]")
        m3 = Miner()
        m3.login("smibtest:flood.rig")
        codes = []
        try:
            for i in range(40):
                codes.append(err_code(m3.submit(m3.job[0], m3.extranonce + f"{i:016x}", "t")))
        except (ConnectionError, OSError):
            codes.append("closed")
        check(any(c == 20 for c in codes) and "Too many" in json.dumps(codes) or "closed" in codes,
              f"submit flood is rate-limited / disconnected (answers: {sorted(set(map(str, codes)))})")
        check("closed" in codes or m3.closed_within(3), "after many rejects in a row the pool disconnects")
        silent = Miner()
        check(silent.closed_within(8), "a connection that never subscribes is closed (first-message timeout)")
        conns = [Miner() for _ in range(8)]
        closed = sum(1 for c in conns if c.closed_within(1))
        check(closed >= 2, f"more than 6 connections from one IP: extra ones closed ({closed} of 8 closed)")
        for c in conns:
            c.s.close()
        check(m.call("mining.extranonce.subscribe", [])["result"] is True, "honest miner still served after all that")

        print("[pool site]")
        page = http(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        check(b"200 OK" in page and b"SMIB pool" in page and b"script-src 'self'" in page,
              "site page works, with a strict Content-Security-Policy")
        top = http(b"GET /api/top HTTP/1.1\r\nHost: x\r\n\r\n")
        check(b"sectest" in top and b"flood" not in top and b"<script>" not in top,
              "leaderboard lists the real miner, not workers with only rejected shares; no raw <script>")
        many = http(b"GET / HTTP/1.1\r\n" + b"X-A: b\r\n" * 200 + b"\r\n")
        check(b"200 OK" not in many, "request with 200 header lines: refused")
        t = time.time()
        slow = http(b"GET / HTTP/1.1\r\n", timeout=20)
        check(b"200 OK" not in slow and time.time() - t < 15, f"unfinished request closed after {time.time() - t:.0f} s")
    finally:
        pool.terminate()
        pool.wait(10)
        with open(os.path.join(tmp, "pool.log")) as f:
            log = f.read()
        check("Traceback" not in log, "no tracebacks in the pool log")
        check("INJECTED LOG LINE\n" not in log, "no injected line in the pool log")
    print()
    print("ALL PASSED" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
