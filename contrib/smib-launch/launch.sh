#!/bin/bash
# SMIB launch day: mine a fresh mainnet genesis, set the launch time, rebuild, verify, test.
#
#   contrib/smib-launch/launch.sh --text "SMIB genesis 2027-02-01: <headline of the day>" \
#                                 --launch-time 2027-02-01T18:00:00Z [options]
#
# Options:
#   --text TEXT            genesis text (required; printable ASCII, no " or \, max 90 chars)
#   --launch-time WHEN     launch time T: unix seconds or anything `date -d` understands (required)
#   --genesis-time UNIX    genesis time G (default: now). Must be before T and not in the future.
#   --anchor-bits 0x...    change the block-1 difficulty (default: keep chainparams.cpp's value)
#   --skip-tests           skip the full unit-test run (NOT for the real launch)
#   --commit               git commit the result (never pushes)
#   --tag NAME             also create git tag NAME (implies --commit)
#   --windows              also build the Windows installer in ~/smib-win from the commit (needs --commit)
#   --yes                  don't ask for confirmation
#
# What it does (each step stops the script on failure):
#   1. checks: repo root, clean git tree, sensible times and text
#   2. make (so the genesis tool exists)          3. mine the genesis on all cores (mine-genesis.sh)
#   4. edit src/chainparams.cpp (mainnet only)    5. make again
#   6. start a throwaway node: genesis hash and time must match
#   7. two throwaway nodes with faked clocks: block-1 work must be exactly the anchor difficulty
#      just after T, and 2^(early/2 h) harder half-way between the genesis and T (at most 2 h early)
#   8. full unit tests with the clock faked to G + 2 days (genesis-age quirk, see CLAUDE.md)
#   9. write doc/smib/genesis.md (the public record)   10. optional commit / tag / Windows build
# Nothing is pushed: the script prints the push commands at the end.
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
ROOT=$(pwd)

TEXT=""; LAUNCH=""; GTIME=""; ABITS=""; SKIPTESTS=0; COMMIT=0; TAG=""; WINDOWS=0; YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --text) TEXT="$2"; shift 2 ;;
    --launch-time) LAUNCH="$2"; shift 2 ;;
    --genesis-time) GTIME="$2"; shift 2 ;;
    --anchor-bits) ABITS="$2"; shift 2 ;;
    --skip-tests) SKIPTESTS=1; shift ;;
    --commit) COMMIT=1; shift ;;
    --tag) TAG="$2"; COMMIT=1; shift 2 ;;
    --windows) WINDOWS=1; shift ;;
    --yes) YES=1; shift ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    *) echo "unknown option: $1"; exit 2 ;;
  esac
done

step() { echo; echo "=== $* ==="; }
die() { echo; echo "LAUNCH SCRIPT STOPPED: $*"; exit 1; }
LOG="$HOME/nexa-build-logs/launch-$(date -u +%Y%m%d-%H%M%S)"
mkdir -p "$LOG"

