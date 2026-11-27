#!/usr/bin/env python3
"""
SMIB pool payouts (PPLNS), run next to echelon_bridge.py, e.g. every 10 minutes.

  1. Blocks: every share in the share log with "block": true is looked up on the node. It is ours if the
     block at that height has a coinbase the pool wallet owns (gettransaction works and says "generated").
     Otherwise it was orphaned or the node refused it, and nobody is credited.
  2. Split (PPLNS): walk back from the block share through the share log until the summed share difficulty
     reaches --window-factor x the block's difficulty ("the last N shares"). The last (oldest) share is
     counted only partly so the window is exact. Reward minus --fee is split by each address's work in the
     window. Everything is in satoshis (integers); rounding leftovers go to the pool with the fee.
  3. Maturity: credits become payable once the block's coinbase is mature (wallet category "generate";
     5,000 blocks on SMIB mainnet, 100 on testnet/regtest). If the block gets orphaned while immature, its
     credits are cancelled.
  4. Payment: an address whose payable balance is at least --min-payout gets paid with one sendmany for all
     such addresses. Only with --pay; without it, the script prints what it would do.

Worker names are "address.rig" (as typed into the miner); the part before the first "." is the payout
address. Workers whose address the node says is invalid are credited to "invalid:<worker>" and never paid
(their share of the reward stays in the pool wallet; see the report).

State is kept in a SQLite database (--db), so blocks are credited once and nothing is paid twice.
Python 3.9+ standard library only.
"""
import argparse
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from echelon_bridge import Node  # noqa: E402

COIN = 100  # SMIB has 2 decimal places (consensus/amount.h: COIN = 100)

SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks (
    height INTEGER PRIMARY KEY, hash TEXT, coinbase TEXT, reward INTEGER, fee INTEGER,
    status TEXT,              -- immature | mature | orphan | notours
    share_t REAL, worker TEXT, window REAL, updated REAL);
CREATE TABLE IF NOT EXISTS credits (
    height INTEGER, address TEXT, amount INTEGER, work REAL, PRIMARY KEY (height, address));
