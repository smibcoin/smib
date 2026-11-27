#!/usr/bin/env python3
"""Tests for the SMIB DNS seeder.

    python3 contrib/smib-seeder/seeder_test.py            # DNS answer tests only
    python3 contrib/smib-seeder/seeder_test.py --live     # also two regtest nodes + the real seeder + dig

The live test starts node A (listening on the regtest default P2P port 18544) and node B, which connects
OUT to A; the seeder reads B's peers and must answer `dig seed.test A` with 127.0.0.1.
"""
import ipaddress
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import seeder as S  # noqa: E402

fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def query(name, qtype, qid=0x1234, flags=0x0100):
    return struct.pack(">HHHHHH", qid, flags, 1, 0, 0, 0) + S.encode_name(name) + struct.pack(">HH", qtype, 1)


def parse_reply(msg):
    qid, flags, qd, an, ns, ar = struct.unpack(">HHHHHH", msg[:12])
    off = 12
    for _ in range(qd):
        _, off = S.parse_name(msg, off)
        off += 4
    recs = []
    for _ in range(an + ns):
        _, off = S.parse_name(msg, off)
        rtype, rclass, ttl, rdlen = struct.unpack(">HHIH", msg[off:off + 10])
        off += 10
        rdata = msg[off:off + rdlen]
        off += rdlen
        recs.append((rtype, rdata))
    return {"id": qid, "rcode": flags & 0xF, "aa": bool(flags & 0x0400), "qr": bool(flags & 0x8000),
            "an": an, "ns": ns, "recs": recs, "len": len(msg)}


