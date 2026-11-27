#!/bin/bash
# Mine a SMIB genesis block on all CPU cores.
#
#   contrib/smib-genesis/mine-genesis.sh "<genesis text>" <unix time> [mainnet|testnet] [processes]
#
# Example (launch day):
#   contrib/smib-genesis/mine-genesis.sh "SMIB genesis 2027-02-01: <headline of the day>" "$(date +%s)" mainnet
#
# Splits the 4-byte nonce space into one range per process, runs src/test/test_nexa's disabled
# smib_genesis_tool/mine_genesis in each, stops the rest when one finds a solution, and prints the lines to put
# in src/chainparams.cpp. Needs a built src/test/test_nexa (make). Mainnet difficulty needs ~16.7 M tries on
# average (~5,400 tries/s per laptop core: about 6-7 min on 8 cores); testnet is 16x easier.
set -u
cd "$(dirname "$0")/../.." || exit 1
TEXT="${1:?genesis text}"; TIME="${2:?unix time}"; NET="${3:-mainnet}"; N="${4:-$(nproc)}"
T=src/test/test_nexa
[ -x "$T" ] || { echo "build first: $T not found"; exit 1; }
OUT=$(mktemp -d)
RANGE=$(( (1 << 32) / N ))
echo "mining $NET genesis: time=$TIME ($(date -u -d @"$TIME")), text=\"$TEXT\", $N processes"
start=$(date +%s)
pids=()
for i in $(seq 0 $((N - 1))); do
  GENESIS_TEXT="$TEXT" GENESIS_TIME="$TIME" GENESIS_NET="$NET" NONCE_START=$((i * RANGE)) NONCE_COUNT=$RANGE \
    "$T" --run_test=smib_genesis_tool/mine_genesis --log_level=nothing --report_level=no > "$OUT/$i.out" 2>&1 &
  pids+=($!)
done
found=""
while [ -z "$found" ]; do
  sleep 2
  found=$(grep -h "SMIB_GENESIS FOUND" "$OUT"/*.out 2>/dev/null | head -1)
  alive=0; for p in "${pids[@]}"; do kill -0 "$p" 2>/dev/null && alive=1; done
  [ -z "$found" ] && [ "$alive" = 0 ] && break
done
for p in "${pids[@]}"; do kill "$p" 2>/dev/null; done
wait 2>/dev/null
secs=$(( $(date +%s) - start ))
if [ -z "$found" ]; then
  echo "no solution in the whole nonce range (very unlikely): change the text or time and try again"
  rm -rf "$OUT"; exit 1
fi
echo "$found"
nonce=$(echo "$found" | sed -E 's/.*nonce=([0-9a-f]+).*/\1/'); hash=$(echo "$found" | sed -E 's/.*hash=([0-9a-f]+).*/\1/')
echo "found in ${secs}s"
echo
echo "Put this in src/chainparams.cpp ($NET section):"
echo "    nonce = hardCodedNonce = ParseHex(\"$nonce\");"
echo "    genesis = CreateGenesisBlock(\"$TEXT\", ..., $TIME, nonce, tgtBits, 0);"
echo "    ... uint256S(\"$hash\")"
echo "and the genesis-only checkpoint time (nTimeLastCheckpoint = $TIME). See CLAUDE.md \"Launch day\"."
rm -rf "$OUT"
