#!/usr/bin/env python3
"""Hand-checked tests of the PPLNS math in payouts.py (no node needed)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from payouts import pplns_split, split_reward, worker_address  # noqa: E402

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS " if ok else "FAIL ") + f"{label}: {got}" + ("" if ok else f"  (want {want})"))
    if not ok:
        fails.append(label)


S = [{"worker": "A.r", "diff": 1}, {"worker": "B.r", "diff": 1}, {"worker": "A.r", "diff": 2}, {"worker": "B.r", "diff": 1}]

# Window 3 ending at the last share: B 1 + A 2 = 3 (the first two shares fall outside)
check("window 3", pplns_split(S, 3, 3), ({"B.r": 1, "A.r": 2}, 3))
# Window 2.5: B 1, then only 1.5 of A's 2 counts
check("window 2.5 (partial oldest share)", pplns_split(S, 3, 2.5), ({"B.r": 1, "A.r": 1.5}, 2.5))
# Window bigger than the log: everything counts
check("window 100", pplns_split(S, 3, 100), ({"B.r": 2, "A.r": 3}, 5))
# Window ending at an earlier block share (index 1): later shares don't count
check("block at index 1", pplns_split(S, 1, 100), ({"B.r": 1, "A.r": 1}, 2))

# 1,000 sat reward, 2% fee: net 980; A 2/3 -> 653, B 1/3 -> 326; pool keeps 20 fee + 1 rounding = 21
check("split 2:1 with 2% fee", split_reward(1000, 0.02, {"A": 2, "B": 1}), ({"A": 653, "B": 326}, 21))
# 10,000,000 SMIB block = 1e9 sat, one miner: 98% to the miner
check("single miner", split_reward(10**9, 0.02, {"A": 1}), ({"A": 980_000_000}, 20_000_000))
# No fee, equal work: exact halves
check("no fee, 1:1", split_reward(1000, 0.0, {"A": 1, "B": 1}), ({"A": 500, "B": 500}, 0))
# Amounts never exceed the reward
amounts, kept = split_reward(999_999_999, 0.02, {"A": 1, "B": 1, "C": 1})
check("never overpays", sum(amounts.values()) + kept, 999_999_999)

check("worker -> address", worker_address("smibtest:nqtsq5g5abc.MeanGene1"), "smibtest:nqtsq5g5abc")
check("worker without rig", worker_address("smib:qq123"), "smib:qq123")

print("ALL PASSED" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)