def unit_tests():
    print("[DNS answers]")
    v4 = [f"8.8.{i // 250}.{i % 250 + 1}" for i in range(100)]
    peers = S.Peers(keep=3600, static=v4 + ["2001:4860:4860::8888", "2001:4860:4860::8844"])
    r = S.Responder("seed.smibcoin.com", "seed-ns.smibcoin.com", "hostmaster.smibcoin.com", peers, max_answers=16)
    a = parse_reply(r.answer(query("seed.smibcoin.com", S.T_A, qid=777)))
    ips = [ipaddress.ip_address(d) for t, d in a["recs"] if t == S.T_A]
    check(a["qr"] and a["aa"] and a["rcode"] == 0 and a["id"] == 777, "A query: authoritative answer, same id")
    check(0 < len(ips) <= 16 and all(str(i) in v4 for i in ips) and len(set(ips)) == len(ips),
          f"A query: {len(ips)} distinct addresses from the list (max 16)")
    check(a["len"] <= 512, f"reply fits in 512 bytes ({a['len']})")
    b = parse_reply(r.answer(query("seed.smibcoin.com", S.T_A)))
    check({d for _, d in a["recs"]} != {d for _, d in b["recs"]}, "answers are shuffled between queries")
    a6 = parse_reply(r.answer(query("SEED.SmibCoin.com", S.T_AAAA)))
    check(a6["rcode"] == 0 and len(a6["recs"]) == 2 and all(t == S.T_AAAA for t, _ in a6["recs"]),
          "AAAA query (mixed-case name): the 2 IPv6 addresses")
    x = parse_reply(r.answer(query("x9.seed.smibcoin.com", S.T_A)))
    check(x["rcode"] == 0 and x["an"] > 0, "x9.<zone> (service-bit style) gets A records")
    ns = parse_reply(r.answer(query("seed.smibcoin.com", S.T_NS)))
    check(ns["rcode"] == 0 and ns["recs"] and ns["recs"][0][0] == S.T_NS and b"seed-ns" in ns["recs"][0][1],
          "NS query names seed-ns.smibcoin.com")
    soa = parse_reply(r.answer(query("seed.smibcoin.com", S.T_SOA)))
    check(soa["rcode"] == 0 and soa["recs"][0][0] == S.T_SOA, "SOA query")
    nx = parse_reply(r.answer(query("www.seed.smibcoin.com", S.T_A)))
    check(nx["rcode"] == S.RC_NXDOMAIN and nx["an"] == 0 and nx["ns"] == 1, "other name in the zone: NXDOMAIN + SOA")
    ref = parse_reply(r.answer(query("example.com", S.T_A)))
    check(ref["rcode"] == S.RC_REFUSED and not ref["aa"], "name outside the zone: REFUSED")
    mx = parse_reply(r.answer(query("seed.smibcoin.com", 15)))
    check(mx["rcode"] == 0 and mx["an"] == 0 and mx["ns"] == 1, "MX (no such records): empty answer + SOA")
    check(r.answer(query("seed.smibcoin.com", S.T_A, flags=0x8100)) is None, "a response packet is ignored")
    rnd = random.Random(1)
    crashed = 0
    for _ in range(3000):
        junk = bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 80)))
        try:
            out = r.answer(junk)
            if out is not None:
                parse_reply(out)
        except Exception:
            crashed += 1
    check(crashed == 0, "3000 random packets: no crash, every reply well-formed")
    loop = query("seed.smibcoin.com", S.T_A)[:12] + b"\xc0\x0c" + struct.pack(">HH", 1, 1)
    check(parse_reply(r.answer(loop))["rcode"] == S.RC_FORMERR, "self-referencing name pointer: FORMERR, no hang")

    print("[address filtering]")
    check(not S.usable(ipaddress.ip_address("192.168.1.5"), False), "private address skipped")
    check(not S.usable(ipaddress.ip_address("127.0.0.1"), False), "loopback skipped")
    check(S.usable(ipaddress.ip_address("8.8.8.8"), False), "public address served")
    check(S.split_host_port("[2001:db8::1]:7328") == (ipaddress.ip_address("2001:db8::1"), 7328), "IPv6 host:port parsed")
    check(S.split_host_port("garbage") is None, "bad address ignored")

    now = int(time.time())
    good = {"version": 80008, "services": "0000000000000855", "conntime": now - 3600, "synced_blocks": 500}

    class FakeNode:
        def call(self, method):
            if method == "getblockcount":
                return 505
            return [{"addr": "8.8.4.4:7328", "inbound": False, **good},
                    {"addr": "1.1.1.1:7328", "inbound": True, **good},
                    {"addr": "9.9.9.9:12345", "inbound": False, **good},
                    {"addr": "10.0.0.2:7328", "inbound": False, **good},
                    {"addr": "4.4.4.4:7328", "inbound": False, **good, "version": 0},                  # no handshake
                    {"addr": "4.4.4.5:7328", "inbound": False, **good, "conntime": now - 10},         # just connected
                    {"addr": "4.4.4.6:7328", "inbound": False, **good, "synced_blocks": 100},         # far behind
                    {"addr": "4.4.4.7:7328", "inbound": False, **good, "services": "0000000000000000"}]  # not a full node
    p = S.Peers(keep=3600)
    p.update_from_node(FakeNode(), 7328, allow_private=False)
    check([str(i) for i in p.pick(4, 10)] == ["8.8.4.4"],
          "only outbound, default-port, public, handshaken, long-connected, synced full nodes are served")

    print("[security review fixes]")
    anyq = parse_reply(r.answer(query("seed.smibcoin.com", S.T_ANY)))
    check(anyq["rcode"] == 0 and anyq["an"] == 1, f"ANY gets one record (RFC 8482), not a big answer ({anyq['an']})")
    r8 = S.Responder("seed.smibcoin.com", "ns.x", "h.x", peers)  # default answer count
    d = parse_reply(r8.answer(query("seed.smibcoin.com", S.T_A)))
    check(d["an"] <= 8 and d["len"] <= 200, f"default A answer is small ({d['an']} records, {d['len']} bytes)")
    dotted = struct.pack(">HHHHHH", 1, 0x100, 1, 0, 0, 0) + b"\x11seed.smibcoin.com\x00" + struct.pack(">HH", 1, 1)
    check(parse_reply(r.answer(dotted))["rcode"] == S.RC_FORMERR, "a label containing a dot: FORMERR")
    longname = struct.pack(">HHHHHH", 1, 0x100, 1, 0, 0, 0) + (b"\x3f" + b"a" * 63) * 5 + b"\x00" + struct.pack(">HH", 1, 1)
    check(parse_reply(r.answer(longname))["rcode"] == S.RC_FORMERR, "a name over 255 bytes: FORMERR")
    same16 = S.Peers(keep=3600, static=[])
    for i in range(10):
        same16.seen[ipaddress.ip_address(f"8.9.{i}.1")] = time.time()
    check(len(same16.pick(4, 10)) == 2, "at most 2 addresses from one /16 per answer")
    same16.seen = {ip: time.time() - 7200 for ip in same16.seen}
    same16.keep = 3600
    check(same16.pick(4, 10) == [], "stale addresses expire even when the node can't be reached")
    rl = S.RateLimit(rate=10, burst=20)
    allowed = sum(rl.allow("203.0.113.5") for _ in range(100))
    check(allowed == 20, f"100 instant queries from one source: {allowed} answered (burst 20)")
    check(rl.allow("203.0.113.77") is False, "same /24: shares the limit")
    check(rl.allow("198.51.100.1") is True, "another network: not affected")


