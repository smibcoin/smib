#!/usr/bin/env python3
"""Summarize a SMIB testnet launch from node A: per-block time and difficulty,
then 15-minute windows (blocks found vs the 7.5 expected, average difficulty).
Usage: launch_report.py [anchor_unix_time]   (default: ~/.smib/testnet-anchor)"""
import json, os, subprocess, sys

CLI = [os.path.expanduser("~/nexa/src/smib-cli"), "-testnet"]

def rpc(*args):
    return json.loads(subprocess.check_output(CLI + [str(a) for a in args]))

anchor = int(sys.argv[1]) if len(sys.argv) > 1 else int(open(os.path.expanduser("~/.smib/testnet-anchor")).read())
height = int(subprocess.check_output(CLI + ["getblockcount"]))
rows = []
for h in range(1, height + 1):
    hdr = rpc("getblockheader", rpc_hash := subprocess.check_output(CLI + ["getblockhash", str(h)]).decode().strip())
    rows.append((h, hdr["time"], hdr["difficulty"]))

print(f"anchor {anchor}, blocks {height}")
print(" height  min-since-launch  gap(s)  difficulty  schedule(blocks ahead+/behind-)")
prev_t = anchor
for h, t, d in rows:
    if h <= 12 or h % 10 == 0 or h == height:
        ahead = h - (t - anchor) / 120
        print(f" {h:6d}  {(t-anchor)/60:15.1f}  {t-prev_t:6d}  {d:10.2f}  {ahead:+8.1f}")
    prev_t = t

print("\n window (min)   blocks  (7.5 ideal)  avg gap(s)  avg difficulty")
if rows:
    end = rows[-1][1]
    w = 0
    while anchor + w * 900 <= end:
        sel = [r for r in rows if anchor + w * 900 <= r[1] < anchor + (w + 1) * 900]
        if sel:
            gaps = [sel[i][1] - sel[i - 1][1] for i in range(1, len(sel))]
            avg_gap = sum(gaps) / len(gaps) if gaps else float("nan")
            print(f" {w*15:4d}-{(w+1)*15:<4d}     {len(sel):6d}               {avg_gap:9.0f}  {sum(r[2] for r in sel)/len(sel):12.2f}")
        else:
            print(f" {w*15:4d}-{(w+1)*15:<4d}     {0:6d}")
        w += 1