CREATE TABLE IF NOT EXISTS payouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, address TEXT, amount INTEGER, txid TEXT);
"""


def fmt(sat):
    return f"{sat / COIN:,.2f}"


def balances_from_db(db):
    """address -> [payable, immature, paid] in satoshis, from an open payouts database."""
    out = {}
    for a, status, amt in db.execute(
            "SELECT c.address, b.status, SUM(c.amount) FROM credits c JOIN blocks b ON b.height = c.height "
            "GROUP BY c.address, b.status"):
        p = out.setdefault(a, [0, 0, 0])
        if status == "mature":
            p[0] += amt
        elif status == "immature":
            p[1] += amt
    for a, amt in db.execute("SELECT address, SUM(amount) FROM payouts GROUP BY address"):
        p = out.setdefault(a, [0, 0, 0])
        p[0] -= amt
        p[2] += amt
    return out


def read_state(db_path):
    """Read-only view for the stats page: (balances, {height: status}, pool fee kept), or None if there is
    no payouts database yet."""
    path = os.path.expanduser(db_path)
    if not os.path.exists(path):
        return None
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        bal = balances_from_db(db)
        status = dict(db.execute("SELECT height, status FROM blocks").fetchall())
        fee = db.execute("SELECT COALESCE(SUM(fee),0) FROM blocks WHERE status IN ('mature','immature')").fetchone()[0]
        return bal, status, fee
    except sqlite3.Error:
        return None
    finally:
        db.close()


def worker_address(worker):
    return worker.split(".", 1)[0].strip()


def pplns_split(shares, block_index, window):
    """Work per worker in the PPLNS window ending at shares[block_index] (inclusive).
    shares: list of dicts with "worker" and "diff". Returns (dict worker -> work, total work)."""
    work = {}
    total = 0.0
    i = block_index
    while i >= 0 and total < window:
        d = min(shares[i]["diff"], window - total)  # the oldest share in the window may count only partly
        work[shares[i]["worker"]] = work.get(shares[i]["worker"], 0.0) + d
        total += d
        i -= 1
    return work, total


def split_reward(reward, fee_rate, work_by_address):
    """Integer satoshi split. Returns (dict address -> amount, pool fee incl. rounding leftovers)."""
    net = reward - int(reward * fee_rate)
    total = sum(work_by_address.values())
    amounts = {a: int(net * w / total) for a, w in work_by_address.items()} if total > 0 else {}
    return amounts, reward - sum(amounts.values())


class Payouts:
    def __init__(self, node, args):
        self.node = node
        self.args = args
        self.db = sqlite3.connect(os.path.expanduser(args.db))
        self.db.executescript(SCHEMA)
        self.valid = {}

    def canonical(self, address):
        """The node's canonical spelling of a valid address (so "SMIB:ABC" and "smib:abc" are one balance), or
        None if invalid. An RPC failure raises: a temporary node problem must not mark an address invalid."""
        if address not in self.valid:
            r = self.node.call("validateaddress", [address])
            self.valid[address] = r.get("address") or address if r.get("isvalid") else None
        return self.valid[address]

    def load_shares(self):
        shares = []
        with open(os.path.expanduser(self.args.share_log)) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:  # skip a damaged line (e.g. a partial last line after a crash) instead of stopping payouts
                    s = json.loads(line)
                    s["diff"], s["t"], s["worker"] = float(s["diff"]), float(s["t"]), str(s["worker"])
                except (ValueError, KeyError, TypeError):
                    print(f"skipping a damaged share-log line: {line[:80]!r}")
                    continue
                shares.append(s)
        return shares

    def our_coinbase(self, height):
        """(hash, coinbase txid, reward in satoshis, wallet category, difficulty) if the pool wallet owns the
        coinbase of the main-chain block at this height; None if it doesn't; "later" if the chain is not that
        long (right now). Other RPC failures raise, so a temporary node problem never cancels credits."""
        if height > self.node.call("getblockcount"):
            return "later"
        block = self.node.call("getblock", [self.node.call("getblockhash", [height])])
        coinbase = block["txid"][0]
        try:
            tx = self.node.call("gettransaction", [coinbase])
        except RuntimeError as e:  # the node answered: not a wallet transaction
            if "wallet" in str(e).lower() or "invalid" in str(e).lower():
                return None
            raise
        if not tx.get("generated"):
            return None
        mine = [d for d in tx.get("details", []) if d.get("category") in ("immature", "generate", "orphan")]
        if not mine:
            return None
        return block["hash"], coinbase, sum(int(d["satoshi"]) for d in mine), mine[0]["category"], block["difficulty"]

    def credit_new_blocks(self, shares):
        known = {h for (h,) in self.db.execute("SELECT height FROM blocks")}
        now = time.time()
        for i, s in enumerate(shares):
            if not s.get("block") or s.get("height") in known or now - s["t"] < self.args.settle:
                continue
            found = self.our_coinbase(s["height"])
            if found == "later":
                continue
            known.add(s["height"])  # a second block share at the same height (race, reorg) is handled once
            if found is None:
                self.db.execute("INSERT INTO blocks (height, status, share_t, worker, updated) VALUES (?,?,?,?,?)",
                                (s["height"], "notours", s["t"], s["worker"], now))
                print(f"block {s['height']}: not in the pool wallet (orphaned or refused by the node): no credits")
                continue
            bhash, coinbase, reward, category, difficulty = found
            window = self.args.window_factor * difficulty
            work, total = pplns_split(shares, i, window)
            by_address = {}
            for worker, w in work.items():
                key = self.canonical(worker_address(worker)) or f"invalid:{worker}"
                by_address[key] = by_address.get(key, 0.0) + w
            amounts, fee = split_reward(reward, self.args.fee, by_address)
            status = "mature" if category == "generate" else "immature"
            self.db.execute("INSERT INTO blocks VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (s["height"], bhash, coinbase, reward, fee, status, s["t"], s["worker"], window, now))
            for a, amt in amounts.items():
                self.db.execute("INSERT INTO credits VALUES (?,?,?,?)", (s["height"], a, amt, by_address[a]))
            print(f"block {s['height']} {bhash[:16]}: reward {fmt(reward)}, PPLNS window {window:.4g} "
                  f"(work counted {total:.4g}), pool fee {fmt(fee)}, {len(amounts)} address(es) credited")
        self.db.commit()

    def update_maturity(self):
        for height, coinbase in self.db.execute(
                "SELECT height, coinbase FROM blocks WHERE status = 'immature'").fetchall():
            try:
                tx = self.node.call("gettransaction", [coinbase])
                cats = {d.get("category") for d in tx.get("details", [])}
                conf = tx.get("confirmations", 0)
            except Exception as e:  # node down/restarting: try again next run, never cancel credits on an error
                print(f"block {height}: could not check maturity ({e}); will retry")
                continue
            if "generate" in cats:
                self.db.execute("UPDATE blocks SET status='mature', updated=? WHERE height=?", (time.time(), height))
                print(f"block {height}: matured, credits now payable")
            elif conf < 0 or "orphan" in cats:
                self.db.execute("UPDATE blocks SET status='orphan', updated=? WHERE height=?", (time.time(), height))
                self.db.execute("DELETE FROM credits WHERE height=?", (height,))
                print(f"block {height}: ORPHANED before maturity, credits cancelled")
        self.db.commit()

    def balances(self):
        """address -> (payable, immature, paid) in satoshis."""
        return balances_from_db(self.db)

    def pay(self):
        due = {a: b[0] for a, b in self.balances().items()
               if not a.startswith("invalid:") and b[0] >= self.args.min_payout * COIN}
        if not due:
            print("nothing to pay (no address has a mature balance of at least "
                  f"{self.args.min_payout:,} SMIB)")
            return
        print("payout plan: " + ", ".join(f"{a} {fmt(v)}" for a, v in due.items()))
        if not self.args.pay:
            print("DRY RUN: nothing sent (use --pay to send)")
            return
        amounts = {a: f"{v / COIN:.2f}" for a, v in due.items()}
        # Record the payout as pending BEFORE sending: pending rows count as paid, so a crash, a timeout or an
        # overlapping run can never pay the same balance twice. The batch id goes into the wallet comment so a
        # pending batch can be matched to (or proven absent from) the wallet by hand.
        batch = f"pending:{int(time.time())}:{os.getpid()}"
        now = time.time()
        for a, v in due.items():
            self.db.execute("INSERT INTO payouts (t, address, amount, txid) VALUES (?,?,?,?)", (now, a, v, batch))
        self.db.commit()
        try:
            txid = self.node.call("sendmany", ["", amounts, 1, f"SMIB pool payout {batch}"])
        except RuntimeError as e:  # the node answered with an error: nothing was sent
            self.db.execute("DELETE FROM payouts WHERE txid=?", (batch,))
            self.db.commit()
            print(f"payout NOT sent, node refused it: {e}")
            return
        except Exception as e:  # timeout / connection lost: unknown whether it was sent
            print(f"!!! payout batch {batch} state UNKNOWN ({e}). It stays recorded as paid. Check the wallet "
                  f"(listtransactions) for the comment 'SMIB pool payout {batch}'. If it is NOT there, delete it with:\n"
                  f"    sqlite3 {self.args.db} \"DELETE FROM payouts WHERE txid='{batch}'\"\n"
                  f"If it IS there, replace '{batch}' with the real txid.")
            return
        self.db.execute("UPDATE payouts SET txid=? WHERE txid=?", (txid, batch))
        self.db.commit()
        print(f"PAID {len(due)} address(es) in transaction {txid}")

    def report(self):
        rows = sorted(self.balances().items())
        print(f"{'address':66} {'payable':>16} {'immature':>16} {'paid':>16}")
        for a, (p, im, paid) in rows:
            print(f"{a[:66]:66} {fmt(p):>16} {fmt(im):>16} {fmt(paid):>16}")
        fee = self.db.execute("SELECT COALESCE(SUM(fee),0) FROM blocks WHERE status IN ('mature','immature')").fetchone()[0]
        counts = dict(self.db.execute("SELECT status, COUNT(*) FROM blocks GROUP BY status").fetchall())
        print(f"pool fee + rounding kept by the pool wallet: {fmt(fee)}   blocks: {counts}")


def main():
    p = argparse.ArgumentParser(description="SMIB pool PPLNS payouts")
    p.add_argument("--rpc-url", default="http://127.0.0.1:7329", help="smibd RPC URL (SMIB testnet: 7329)")
    p.add_argument("--datadir", default=os.path.expanduser("~/.smib/testnet"), help="node data dir holding .cookie")
    p.add_argument("--rpc-user"), p.add_argument("--rpc-password")
    p.add_argument("--share-log", default="~/smib-shares.jsonl")
    p.add_argument("--db", default="~/smib-pool.db")
    p.add_argument("--fee", type=float, default=0.02, help="pool fee as a fraction (default 0.02 = 2%%)")
    p.add_argument("--window-factor", type=float, default=2.0,
                   help="PPLNS window = this x block difficulty, in share-difficulty units (default 2)")
    p.add_argument("--min-payout", type=float, default=1000, help="minimum payout in SMIB (default 1,000)")
    p.add_argument("--settle", type=float, default=60,
                   help="ignore block shares younger than this many seconds, so the node has processed the block")
    p.add_argument("--pay", action="store_true", help="actually send payments (default: dry run)")
    args = p.parse_args()

    # One run at a time (a cron/service run overlapping a manual one could otherwise pay twice).
    import fcntl
    lock = open(os.path.expanduser(args.db) + ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("another payouts.py run is in progress (lock held): not running")
    node = Node(args.rpc_url, os.path.join(args.datadir, ".cookie"), args.rpc_user, args.rpc_password)
    po = Payouts(node, args)
    shares = po.load_shares()
    po.credit_new_blocks(shares)
    po.update_maturity()
    po.pay()
    po.report()


if __name__ == "__main__":
    main()
