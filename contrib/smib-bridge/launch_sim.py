#!/usr/bin/env python3
"""Simulate SMIB launch difficulty with Nexa's ASERT formula.

Compares the current rules (ASERT anchored at genesis: minimum difficulty,
genesis timestamp, 2-day half-life) with proposed launch rules (anchor at a
chosen launch time and launch difficulty, shorter half-life).
Reports the first 24 h: blocks mined vs the 720 expected, coins issued, and the
difficulty reached. Difficulty units are smibd's ("diff 1" = 2^32 hashes).
"""
import math, random

SPACING = 120
REWARD = 10_000_000
MAINNET_MIN_DIFF = 2**24 / 2**32          # powLimit bits 0x1e010000 -> 2^24 hashes/block


def asert_diff(anchor_diff, anchor_time, anchor_height, prev_time, prev_height, half_life, min_diff):
    # new_target = ref_target * 2^((time_diff - spacing*(height_diff+1)) / half_life); difficulty is 1/target
    exponent = ((prev_time - anchor_time) - SPACING * (prev_height - anchor_height + 1)) / half_life
    return max(min_diff, anchor_diff / 2 ** exponent)


def simulate(hashrate, anchor_diff, anchor_time, half_life, launch_time, hours=24, seed=1):
    rng = random.Random(seed)
    t, h, prev_time = launch_time, 0, launch_time
    blocks = []
    while t < launch_time + hours * 3600 and h < 2_000_000:
        d = asert_diff(anchor_diff, anchor_time, 0, prev_time, h, half_life, MAINNET_MIN_DIFF)
        t += rng.expovariate(hashrate / (d * 2**32))
        h += 1
        prev_time = t
        blocks.append((t - launch_time, d))
    return blocks


def summarize(name, blocks, hashrate):
    ideal = hashrate * SPACING / 2**32
    n = len(blocks)
    first_hour = sum(1 for b in blocks if b[0] < 3600)
    caught = next((i for i, b in enumerate(blocks) if b[1] >= ideal * 0.5), None)
    caught_txt = (f"block {caught} after {blocks[caught][0]/60:.0f} min") if caught is not None else "not within 24 h"
    print(f"  {name:44s} blocks/24h={n:>7,}  (720 ideal)  first hour={first_hour:>6,}  "
          f"coins={n*REWARD/1e9:>8.1f}B  reaches 50% of right difficulty: {caught_txt}")


if __name__ == "__main__":
    scenarios = [("1 Matchbox  (1.2 GH/s)", 1.2e9), ("small farm (50 GH/s)", 50e9), ("large farm (1 TH/s)", 1e12)]
    for label, H in scenarios:
        print(f"\n=== launch hashrate: {label}; right difficulty = {H*SPACING/2**32:,.1f} ===")
        # Current rules, launch right at the genesis timestamp
        summarize("current, launch at genesis time", simulate(H, MAINNET_MIN_DIFF, 0, 172800, 0), H)
        # Current rules, launch 30 days after the genesis timestamp
        summarize("current, launch 30 days after genesis", simulate(H, MAINNET_MIN_DIFF, 0, 172800, 30 * 86400), H)
        # Proposed: anchor at launch time with launch difficulty set for 10 GH/s, 2-hour half-life
        launch_d = 10e9 * SPACING / 2**32
        summarize("fix: launch diff for 10 GH/s, 2 h half-life", simulate(H, launch_d, 0, 7200, 0), H)
        summarize("fix: launch diff for 10 GH/s, 2 day half-life", simulate(H, launch_d, 0, 172800, 0), H)
        summarize("fix: min launch diff, 2 h half-life", simulate(H, MAINNET_MIN_DIFF, 0, 7200, 0), H)
