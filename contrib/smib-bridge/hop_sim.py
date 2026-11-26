#!/usr/bin/env python3
"""Hash-hopping scenario: a 1 TH/s farm mines SMIB for 6 h (from a chain already at the
right difficulty for 1.2 GH/s), then leaves; only a 1.2 GH/s Matchbox remains.
How long until blocks come every ~2 min again, for different ASERT half-lives?"""
import random
from launch_sim import asert_diff, SPACING, MAINNET_MIN_DIFF

def run(half_life, seed=3):
    rng = random.Random(seed)
    base = 1.2e9
    d0 = base * SPACING / 2**32
    t, h, prev = 0.0, 0, 0.0
    log = []
    while t < 14 * 86400:
        H = 1e12 if t < 6 * 3600 else base
        d = asert_diff(d0, 0, 0, prev, h, half_life, MAINNET_MIN_DIFF)
        dt = rng.expovariate(H / (d * 2**32))
        t += dt; h += 1; prev = t
        log.append((t, dt))
    hop_blocks = sum(1 for x in log if x[0] < 6 * 3600)
    after = [x for x in log if x[0] >= 6 * 3600]
    longest = max(x[1] for x in after)
    # recovery: first time after the farm left that a rolling 30-block average is <= 4 min
    rec = None
    for i in range(30, len(after)):
        if (after[i][0] - after[i - 30][0]) / 30 <= 240:
            rec = after[i][0] - 6 * 3600; break
    rec_txt = f"{rec/3600:.1f} h" if rec is not None else "> 14 days"
    print(f"  half-life {half_life/3600:>5.1f} h: farm mined {hop_blocks:>6,} blocks in 6 h; "
          f"after it left: longest gap {longest/3600:6.1f} h, back to ~2-4 min blocks after {rec_txt}")

if __name__ == "__main__":
    for hl in (3600, 2 * 3600, 6 * 3600, 24 * 3600, 48 * 3600):
        run(hl)
