#!/usr/bin/env python3
"""End-to-end test of the SMIB explorer against a throwaway regtest node.

    python3 contrib/smib-explorer/explorer_test.py [path/to/src]

Starts smibd -regtest in a temp dir, mines blocks, makes payments, indexes, and checks the index
against the node (block hashes, every output's spent/unspent state via gettxout, the UTXO total
via gettxoutsetinfo). Then forces a reorg (invalidateblock + a different chain) and checks again,
and finally fetches every kind of page and API answer from the web server.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import explorer as X  # noqa: E402

SRC = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "../../src"))
RPCPORT, P2PPORT = 18612, 18611
fails = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        fails.append(what)


def cli(datadir, *args):
    out = subprocess.run([os.path.join(SRC, "smib-cli"), "-regtest", f"-datadir={datadir}", f"-rpcport={RPCPORT}",
                          *map(str, args)], capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(f"smib-cli {args}: {out.stderr.strip()}")
    return out.stdout.strip()


def mine(datadir, n, addr):
    for _ in range(n):  # one per call: regtest generate with a big count can stop early
        cli(datadir, "generatetoaddress", 1, addr)


def consistency(ix, node, label):
    print(f"[{label}]")
    tip = node.call("getblockcount")
    check(ix.db_tip() == tip, f"indexed tip {ix.db_tip()} == node tip {tip}")
    bad = [h for h in range(tip + 1) if ix.hash_at(h) != node.call("getblockhash", h)]
    check(not bad, f"all {tip + 1} block hashes match the node" + (f" (mismatch at {bad[:5]})" if bad else ""))
    # Zero-value outputs without an address (every coinbase's OP_RETURN data, the genesis outputs) can never
    # be spent, so the node keeps them out of its UTXO set: skip those.
    rows = ix.db.execute("SELECT outpoint, value, spent_by FROM outputs WHERE NOT (value=0 AND address IS NULL)").fetchall()
    wrong = []
    for r in rows:
        txo = node.call("gettxout", r["outpoint"], -1, False)
        if (txo is None) != (r["spent_by"] is not None):
            wrong.append(r["outpoint"])
        elif txo is not None and X.to_sat(txo["value"]) != r["value"]:
            wrong.append(r["outpoint"])
    check(not wrong, f"spent/unspent state and value of all {len(rows)} outputs match gettxout"
          + (f" ({len(wrong)} wrong, e.g. {wrong[0]})" if wrong else ""))
    for op in wrong[:3]:
        r = ix.db.execute("SELECT o.*, t.coinbase FROM outputs o JOIN txs t ON t.idem=o.idem WHERE outpoint=?", (op,)).fetchone()
        print("       db:  ", dict(r))
        print("       node:", node.call("gettxout", op, -1, False))
    unspent = ix.db.execute("SELECT COALESCE(SUM(value),0) FROM outputs WHERE spent_by IS NULL").fetchone()[0]
    info = node.call("gettxoutsetinfo")
    total = X.to_sat(info.get("total_amount", 0))
    check(unspent == total, f"UTXO total {X.fmt_smib(unspent)} == node's gettxoutsetinfo {X.fmt_smib(total)}")
    orphans = ix.db.execute("SELECT COUNT(*) FROM txs WHERE height > ?", (tip,)).fetchone()[0]
    check(orphans == 0, "no transactions above the tip")


def get(base, path):
    try:
        with urllib.request.urlopen(base + path, timeout=30) as r:
            return r.status, r.read().decode(), dict(r.headers)
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode(), dict(err.headers)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def main():
    tmp = tempfile.mkdtemp(prefix="smib-explorer-test-")
    datadir = os.path.join(tmp, "node")
    os.makedirs(datadir)
    print(f"node: {SRC}/smibd, data {datadir}")
    subprocess.run([os.path.join(SRC, "smibd"), "-regtest", f"-datadir={datadir}", f"-rpcport={RPCPORT}",
                    f"-port={P2PPORT}", "-listen=0", "-connect=0", "-daemon"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # not a pipe: the daemon keeps it open
    try:
        for _ in range(60):
            try:
                cli(datadir, "getblockcount")
                break
            except RuntimeError:
                time.sleep(1)
        node = X.Node(f"http://127.0.0.1:{RPCPORT}", os.path.join(datadir, "regtest", ".cookie"))
        A, B, C = (cli(datadir, "getnewaddress") for _ in range(3))
        mine(datadir, 105, A)
        pay = [cli(datadir, "sendtoaddress", B, amt) for amt in ("1234.56", "100", "10")]
        mine(datadir, 1, A)
        pay.append(cli(datadir, "sendtoaddress", C, "500"))  # spends change from the earlier payments' block
        mine(datadir, 1, A)

        db_path = os.path.join(tmp, "explorer.db")
        ix = X.Indexer(node, db_path)
        # First sync on a separate thread, as the real service does (catches thread-affinity bugs).
        th = threading.Thread(target=lambda: [None for _ in iter(lambda: ix.sync_once(max_blocks=50), 0)])
        th.start()
        th.join()
        check(ix.status.get("error") is None and ix.db_tip() >= 0, "indexer works from a background thread")
        consistency(ix, node, "after first sync")
        # B is the node wallet's own address, so later payments may spend B's coins: ask the node.
        want_b = sum(X.to_sat(u["amount"]) for u in node.call("listunspent", 1, 9999999, [B]))
        bal_b = ix.db.execute("SELECT COALESCE(SUM(value),0) FROM outputs WHERE address=? AND spent_by IS NULL", (B,)).fetchone()[0]
        check(bal_b == want_b, f"address B balance {X.fmt_smib(bal_b)} == node's listunspent {X.fmt_smib(want_b)}")
        rec_b = ix.db.execute("SELECT SUM(value) FROM outputs WHERE address=?", (B,)).fetchone()[0]
        check(rec_b == 134456, f"address B total received {X.fmt_smib(rec_b or 0)} == 1,344.56")
        n_b = ix.db.execute("SELECT COUNT(*) FROM addr_tx WHERE address=?", (B,)).fetchone()[0]
        check(n_b == 3, f"address B has 3 transactions (got {n_b})")

        # ---- reorg: drop the last 3 blocks, mine a different (longer) chain
        tip = node.call("getblockcount")
        node.call("invalidateblock", node.call("getblockhash", tip - 2))
        check(node.call("getblockcount") == tip - 3, "node rolled back 3 blocks")
        mine(datadir, 5, C)  # the dropped payments go back to the txpool and get mined again here
        while ix.sync_once(max_blocks=50):
            pass
        consistency(ix, node, "after reorg")
        stale = ix.db.execute("SELECT COUNT(*) FROM outputs o JOIN txs t ON t.idem=o.idem WHERE t.height != o.height").fetchone()[0]
        check(stale == 0, "every output's height matches its transaction's")
        for txidem in pay:
            row = ix.db.execute("SELECT height FROM txs WHERE idem=?", (txidem,)).fetchone()
            in_pool = txidem in [t for t in node.call("getrawtxpool")] if row is None else False
            check(row is not None or in_pool, f"payment {txidem[:12]}… re-mined after the reorg (or back in the txpool)")

        # ---- a reorg in the MIDDLE of a sync (security review E1): the node switches chains between two
        # blocks of one indexing batch. The index must not keep the stale block underneath.
        print("[reorg during a sync]")
        mine(datadir, 4, A)
        target = ix.db_tip() + 2
        real_call = X.Node.call.__get__(node)
        hooked = {"done": False}

        def call_with_reorg(method, *params):
            if method == "getblockhash" and params and params[0] == target and not hooked["done"]:
                hooked["done"] = True
                real_call("invalidateblock", real_call("getblockhash", target - 1))
                mine(datadir, 6, C)
            return real_call(method, *params)

        node.call = call_with_reorg
        while ix.sync_once(max_blocks=50):
            pass
        del node.call
        check(hooked["done"], "the chain was switched in the middle of the batch")
        consistency(ix, node, "after a reorg in the middle of a sync")

        # ---- web
        ex = X.Explorer(node, db_path, ix, "regtest")
        srv = X.Server(("127.0.0.1", 0), X.make_handler(ex))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        print("[web]", base)
        h = node.call("getblockcount")
        bh = node.call("getblockhash", h)
        st, body, hdr = get(base, "/")
        check(st == 200 and f"{h:,}" in body and "Latest blocks" in body, "home page")
        check("script-src" not in hdr.get("Content-Security-Policy", "x") and "default-src 'none'" in hdr.get("Content-Security-Policy", ""),
              "strict CSP header")
        st, body, _ = get(base, f"/block/{h}")
        check(st == 200 and bh in body, "block page by height")
        st, body, _ = get(base, f"/block/{bh}")
        check(st == 200 and f"Block {h:,}" in body, "block page by hash")
        idem = pay[0]
        txid = ix.db.execute("SELECT txid FROM txs WHERE idem=?", (idem,)).fetchone()
        st, body, _ = get(base, f"/tx/{idem}")
        check(st == 200 and B in body and "1,234.56" in body, "transaction page by idem shows recipient and amount")
        if txid:
            st, body, _ = get(base, f"/tx/{txid[0]}")
            check(st == 200 and idem in body, "transaction page by txid")
        st, body, _ = get(base, f"/address/{B}")
        want_b = sum(X.to_sat(u["amount"]) for u in node.call("listunspent", 1, 9999999, [B]))
        check(st == 200 and "1,344.56" in body and f"{X.fmt_smib(want_b)} SMIB" in body,
              "address page shows total received and the balance")
        st, body, _ = get(base, f"/api/address/{B}")
        check(st == 200 and json.loads(body)["balance"] == want_b, "API address balance matches the node")
        st, body, _ = get(base, "/api/stats")
        check(st == 200 and json.loads(body)["indexed_height"] == h, "API stats")
        hv = json.loads(body)["halving"]
        tipb = ix.db.execute("SELECT reward, fees FROM blocks WHERE height=?", (h,)).fetchone()
        check(hv["height"] == (h // 150 + 1) * 150 and hv["blocks_left"] == hv["height"] - h
              and X.subsidy(h, 150) == tipb[0] - tipb[1] and hv["reward_after_sat"] * 2 == X.subsidy(hv["height"] - 1, 150),
              "halving: next height, blocks left, and reward match the chain")
        st, body, _ = get(base, "/")
        check(st == 200 and "Next halving" in body and f'{hv["blocks_left"]:,}</strong> blocks to go' in body,
              "home page shows the halving countdown")
        opener = urllib.request.build_opener(NoRedirect)
        try:
            opener.open(base + f"/search?q={h}")
            check(False, "search by height redirects")
        except urllib.error.HTTPError as err:
            check(err.code == 302 and err.headers["Location"] == f"/block/{h}", "search by height redirects to the block")
        st, body, _ = get(base, "/search?q=%3Cscript%3Ealert(1)%3C%2Fscript%3E")
        check(st == 404 and "<script>" not in body and "&lt;script&gt;" in body, "search text is HTML-escaped")
        st, body, _ = get(base, "/tx/" + "0" * 64)
        check(st == 404, "unknown transaction is a 404")
        st, body, _ = get(base, "/address/smib:notanaddress!")
        check(st == 404, "invalid address is a 404")
        unconf = cli(datadir, "sendtoaddress", C, "42")
        st, body, _ = get(base, f"/tx/{unconf}")
        check(st == 200 and "unconfirmed" in body and "42.00" in body, "unconfirmed (txpool) transaction page")

        print("[web attacks]")
        st, _, _ = get(base, "/block/%C2%B2")
        check(st == 404, "/block/² (a digit-like character): 404, not a crash")
        st, _, _ = get(base, f"/address/{B}%0A")
        check(st == 404, "address with a trailing newline: 404")
        st, body, _ = get(base, f"/address/{B}?page=99999999999999999999")
        check(st == 200, "huge page number: clamped, 200")
        st, body, hdr = get(base, "/api/tx/zzz")
        check(st == 404 and hdr.get("Content-Type", "").startswith("application/json"), "API not-found answer is JSON")
        node.cookie_file = "/nonexistent-dir/.cookie"  # the node is "down": RPC calls fail
        st, body, _ = get(base, f"/tx/{idem}")
        check(st == 500 and "nonexistent" not in body and "cookie" not in body.lower(),
              "node failure: generic error page, no paths or internals")
        st, body, hdr = get(base, f"/api/tx/{idem}")
        check(st == 500 and json.loads(body) == {"error": "internal error"}, "node failure on the API: JSON error")
        node.cookie_file = os.path.join(datadir, "regtest", ".cookie")
        idle = [socket.create_connection(("127.0.0.1", srv.server_address[1])) for _ in range(70)]
        time.sleep(1)
        threads = threading.active_count()
        check(threads <= 64 + 10, f"70 idle connections: at most 64 handler threads ({threads} threads)")
        time.sleep(17)  # the 15 s socket timeout frees the slots
        st, _, _ = get(base, "/")
        check(st == 200, "after the idle connections time out, pages work again")
        for s in idle:
            s.close()
        srv.shutdown()
    finally:
        try:
            cli(datadir, "stop")
            time.sleep(2)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    print("ALL PASSED" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
