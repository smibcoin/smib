#!/usr/bin/env python3
"""Build the launch-day version of smibcoin.com from a release folder.

    python3 contrib/smib-release/website-launch.py --release-dir ~/smib-releases/smib-v1.0.0 \
        --pool stratum+tcp://pool.smibcoin.com:7350 --gpu-pool stratum+tcp://pool.smibcoin.com:7353 --explorer https://explorer.smibcoin.com

Reads website/ (the pre-launch site), the release folder made by make-release.sh (SHA256SUMS + files) and
doc/smib/genesis.md (written by launch.sh), and fills the marked blocks in index.html (<!--L:name-->...<!--/L:name-->):
status line, pool, "add the pool" step, wallet downloads + checksums + genesis, launch FAQ, Explorer nav link.

Output (--out, default ~/smib-website-launch): site/ (ready to deploy, with downloads/) and
smibcoin-website-launch.zip (upload to Cloudflare Pages: project "smibcoin" -> Create deployment).
Cloudflare Pages serves files up to 25 MiB each; larger downloads are refused (host them elsewhere).
Nothing is uploaded. Python 3 standard library only.
"""
import argparse
import html
import os
import re
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "../.."))
MAX_FILE = 25 * 1024 * 1024
e = html.escape


def fail(msg):
    sys.exit("WEBSITE KIT STOPPED: " + msg)


def read_genesis(path):
    """{'hash', 'text', 'time', 'nonce', 'launch', 'bits'} from the table in doc/smib/genesis.md."""
    if not os.path.exists(path):
        fail(f"{path} not found: run the launch script first (it writes the genesis record)")
    rows = {}
    for line in open(path, encoding="utf-8"):
        m = re.match(r"\|\s*([^|]+?)\s*\|\s*(.+?)\s*\|\s*$", line)
        if m:
            rows[m.group(1)] = m.group(2).strip("`\" ")
    def get(key):
        for k, v in rows.items():
            if k.lower().startswith(key):
                return v
        fail(f"'{key}' missing in {path}")
    g = {"hash": get("genesis hash"), "text": get("genesis text"), "time": get("genesis time"),
         "launch": get("launch time"), "bits": get("block-1")}
    if not re.fullmatch(r"[0-9a-f]{64}", g["hash"]):
        fail(f"genesis hash looks wrong: {g['hash']!r}")
    m = re.search(r"\((.+?)\)", g["launch"])
    g["launch_utc"] = m.group(1) if m else g["launch"]
    return g


def read_release(d):
    sums = os.path.join(d, "SHA256SUMS")
    if not os.path.exists(sums):
        fail(f"{sums} not found: run make-release.sh first")
    files = []
    for line in open(sums):
        digest, name = line.split()
        name = name.lstrip("*")
        p = os.path.join(d, name)
        if not os.path.exists(p):
            fail(f"{name} listed in SHA256SUMS but missing")
        size = os.path.getsize(p)
        if size > MAX_FILE:
            fail(f"{name} is {size / 2**20:.1f} MiB: Cloudflare Pages serves at most 25 MiB per file")
        files.append({"name": name, "sha256": digest, "size": size})
    return files


def fill(page, name, new):
    pat = re.compile(r"<!--L:%s-->.*?<!--/L:%s-->" % (name, name), re.S)
    if len(pat.findall(page)) != 1:
        fail(f"marker L:{name} not found exactly once in index.html")
    return pat.sub(lambda m: f"<!--L:{name}-->{new}<!--/L:{name}-->", page)


