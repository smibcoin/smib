#!/usr/bin/env python3
"""Test (and demo) of the pool website.

    contrib/smib-bridge/testnet.sh start          # the 2-node testnet must be running
    python3 contrib/smib-bridge/pool_site_test.py [--keep]

Writes 24 h of demo data (share log: 3 miners, one rig that went offline, blocks with lucky and unlucky rounds;
payouts database: matured/immature credits, a finished and a pending payout), starts a pool on it
(stratum 17390, site http://127.0.0.1:17391/), and checks every page and API answer, including privacy (no other
miner's full address in public answers) and the security headers. --keep leaves the pool running for a look in
a browser (stop it with Ctrl+C).
"""
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import payouts  # noqa: E402

SITE, STRATUM = 17391, 17390
# Demo addresses (cashaddr letters only: no 1, b, i, o)
A = "smibtest:nqtsq5g5" + "a7" * 18
B = "smibtest:nqtsq5g5" + "c9" * 18
C = "smibtest:nqtsq5g5" + "d4" * 18
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def demo_data(tmp):
    rnd = random.Random(7)
    now = time.time()
    share_log = os.path.join(tmp, "shares.jsonl")
    lines, blocks = [], []
    t = now - 24 * 3600
    rigs = [(A + ".matchbox", 1.2e9), (A + ".rig2", 0.8e9), (B + ".gpu1", 0.5e9), (C + ".a21", 2.0e9)]
    diff, bdiff = 2.5, 300.0
    next_block = t + 2.5 * 3600
    height = 1000
    while t < now:
        for w, hs in rigs:
            if w.endswith(".rig2") and t > now - 2400:
                continue  # rig2 went offline 40 minutes ago
            if rnd.random() < hs * 30 / (diff * 2**32):
                lines.append({"t": round(t, 3), "worker": w, "diff": diff, "achieved": diff * 1.5, "height": height,
                              "job": "1", "block": False})
        if t >= next_block:
            w = rnd.choice(rigs)[0]
            lines.append({"t": round(t, 3), "worker": w, "diff": diff, "achieved": bdiff * 1.1, "height": height,
                          "job": "1", "block": True, "bdiff": bdiff})
            blocks.append((height, t, w))
            height += rnd.randint(3, 9)
            next_block = t + rnd.uniform(1.0, 5.0) * 3600
        t += 30
    lines.append('{"t": 1, "worker": "broken')  # a damaged line must be skipped
    with open(share_log, "w") as f:
        for x in lines:
            f.write((x if isinstance(x, str) else json.dumps(x)) + "\n")
    db_path = os.path.join(tmp, "pool.db")
    db = sqlite3.connect(db_path)
    db.executescript(payouts.SCHEMA)
    for i, (h, bt, w) in enumerate(blocks):
        status = "mature" if i < len(blocks) - 3 else "immature" if i < len(blocks) - 1 else "orphan"
        db.execute("INSERT INTO blocks VALUES (?,?,?,?,?,?,?,?,?,?)", (h, "h" * 64, "c" * 64, 1000000000, 20000000,
                                                                      status, bt, w, 600.0, now))
        db.execute("INSERT INTO credits VALUES (?,?,?,?)", (h, A, 300000000, 1.0))
        db.execute("INSERT INTO credits VALUES (?,?,?,?)", (h, B, 100000000, 1.0))
    db.execute("INSERT INTO payouts (t, address, amount, txid) VALUES (?,?,?,?)", (now - 7200, A, 150000000, "ab" * 32))
    db.execute("INSERT INTO payouts (t, address, amount, txid) VALUES (?,?,?,?)", (now - 60, A, 50000000, "pending:1:2"))
    db.commit()
    db.close()
    return share_log, db_path, blocks


