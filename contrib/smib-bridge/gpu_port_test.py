#!/usr/bin/env python3
"""Tests for the pool's GPU port (--gpu-port, 2026-12-04).

    contrib/smib-bridge/testnet.sh start          # the 2-node testnet must be running
    python3 contrib/smib-bridge/gpu_port_test.py

Starts its own pool (stratum 127.0.0.1:17360, stats 17361, GPU port 17362) with tiny difficulties and a tiny
GPU hashrate limit, so a CPU can play both "GPU" and "ASIC". Checks: ASIC miner software is refused on the GPU
port but works on the main port; the GPU port starts at its own difficulty; a connection over the hashrate limit
is told to use the main port and disconnected, while the main port has no limit; a GPU miner on the main port is
detected by its byte order and switched to GPU-order jobs; the pool site shows the GPU URL; and a GPU port that
clashes with another port is refused at start.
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

PORT, STATS, GPU = 17360, 17361, 17362
MAIN_DIFF, GPU_DIFF = 1e-7, 2e-7
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


class Miner:
    def __init__(self, port, gpu_software=None):
        # GPU miner software (lolMiner) reverses the commitment before hashing. The GPU port sends it in that order
        # already; on the main port, gpu_software=True plays a GPU miner that hashes the "wrong" order at first.
        self.gpu = port == GPU if gpu_software is None else gpu_software
        self.s = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.buf = bytearray()
        self.mid = 0
        self.job = self.diff = self.extranonce = None
        self.messages = []  # client.show_message texts

    def line(self):
        while b"\n" not in self.buf:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("closed by pool")
            self.buf.extend(chunk)
        i = self.buf.index(b"\n")
        out = bytes(self.buf[:i + 1])
        del self.buf[:i + 1]
        m = json.loads(out)
        if m.get("method") == "mining.notify":
            self.job = m["params"]
        elif m.get("method") == "mining.set_difficulty":
            self.diff = m["params"][0]
        elif m.get("method") == "client.show_message":
            self.messages.append(m["params"][0])
        return m

    def call(self, method, params):
        self.mid += 1
        self.s.sendall((json.dumps({"id": self.mid, "method": method, "params": params}) + "\n").encode())
        while True:
            m = self.line()
            if m.get("id") == self.mid:
                return m

    def login(self, agent, worker):
        r = self.call("mining.subscribe", [agent])
        if r.get("error"):
            return r
        self.extranonce = r["result"][1]
        self.worker = worker
        a = self.call("mining.authorize", [worker, "x"])
        deadline = time.time() + 30
        self.s.settimeout(1)
        while (self.job is None or self.diff is None) and time.time() < deadline:
            try:
                self.line()
            except (socket.timeout, TimeoutError):
                pass
        self.s.settimeout(10)
        return a

    def mine_one(self):
        commitment, target = bytes.fromhex(self.job[1]), nexapow.target_for_difficulty(self.diff)
        if self.gpu:
            commitment = commitment[::-1]  # what lolMiner does with every job it gets
        counter = int(time.time() * 1e6) & 0xFFFFFFFF
        while True:
            counter += 1
            nonce = bytes.fromhex(self.extranonce) + counter.to_bytes(8, "little")
            v = nexapow.pow_value(commitment, nonce)
            if v is not None and v <= target:
                return self.call("mining.submit", [self.worker, self.job[0], nonce.hex(), self.job[3]])

    def mine_for(self, seconds):
        """Mine shares for this long. Returns (accepted, closed_by_pool)."""
        accepted, end = 0, time.time() + seconds
        try:
            while time.time() < end:
                if self.mine_one().get("result") is True:
                    accepted += 1
        except (ConnectionError, OSError):
            return accepted, True
        return accepted, False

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


def http_json(path):
    s = socket.create_connection(("127.0.0.1", STATS), timeout=5)
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
    data = b""
    try:
        while True:
            c = s.recv(65536)
            if not c:
                break
            data += c
            head, _, body = data.partition(b"\r\n\r\n")
            for h in head.split(b"\r\n"):
                if h.lower().startswith(b"content-length:") and len(body) >= int(h.split(b":")[1]):
                    return json.loads(body)
    except (socket.timeout, TimeoutError):
        pass
    return json.loads(data.partition(b"\r\n\r\n")[2])


def main():
    tmp = tempfile.mkdtemp(prefix="smib-gpu-port-")
    base = [sys.executable, "-u", os.path.join(HERE, "echelon_bridge.py"), "--listen", "127.0.0.1",
            "--port", str(PORT), "--stats-port", str(STATS), "--share-log", os.path.join(tmp, "shares.jsonl"),
            "--payout-db", os.path.join(tmp, "pool.db"), "--start-diff", str(MAIN_DIFF), "--min-diff", "1e-9",
            "--retarget", "3600"]

    print("[start-up checks]")
    clash = subprocess.run(base + ["--gpu-port", str(STATS)], capture_output=True, text=True, timeout=60)
    check(clash.returncode != 0 and "clashes" in clash.stderr, "GPU port equal to the stats port: refused at start")
    badre = subprocess.run(base + ["--gpu-port", str(GPU), "--gpu-block-agents", "("], capture_output=True,
                           text=True, timeout=60)
    check(badre.returncode != 0 and "regular expression" in badre.stderr, "invalid --gpu-block-agents: refused at start")

    pool = subprocess.Popen(base + ["--gpu-port", str(GPU), "--gpu-start-diff", str(GPU_DIFF),
                                    "--gpu-max-mhs", "1e-6", "--gpu-check-after", "4",
                                    "--public-stratum-url", "stratum+tcp://pool.example:7350",
                                    "--public-gpu-stratum-url", "stratum+tcp://pool.example:7352"],
                            stdout=open(os.path.join(tmp, "pool.log"), "w"), stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            try:
                socket.create_connection(("127.0.0.1", GPU), timeout=1).close()
                break
            except OSError:
                time.sleep(1)

        print("[ASIC miner software]")
        for agent in ("IniMiner/v20.0.0", "iniminer/v21.1", "DragonBall A21 v1.2"):
            a = Miner(GPU)
            r = a.call("mining.subscribe", [agent])
            check(r.get("error") and r["error"][0] == 24 and str(PORT) in r["error"][1],
                  f"GPU port refuses {agent!r} and names the main port ({r.get('error')})")
            check(a.closed_within(5), f"GPU port closes the connection from {agent!r}")
        asic = Miner(PORT)
        check(asic.login("IniMiner/v20.0.0", "smibtest:asic.rig1").get("result") is True,
              "main port accepts IniMiner as before")
        check(asic.diff == MAIN_DIFF, f"main port starts at --start-diff ({asic.diff})")

        print("[GPU miners]")
        gpu = Miner(GPU)
        check(gpu.login("lolMiner 1.88", "smibtest:gpu.rig1").get("result") is True, "GPU port accepts lolMiner")
        check(gpu.diff == GPU_DIFF, f"GPU port starts at --gpu-start-diff ({gpu.diff})")
        n, closed = gpu.mine_for(3)
        check(n > 0 and not closed, f"GPU port: shares accepted before the check time ({n})")

        print("[hashrate limit]")
        n, closed = gpu.mine_for(15)
        if not closed:
            closed = gpu.closed_within(5)
        check(closed, f"GPU port: over the limit after the check time -> disconnected ({n} more shares first)")
        check(any("please use port" in m and str(PORT) in m for m in gpu.messages),
              f"GPU port: the miner is told which port to use ({gpu.messages[-1:] or 'no message'})")
        n, closed = asic.mine_for(8)
        check(n > 0 and not closed, f"main port: no hashrate limit ({n} shares in 8 s, still connected)")

        print("[GPU miner on the main port]")
        g2 = Miner(PORT, gpu_software=True)
        check(g2.login("lolMiner 1.98a", "smibtest:gpu.rig2").get("result") is True, "main port accepts lolMiner")
        first_job = g2.job[1]
        r = None
        for _ in range(10):  # a wrong-order share can pass by luck (about 1 in 430 at this difficulty): try again
            r = g2.mine_one()
            if r.get("error"):
                break
        check(r.get("error") and r["error"][0] == 23 and "GPU" in r["error"][1],
              f"main port: first GPU-order share is refused with a GPU notice ({r.get('error')})")
        check(g2.job[1] == bytes.fromhex(first_job)[::-1].hex(),
              "main port: the pool re-sent the job in GPU byte order")
        n, closed = g2.mine_for(8)
        check(n > 0 and not closed, f"main port: GPU miner's shares accepted after the switch ({n} in 8 s, no limit)")
        a_n, closed = asic.mine_for(3)
        check(a_n > 0 and not closed, f"main port: ASIC still accepted alongside ({a_n} shares)")
        check(asic.job[1] != g2.job[1], "main port: ASIC keeps its own byte order")

        print("[pool site]")
        p = http_json("/api/pool")["pool"]
        check(p.get("gpu_stratum_url") == "stratum+tcp://pool.example:7352", "API shows the GPU stratum URL")
        check(p.get("gpu_max_mhs") == 1e-6, f"API shows the GPU limit ({p.get('gpu_max_mhs')})")
        with open(os.path.join(HERE, "web", "app.js")) as f:
            js = f.read()
        check("gpu_stratum_url" in js, "setup helper uses the GPU URL for GPU miners")
    finally:
        pool.terminate()
        pool.wait(10)
        with open(os.path.join(tmp, "pool.log")) as f:
            log = f.read()
        check("Traceback" not in log, "no tracebacks in the pool log")
        check("GPU stratum listening" in log and "ASIC miner software" in log and "over the GPU port limit" in log,
              "pool log records the GPU port, the refused ASIC and the limit")
        check("switched to GPU-order jobs" in log, "pool log records the main-port GPU switch")
    print()
    print("ALL PASSED" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