def live_test(src):
    print("[live: two regtest nodes + seeder + dig]")
    tmp = tempfile.mkdtemp(prefix="smib-seeder-test-")
    da, db = os.path.join(tmp, "a"), os.path.join(tmp, "b")
    os.makedirs(da)
    os.makedirs(db)
    smibd, cli = os.path.join(src, "smibd"), os.path.join(src, "smib-cli")
    run = lambda *a: subprocess.run(a, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run(smibd, "-regtest", f"-datadir={da}", "-rpcport=18632", "-port=18544", "-bind=127.0.0.1", "-listen=1", "-daemon")
    run(smibd, "-regtest", f"-datadir={db}", "-rpcport=18633", "-port=18634", "-listen=0", "-connect=127.0.0.1:18544", "-daemon")
    seeder = None
    try:
        for _ in range(60):
            out = subprocess.run([cli, "-regtest", f"-datadir={db}", "-rpcport=18633", "getconnectioncount"],
                                 capture_output=True, text=True)
            if out.returncode == 0 and out.stdout.strip() not in ("", "0"):
                break
            time.sleep(1)
        check(out.stdout.strip() not in ("", "0"), "node B connected out to node A")
        port = 15353
        seeder = subprocess.Popen([sys.executable, os.path.join(HERE, "seeder.py"), "--zone", "seed.test", "--ns", "ns.test",
                                   "--network", "regtest", "--datadir", os.path.join(db, "regtest"),
                                   "--rpc-url", "http://127.0.0.1:18633", "--port", str(port), "--listen", "127.0.0.1",
                                   "--allow-private", "--interval", "2", "--min-conn-age", "0"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        answer = ""
        for _ in range(20):
            time.sleep(1)
            answer = subprocess.run(["dig", "@127.0.0.1", "-p", str(port), "seed.test", "A", "+short", "+time=2", "+tries=1"],
                                    capture_output=True, text=True).stdout.strip()
            if answer:
                break
        check(answer == "127.0.0.1", f"dig seed.test A -> {answer!r} (node A's address)")
        full = subprocess.run(["dig", "@127.0.0.1", "-p", str(port), "seed.test", "NS", "+time=2", "+tries=1"],
                              capture_output=True, text=True).stdout
        check("status: NOERROR" in full and "flags: qr aa" in full and "ns.test." in full, "dig NS: NOERROR, authoritative")
        nx = subprocess.run(["dig", "@127.0.0.1", "-p", str(port), "nope.seed.test", "A", "+time=2", "+tries=1"],
                            capture_output=True, text=True).stdout
        check("status: NXDOMAIN" in nx, "dig other name: NXDOMAIN")
    finally:
        if seeder:
            seeder.terminate()
        for d, port in ((da, 18632), (db, 18633)):
            subprocess.run([cli, "-regtest", f"-datadir={d}", f"-rpcport={port}", "stop"], capture_output=True)
        time.sleep(3)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unit_tests()
    if "--live" in sys.argv:
        live_test(os.path.abspath(os.path.join(HERE, "../../src")))
    print()
    print("ALL PASSED" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
    sys.exit(1 if fails else 0)