# ---------------------------------------------------------------- 1. checks
step "1. checks"
[ -f src/chainparams.cpp ] && [ -f contrib/smib-genesis/mine-genesis.sh ] || die "run from the SMIB source tree"
[ -n "$TEXT" ] || die "--text is required"
[ -n "$LAUNCH" ] || die "--launch-time is required"
if [ ${#TEXT} -gt 90 ]; then die "genesis text is ${#TEXT} chars; keep it to 90"; fi
if ! printf '%s' "$TEXT" | LC_ALL=C grep -qx '[ -~]*'; then die "genesis text must be printable ASCII"; fi
case "$TEXT" in *'"'*|*'\'*) die "genesis text must not contain \" or \\" ;; esac
if [[ "$LAUNCH" =~ ^[0-9]+$ ]]; then T=$LAUNCH; else T=$(date -u -d "$LAUNCH" +%s) || die "can't read --launch-time"; fi
NOW=$(date +%s)
G=${GTIME:-$NOW}
[[ "$G" =~ ^[0-9]+$ ]] || die "--genesis-time must be unix seconds"
[ "$G" -le $((NOW + 60)) ] || die "genesis time is in the future"
[ "$T" -gt "$G" ] || die "launch time must be after the genesis time"
[ "$T" -gt "$NOW" ] || die "launch time has already passed"
[ $((T - G)) -le $((20 * 3600)) ] || die "launch is more than 20 h after the genesis: nodes would refuse to mine (tip older than 24 h) and the unit-test faking assumes a recent genesis"
if [ -n "$ABITS" ]; then [[ "$ABITS" =~ ^0x[0-9a-fA-F]{8}$ ]] || die "--anchor-bits must look like 0x1c00ea8f"; fi
if [ "$WINDOWS" = 1 ] && [ "$COMMIT" = 0 ]; then die "--windows needs --commit (the Windows tree builds from a commit)"; fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then die "git tree has uncommitted changes; commit or stash them first"; fi
[ "$SKIPTESTS" = 1 ] || command -v faketime >/dev/null || die "faketime not installed (sudo apt install -y faketime)"
BRANCH=$(git rev-parse --abbrev-ref HEAD)
echo "branch:        $BRANCH ($(git log --oneline -1))"
echo "genesis text:  \"$TEXT\""
echo "genesis time:  $G  ($(date -u -d @"$G" '+%F %T UTC'))"
echo "launch time:   $T  ($(date -u -d @"$T" '+%F %T UTC'), in $(( (T - NOW) / 60 )) min)"
echo "anchor bits:   ${ABITS:-unchanged}"
echo "logs:          $LOG"
if [ "$YES" = 0 ]; then
  read -r -p "Go ahead? [y/N] " a; [ "$a" = y ] || [ "$a" = Y ] || die "cancelled"
fi

# ---------------------------------------------------------------- 2. build
step "2. build (make -j$(nproc))"
make -j"$(nproc)" > "$LOG/make1.log" 2>&1 || { tail -30 "$LOG/make1.log"; die "make failed (see $LOG/make1.log)"; }
[ -x src/test/test_nexa ] && [ -x src/smibd ] && [ -x src/smib-cli ] || die "build did not produce test_nexa/smibd/smib-cli"

# ---------------------------------------------------------------- 3. genesis
step "3. mine the mainnet genesis"
contrib/smib-genesis/mine-genesis.sh "$TEXT" "$G" mainnet | tee "$LOG/genesis.log"
FOUND=$(grep "SMIB_GENESIS FOUND" "$LOG/genesis.log" | head -1)
[ -n "$FOUND" ] || die "genesis not found"
NONCE=$(echo "$FOUND" | sed -E 's/.*nonce=([0-9a-f]+).*/\1/')
HASH=$(echo "$FOUND" | sed -E 's/.*hash=([0-9a-f]+).*/\1/')
[[ "$NONCE" =~ ^[0-9a-f]+$ ]] && [[ "$HASH" =~ ^[0-9a-f]{64}$ ]] || die "could not read nonce/hash from: $FOUND"

# ---------------------------------------------------------------- 4. edit chainparams.cpp
step "4. edit src/chainparams.cpp (mainnet section only)"
python3 - "$TEXT" "$G" "$NONCE" "$HASH" "$T" "$ABITS" <<'PYEOF' || die "editing chainparams.cpp failed (file unchanged)"
import re, sys, datetime
text, g, nonce, hsh, t, abits = sys.argv[1:7]
path = "src/chainparams.cpp"
src = open(path).read()
start = src.index("class CNexaParams")
end = src.index("\n};\n", start) + 4  # end of the class (it is the last one in the file)
sec = src[start:end]
def utc(x):
    return datetime.datetime.fromtimestamp(int(x), datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
def sub(pattern, repl, s, what):
    new, n = re.subn(pattern, repl, s, flags=re.S)
    if n != 1:
        sys.exit("expected exactly 1 match for %s, found %d" % (what, n))
    return new
sec = sub(r'nonce = hardCodedNonce = ParseHex\("[0-9a-f]+"\);',
          'nonce = hardCodedNonce = ParseHex("%s");' % nonce, sec, "genesis nonce")
sec = sub(r'genesis = CreateGenesisBlock\("[^"]*",(\s*)CScript\(\) << OP_FALSE, \d+, nonce, tgtBits, 0\);',
          lambda m: 'genesis = CreateGenesisBlock("%s",%sCScript() << OP_FALSE, %s, nonce, tgtBits, 0);' % (text, m.group(1), g),
          sec, "CreateGenesisBlock call")
sec = sub(r'consensus\.hashGenesisBlock == uint256S\("[0-9a-f]{64}"\)',
          'consensus.hashGenesisBlock == uint256S("%s")' % hsh, sec, "genesis hash assert")
sec = sub(r'checkpointData\.nTimeLastCheckpoint = \d+;',
          'checkpointData.nTimeLastCheckpoint = %s;' % g, sec, "checkpoint time")
sec = sub(r'// !!! PLACEHOLDER[^\n]*\n(\s*)consensus\.asertAnchorTime = \d+;[^\n]*',
          lambda m: '// SMIB launch time T (set by contrib/smib-launch/launch.sh)\n%sconsensus.asertAnchorTime = %s; // %s' % (m.group(1), t, utc(t)),
          sec, "asertAnchorTime placeholder") if "PLACEHOLDER" in sec else \
      sub(r'consensus\.asertAnchorTime = \d+;[^\n]*',
          'consensus.asertAnchorTime = %s; // %s' % (t, utc(t)), sec, "asertAnchorTime")
sec = sub(r'// SMIB genesis nonce, mined [^\n]*', '// SMIB genesis nonce, mined %s (Nexa\'s was 03001700)' % utc(g)[:10], sec, "nonce comment")
if abits:
    def target(c):
        e, m = c >> 24, c & 0x7fffff
        return m << (8 * (e - 3)) if e > 3 else m >> (8 * (3 - e))
    diff = target(0x1d00ffff) / target(int(abits, 16))
    sec = sub(r'consensus\.asertAnchorBits = 0x[0-9a-fA-F]+;[^\n]*',
              'consensus.asertAnchorBits = %s; // difficulty %.1f (set by launch.sh; ~%.1f GH/s at 2-min blocks)'
              % (abits.lower(), diff, diff * 2**32 / 120 / 1e9), sec, "asertAnchorBits")
open(path, "w").write(src[:start] + sec + src[end:])
print("edited: nonce, genesis text/time, genesis hash, checkpoint time, asertAnchorTime" + (", asertAnchorBits" if abits else ""))
PYEOF
git --no-pager diff --stat
git --no-pager diff src/chainparams.cpp | grep -E '^[-+] ' | sed 's/^/    /'
ABITS_NOW=$(sed -n '/class CNexaParams/,/^};/p' src/chainparams.cpp | grep -oE 'asertAnchorBits = 0x[0-9a-fA-F]+' | head -1 | sed 's/.*= 0x//')

# ---------------------------------------------------------------- 5. rebuild
step "5. rebuild"
make -j"$(nproc)" > "$LOG/make2.log" 2>&1 || { tail -30 "$LOG/make2.log"; die "make failed after the edit (see $LOG/make2.log)"; }

# ---------------------------------------------------------------- 6. node check
step "6. throwaway node: genesis"
D1=$(mktemp -d); D2=$(mktemp -d)
cleanup() {
  src/smib-cli -datadir="$D1" -rpcport=17501 stop >/dev/null 2>&1
  src/smib-cli -datadir="$D2" -rpcport=17502 stop >/dev/null 2>&1
  sleep 3; rm -rf "$D1" "$D2"
}
trap cleanup EXIT
NODE="-listen=0 -connect=0 -dnsseed=0 -daemon -datadir=$D1 -rpcport=17501"
src/smibd $NODE > /dev/null || die "smibd did not start"
for i in $(seq 1 60); do src/smib-cli -datadir="$D1" -rpcport=17501 getblockcount >/dev/null 2>&1 && break; sleep 1; done
GOT=$(src/smib-cli -datadir="$D1" -rpcport=17501 getblockhash 0) || die "node did not answer"
GTIME_NODE=$(src/smib-cli -datadir="$D1" -rpcport=17501 getblockheader "$GOT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["time"])')
echo "node genesis hash: $GOT   time: $GTIME_NODE"
[ "$GOT" = "$HASH" ] || die "node genesis hash $GOT != mined $HASH"
[ "$GTIME_NODE" = "$G" ] || die "node genesis time $GTIME_NODE != $G"
src/smib-cli -datadir="$D1" -rpcport=17501 stop >/dev/null
for i in $(seq 1 60); do pgrep -f -- "-datadir=$D1 " >/dev/null || break; sleep 1; done  # let it finish writing
rm -rf "$D1"; D1=$(mktemp -d)
echo "OK"

# ---------------------------------------------------------------- 7. launch-difficulty check
step "7. launch difficulty with faked clocks (two connected nodes)"
cand_bits() {  # $1 = faked unix time; prints block-1 nBits from getminingcandidate
  local ft
  ft="$(date -u -d @"$1" '+%F %T')"  # faketime starts the clock at this UTC time and lets it run
  mkdir -p "$D1" "$D2"; rm -rf "${D1:?}"/* "${D2:?}"/* 2>/dev/null
  # Not -daemon: under faketime the daemon fork never completes. Run them as background jobs instead.
  TZ=UTC faketime "$ft" src/smibd -datadir="$D1" -rpcport=17501 -port=17511 -bind=127.0.0.1 -listen=1 -dnsseed=0 -connect=127.0.0.1:17512 >/dev/null 2>&1 &
  local p1=$!
  TZ=UTC faketime "$ft" src/smibd -datadir="$D2" -rpcport=17502 -port=17512 -bind=127.0.0.1 -listen=1 -dnsseed=0 -connect=127.0.0.1:17511 >/dev/null 2>&1 &
  local p2=$!
  local out=""
  for i in $(seq 1 120); do
    out=$(src/smib-cli -datadir="$D1" -rpcport=17501 getminingcandidate 2>/dev/null) && break
    sleep 1
  done
  src/smib-cli -datadir="$D1" -rpcport=17501 stop >/dev/null 2>&1; src/smib-cli -datadir="$D2" -rpcport=17502 stop >/dev/null 2>&1
  # $p1/$p2 are the faketime wrappers; wait for the smibd processes themselves (found by their temp data dirs)
  for i in $(seq 1 60); do pgrep -f -- "-datadir=($D1|$D2) " >/dev/null || break; sleep 1; done
  pkill -9 -f -- "-datadir=($D1|$D2) " 2>/dev/null; wait $p1 $p2 2>/dev/null; sleep 1
  echo "$out" | python3 -c 'import json,sys
d=json.load(sys.stdin)
b=d.get("nBits", d.get("nbits", d.get("bits")))
print(b if isinstance(b,str) else "%08x" % b)' 2>/dev/null
}
if command -v faketime >/dev/null; then
  # Block 1 gets the anchor difficulty from T on, and 2x harder per 2 h half-life when stamped earlier.
  AFTER=$(cand_bits $((T + 60)))
  echo "block-1 work 1 min after launch: nBits $AFTER (expected $ABITS_NOW)"
  [ -n "$AFTER" ] || die "could not get a mining candidate from the faked-clock nodes"
  [ "${AFTER,,}" = "${ABITS_NOW,,}" ] || die "launch difficulty $AFTER != anchor $ABITS_NOW"
  # Early check: block 1 can't be stamped before the genesis, so test half-way between G and T (at most 2 h early).
  # Expected: 2^(early/half-life) harder; the faked clock keeps running while the nodes start, so the block is
  # stamped a little later than the start time: allow up to 60 s of drift.
  EARLY=$(( (T - G) / 2 )); [ $EARLY -gt 7200 ] && EARLY=7200
  BEFORE=$(cand_bits $((T - EARLY)))
  [ -n "$BEFORE" ] || die "could not get an early mining candidate from the faked-clock nodes"
  read -r RATIO LO HI <<< "$(python3 -c '
import sys
def target(c):
    c = int(c, 16); e, m = c >> 24, c & 0x7fffff
    return m << (8 * (e - 3)) if e > 3 else m >> (8 * (3 - e))
early, hl = int(sys.argv[3]), 7200
print("%.4f %.4f %.4f" % (target(sys.argv[1]) / target(sys.argv[2]), 2 ** ((early - 60) / hl), 2 ** (early / hl)))' \
    "$ABITS_NOW" "$BEFORE" "$EARLY")"
  echo "block-1 work ${EARLY} s before launch: nBits $BEFORE = ${RATIO}x harder (expected ${LO}x..${HI}x)"
  python3 -c 'import sys; r, lo, hi = map(float, sys.argv[1:]); sys.exit(0 if lo * 0.999 <= r <= hi * 1.001 else 1)' \
    "$RATIO" "$LO" "$HI" || die "early block 1 has the wrong difficulty (${RATIO}x, expected ${LO}x..${HI}x)"
  echo "OK"
else
  echo "faketime not installed: skipped"
fi
trap - EXIT; cleanup

# ---------------------------------------------------------------- 8. unit tests
if [ "$SKIPTESTS" = 0 ]; then
  step "8. unit tests (clock faked to genesis + 2 days)"
  FT=$(date -u -d @$((G + 2 * 86400)) '+%F %T')
  TZ=UTC faketime "$FT" src/test/test_nexa --report_level=short > "$LOG/unittests.log" 2>&1; rc=$?
  grep -E "test cases|assertions out of|error: in" "$LOG/unittests.log" | head -20
  [ $rc -eq 0 ] || die "unit tests failed (see $LOG/unittests.log)"
else
  step "8. unit tests SKIPPED (--skip-tests)"
fi

# ---------------------------------------------------------------- 9. public record
step "9. write doc/smib/genesis.md"
cat > doc/smib/genesis.md <<EOF
# SMIB mainnet genesis

Anyone can check these values against \`src/chainparams.cpp\` and against a running node
(\`smib-cli getblockhash 0\`).

| | |
|---|---|
| Genesis hash | \`$HASH\` |
| Genesis text | "$TEXT" |
| Genesis time | $G ($(date -u -d @"$G" '+%F %T UTC')) |
| Genesis nonce | \`$NONCE\` |
| Launch time (ASERT anchor) | $T ($(date -u -d @"$T" '+%F %T UTC')) |
| Block-1 difficulty bits | \`0x$ABITS_NOW\` |
| Genesis reward | 0 (no premine) |

Blocks timestamped before the launch time are exponentially harder to mine, so the chain
effectively starts at the launch time.
EOF
cat doc/smib/genesis.md

# ---------------------------------------------------------------- 10. commit / tag / windows
if [ "$COMMIT" = 1 ]; then
  step "10. commit"
  git add src/chainparams.cpp doc/smib/genesis.md
  git commit -q -m "Mainnet launch: genesis $HASH (time $G), launch time $T" || die "git commit failed"
  git log --oneline -1
  if [ -n "$TAG" ]; then git tag -a "$TAG" -m "SMIB mainnet launch, genesis $HASH" || die "git tag failed"; echo "tagged $TAG"; fi
  # Relink so the programs report the committed version (the step-5 build was made before the commit and says
  # "-dirty"; make-release.sh refuses such builds). Only the version file recompiles: about a minute.
  make -j"$(nproc)" > "$LOG/make3.log" 2>&1 || die "make after the commit failed (see $LOG/make3.log)"
  echo "programs now report: $(src/smibd -version | head -1)"
  if [ "$WINDOWS" = 1 ]; then
    step "10b. Windows installer (~/smib-win)"
    REV=$(git rev-parse HEAD)
    ( cd ~/smib-win && git checkout -q --detach "$REV" \
      && export PATH=$(echo "$PATH" | tr ':' '\n' | grep -v '^/mnt/' | paste -sd:) \
      && make -j"$(nproc)" > "$LOG/win-make.log" 2>&1 && rm -f smib-*-setup.exe \
      && make deploy > "$LOG/win-deploy.log" 2>&1 && ls -la smib-*-win64-setup.exe ) || die "Windows build failed (see $LOG/win-*.log)"
  fi
else
  step "10. not committed (no --commit): review with git diff"
fi

echo
echo "==================================================================="
echo "DONE. Genesis $HASH"
echo "Launch $(date -u -d @"$T" '+%F %T UTC'). Logs: $LOG"
echo "Next (by hand): update CLAUDE.md, then"
echo "  git push origin $BRANCH${TAG:+ && git push origin $TAG}"
echo "and follow CLAUDE.md \"Launch day\" from step 8 (publish, seeds, pool, website)."