def counter_test(tmp):
    """More blocks than the recent-blocks list keeps: totals must still count all of them."""
    import stats_page
    print("[block counters]")
    now = time.time()
    n_old, n_new = 150, stats_page.MAX_BLOCKS + 100   # 150 blocks older than a day, 300 in the last day
    path = os.path.join(tmp, "many-blocks.jsonl")
    with open(path, "w") as f:
        for i in range(n_old + n_new):
            t = now - 2 * 86400 + i * 60 if i < n_old else now - 86400 + 60 + (i - n_old) * 60
            f.write(json.dumps({"t": t, "worker": "smibtest:counter.rig", "diff": 1.0, "block": True,
                                "height": i + 1, "achieved": 2.0, "bdiff": 1.0}) + "\n")
    st = stats_page.Stats(path)
    check(len(st.blocks) == stats_page.MAX_BLOCKS, f"recent list capped at {stats_page.MAX_BLOCKS} ({len(st.blocks)})")
    check(st.blocks_found == n_old + n_new, f"total counts every block ({st.blocks_found} of {n_old + n_new})")
    got = st.blocks_since(now - 86400)
    check(got == n_new, f"24 h count is not capped ({got} of {n_new})")


def get(path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{SITE}{path}", timeout=15) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def main():
    keep = "--keep" in sys.argv
    tmp = tempfile.mkdtemp(prefix="smib-pool-site-")
    share_log, db_path, blocks = demo_data(tmp)
    pool = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "echelon_bridge.py"), "--listen", "127.0.0.1",
                             "--port", str(STRATUM), "--stats-port", str(SITE), "--share-log", share_log,
                             "--payout-db", db_path, "--public-stratum-url", "stratum+tcp://pool.smibcoin.com:7350",
                             "--explorer-url", "https://explorer.smibcoin.com", "--min-payout", "1000"],
                            stdout=open(os.path.join(tmp, "pool.log"), "w"), stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            try:
                if get("/api/pool")[0] == 200:
                    break
            except OSError:
                time.sleep(1)
        print("[pages]")
        for path, ctype in (("/", "text/html"), ("/app.js", "text/javascript"), ("/style.css", "text/css"),
                            ("/logo.png", "image/png")):
            st, body, hdr = get(path)
            check(st == 200 and hdr.get("Content-Type", "").startswith(ctype) and body, f"{path} served as {ctype}")
        st, body, hdr = get("/")
        csp = hdr.get("Content-Security-Policy", "")
        check("script-src 'self'" in csp and "unsafe-inline" not in csp and "default-src 'none'" in csp,
              "strict CSP: own scripts only, no inline")
        check(b"<script>" not in body.replace(b'<script src="/app.js" defer></script>', b""), "no inline script in the page")

        print("[api]")
        p = json.loads(get("/api/pool")[1])
        check(p["pool"]["stratum_url"] == "stratum+tcp://pool.smibcoin.com:7350", "stratum URL for the setup helper")
        check(p["pool"]["blocks_total"] == len(blocks), f"blocks found ({p['pool']['blocks_total']} of {len(blocks)})")
        check(p["network"]["height"] is not None and p["network"]["difficulty"] > 0, "network stats from the node")
        check(p["round"]["work"] > 0 and p["round"]["effort"] is not None, f"round effort {p['round']['effort']:.3g}")
        check(p["last_block"] and p["last_block"]["finder"].endswith("…" + p["last_block"]["finder"][-2:]),
              "banner block finder is shortened")
        h = json.loads(get("/api/hashrate")[1])
        check(250 <= len(h["pool"]) <= 290 and max(v for _, v in h["pool"]) > 1e9,
              f"24 h hashrate history ({len(h['pool'])} buckets, peak {max(v for _, v in h['pool']) / 1e9:.1f} GH/s)")
        day_blocks = [t for _, t, _ in blocks if t >= time.time() - 86400]
        check(sorted(h.get("blocks", [])) == sorted(round(t) for t in day_blocks),
              f"chart block markers: the pool's blocks of the last 24 h ({len(h.get('blocks', []))})")
        # the newest complete bucket with shares in it (depending on the time of day, a bucket boundary can leave the
        # one right before the current bucket empty, which made this check divide by zero)
        last_full = next((v for _, v in reversed(h["pool"][:-1]) if v > 0), 1.0)
        check(0.33 < p["pool"]["hashrate"] / last_full < 3,
              f"current hashrate right after a restart matches the chart ({p['pool']['hashrate'] / 1e9:.2f} vs "
              f"{last_full / 1e9:.2f} GH/s)")
        check(p["pool"]["miners"] == p["pool"]["workers_online"] and p["pool"]["miners"] > 0,
              f"'Miners online' counts active rigs, not connections ({p['pool']['miners']} rigs, "
              f"{p['pool']['connections']} connections)")
        sh, nw = p["pool"]["share_of_network"], p["network"]
        check(sh is not None and 0 <= sh <= 1.0, f"share of network is capped at 100% ({sh})")
        check(nw["difficulty"] > 0 and abs(nw["hashrate"] - nw["difficulty"] * 2**32 / nw["block_time"]) < 1,
              "network hashrate still comes from the difficulty (owner's choice: shows whether difficulty has settled)")
        bl = json.loads(get("/api/blocks")[1])["blocks"]
        check(bl and all(b["effort"] is not None for b in bl), "every block has an effort (luck)")
        check({b["status"] for b in bl} >= {"mature", "immature", "orphan"}, "block statuses from the payouts db")
        check(all(b.get("finder") and "…" in b["finder"] for b in bl), "every block shows its (shortened) finder")
        mat = json.loads(get("/api/blocks/mature")[1])["blocks"]
        check(mat and all(b["status"] == "mature" and b.get("finder") for b in mat)
              and [b["height"] for b in mat] == sorted((b["height"] for b in mat), reverse=True),
              f"/api/blocks/mature lists only matured blocks, newest first, with finder ({len(mat)})")
        top = json.loads(get("/api/top")[1])["miners"]
        check(len(top) == 3 and top[0]["hashrate"] > top[-1]["hashrate"], "top miners sorted by 24 h hashrate")
        public = (get("/api/pool")[1] + get("/api/blocks")[1] + get("/api/blocks/mature")[1] + get("/api/top")[1]
                  + get("/api/hashrate")[1])
        check(not any(a.encode() in public for a in (A, B, C)), "no full address of any miner in public answers")

        print("[my miner]")
        m = json.loads(get("/api/miner/" + A)[1])
        st, body, _ = get("/api/miner/" + A.replace(":", "%3A"))  # what the page's encodeURIComponent sends
        check(st == 200 and json.loads(body)["rigs"], "address with ':' encoded as %3A (as browsers send it)")
        states = {r["rig"]: r["state"] for r in m["rigs"]}
        check(states == {"matchbox": "online", "rig2": "offline"}, f"rigs and offline warning ({states})")
        db = sqlite3.connect(db_path)
        mature = db.execute("SELECT SUM(c.amount) FROM credits c JOIN blocks b ON b.height=c.height "
                            "WHERE c.address=? AND b.status='mature'", (A,)).fetchone()[0]
        db.close()
        check(abs(m["balance"]["payable"] - (mature - 200000000) / 100) < 0.01 and m["balance"]["paid"] == 2000000,
              f"balance from the payouts db (payable {m['balance']['payable']:,.2f}, paid {m['balance']['paid']:,.2f})")
        check([p["pending"] for p in m["payouts"]] == [True, False], "payout history incl. one still sending")
        check(len(m["history"]) > 250 and m["hashrate"] > 0, "own hashrate and history")
        unknown = json.loads(get("/api/miner/smibtest:nqtsq5g5" + "e8" * 18)[1])
        check(unknown["known"] is False and unknown["rigs"] == [], "unknown address: empty, marked unknown")
        st, body, _ = get("/api/miner/%3Cscript%3E")
        check(st == 400, "not an address: 400")
        st, _, _ = get("/api/nope")
        check(st == 404, "unknown path: 404")
        if keep:
            print(f"\npool site running at http://127.0.0.1:{SITE}/  (look up {A})  Ctrl+C to stop")
            pool.wait()
    finally:
        pool.terminate()
        pool.wait(10)
        log = open(os.path.join(tmp, "pool.log")).read()
        check("Traceback" not in log, "no tracebacks in the pool log")
    counter_test(tmp)
    print()
    print("ALL PASSED" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