def main():
    p = argparse.ArgumentParser(description="Build the launch-day smibcoin.com site")
    p.add_argument("--release-dir", required=True)
    p.add_argument("--genesis", default=os.path.join(REPO, "doc/smib/genesis.md"))
    p.add_argument("--pool", action="append", default=[], help="stratum URL (repeatable); none = no public pool")
    p.add_argument("--gpu-pool", help="GPU-only stratum URL, e.g. stratum+tcp://pool.smibcoin.com:7353")
    p.add_argument("--explorer", help="explorer base URL, e.g. https://explorer.smibcoin.com")
    p.add_argument("--out", default=os.path.expanduser("~/smib-website-launch"))
    a = p.parse_args()
    for u in a.pool + ([a.gpu_pool] if a.gpu_pool else []):
        if not re.fullmatch(r"stratum\+tcp://[A-Za-z0-9.-]+:\d{1,5}", u):
            fail(f"pool URL {u!r} should look like stratum+tcp://pool.smibcoin.com:7350")
    if a.explorer and not re.fullmatch(r"https://[A-Za-z0-9.-]+/?", a.explorer):
        fail("explorer URL should look like https://explorer.smibcoin.com")
    g = read_genesis(a.genesis)
    files = read_release(os.path.expanduser(a.release_dir))
    by_kind = {}
    for f in files:
        kind = "setup" if f["name"].endswith("-setup.exe") else "zip" if f["name"].endswith(".zip") else \
               "linux" if "linux" in f["name"] else "other"
        by_kind[kind] = f

    site = os.path.join(a.out, "site")
    if os.path.exists(a.out):
        shutil.rmtree(a.out)
    shutil.copytree(os.path.join(REPO, "website"), site, ignore=shutil.ignore_patterns("README.md"))
    os.makedirs(os.path.join(site, "downloads"))
    for f in files:
        shutil.copy2(os.path.join(os.path.expanduser(a.release_dir), f["name"]), os.path.join(site, "downloads"))
    shutil.copy2(os.path.join(os.path.expanduser(a.release_dir), "SHA256SUMS"), os.path.join(site, "downloads"))

    page = open(os.path.join(site, "index.html"), encoding="utf-8").read()
    short = g["hash"][:16] + "…"
    page = fill(page, "status", f'<div class="status"><span class="dot" aria-hidden="true"></span><span><strong>Mainnet launch: '
                                f'{e(g["launch_utc"])}.</strong> Genesis <code>{e(short)}</code></span></div>')
    if a.pool:
        pools = "".join(f"<li><code>{e(u)}</code></li>" for u in a.pool)
        if a.gpu_pool:
            pools += (f"<li><code>{e(a.gpu_pool)}</code> GPU only: easy starting difficulty, same pool and payouts. "
                      "ASIC miner software is refused, and rigs over 500 MH/s are asked to use the main port.</li>")
        page = fill(page, "pool", f'<p class="note">SMIB pool{"s" if len(a.pool) > 1 else ""}:</p><ul class="pools">{pools}</ul>')
        page = fill(page, "poolstep", f'<li><strong>Add the SMIB pool</strong> to your miner: <code>{e(a.pool[0])}</code>'
                                      + (f' (GPUs: <code>{e(a.gpu_pool)}</code>)' if a.gpu_pool else '') + '</li>')
    else:
        page = fill(page, "pool", '<p class="note">No public pool yet: mine solo with a full node (see the docs that '
                                  'come with the wallet), or watch this page.</p>')
    mb = lambda f: f'{f["size"] / 2**20:.1f} MB'
    dl = lambda f, label: f'<a class="btn btn-primary" href="downloads/{e(f["name"])}">{e(label)}</a>' if f else ""
    win, zipf, lin = by_kind.get("setup"), by_kind.get("zip"), by_kind.get("linux")
    sums = "".join(f'<tr><td><a href="downloads/{e(f["name"])}">{e(f["name"])}</a><br>'
                   f'<code class="hash">{e(f["sha256"])}</code></td><td class="num">{mb(f)}</td></tr>' for f in files)
    wallet = f'''<p class="sub">SMIB-Qt is a full node with a wallet. Install it, let it sync, then make an address on the Receive tab.</p>
      <div class="grid">
        <div class="card"><h3>Windows</h3><p>64-bit, Windows 10 and 11.</p><p class="buttons">{dl(win, "Installer")} {dl(zipf, "Zip")}</p>
          <p class="small">Not code-signed yet: Windows SmartScreen will say "unknown publisher" (More info, Run anyway).</p></div>
        <div class="card"><h3>Linux</h3><p>64-bit programs: <code>smib-qt</code>, <code>smibd</code>, <code>smib-cli</code>.</p><p class="buttons">{dl(lin, "Download")}</p></div>
        <div class="card"><h3>Keep it safe</h3><p>Encrypt your wallet, back it up off your computer, and never share your passphrase. Nobody can recover it for you.</p></div>
      </div>
      <h3 class="subhead">Check your download</h3>
      <p>Each file's SHA-256 checksum must match (<a href="downloads/SHA256SUMS">SHA256SUMS</a>). On Windows: <code>Get-FileHash &lt;file&gt;</code> in PowerShell. On Linux: <code>sha256sum -c SHA256SUMS</code>.</p>
      <div class="table-scroll"><table class="specs downloads fixed">{sums}</table></div>
      <h3 class="subhead">Genesis block</h3>
      <div class="table-scroll"><table class="specs fixed">
        <tr><th>Hash</th><td><code class="hash">{e(g["hash"])}</code></td></tr>
        <tr><th>Text</th><td>{e(g["text"])}</td></tr>
        <tr><th>Time</th><td>{e(g["time"])}</td></tr>
        <tr><th>Launch (difficulty anchor)</th><td>{e(g["launch"])}</td></tr>
      </table></div>'''
    page = fill(page, "wallet", wallet)
    page = fill(page, "faqlaunch", f'<details><summary>When is the launch?</summary><p>The SMIB main network launches '
                                   f'{e(g["launch_utc"])}. The genesis block, downloads and checksums are in the Wallet section.</p></details>')
    if a.explorer:
        page = fill(page, "nav", f'<a href="{e(a.explorer.rstrip("/"))}/">Explorer</a>')
    open(os.path.join(site, "index.html"), "w", encoding="utf-8").write(page)
    with open(os.path.join(site, "style.css"), "a", encoding="utf-8") as css:
        css.write("\n/* launch kit */\n.pools{margin:8px 0 0;padding-left:20px}.small{font-size:.85rem;color:var(--muted)}"
                  ".subhead{margin:32px 0 10px}code.hash{overflow-wrap:anywhere;word-break:break-all;font-size:.82em}"
                  ".downloads td.num{text-align:right;white-space:nowrap;width:6em}.card .buttons{margin:12px 0}"
                  ".specs.fixed{table-layout:fixed}.specs.fixed td{overflow-wrap:anywhere}\n")

    zpath = os.path.join(a.out, "smibcoin-website-launch.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for base, _, names in os.walk(site):
            for n in sorted(names):
                full = os.path.join(base, n)
                z.write(full, os.path.relpath(full, site))
    print(f"launch site: {site}")
    print(f"upload this zip to Cloudflare Pages (project smibcoin -> Create deployment): {zpath} "
          f"({os.path.getsize(zpath) / 2**20:.1f} MB)")
    print(f"genesis {g['hash']}, launch {g['launch_utc']}, {len(files)} download(s), "
          f"pool(s): {', '.join(a.pool) or 'none'}, explorer: {a.explorer or 'none'}")


if __name__ == "__main__":
    main()
