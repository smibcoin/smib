#!/bin/bash
# Two-node regtest check of SMIB's rolling checkpoint (test.maxReorgDepth, SMIB default 179 = coinbase maturity - 1).
# Case 1: fork 20 blocks deep -> node A must switch to B's longer chain.
# Case 2: fork exactly 179 deep -> still allowed. Case 3: 180 deep -> A must REFUSE.
set -u
D=~/smib-reorgtest
BIN=~/nexa/src
rm -rf $D; mkdir -p $D/a $D/b
start() { $BIN/smibd -regtest -datadir=$D/$1 -port=$2 -rpcport=$3 -listen=1 -server=1 -daemon -debug=dag >/dev/null; }
cli() { local n=$1; shift; local p; [ $n = a ] && p=19501 || p=19511; $BIN/smib-cli -regtest -datadir=$D/$n -rpcport=$p "$@"; }
waitrpc() { for i in $(seq 60); do cli $1 getblockcount >/dev/null 2>&1 && return; sleep 1; done; echo "node $1 did not start"; exit 1; }
start a 19500 19501; start b 19510 19511; waitrpc a; waitrpc b
echo "default maxReorgDepth on A: $(cli a get test.maxReorgDepth 2>/dev/null | tr -d '\n ')"

run_case() {  # $1 = blocks A mines alone, $2 = blocks B mines alone, $3 = expected (switch|refuse)
  cli a addnode 127.0.0.1:19510 onetry >/dev/null; sleep 2
  cli a generate 5 >/dev/null; sleep 3
  local base=$(cli b getblockcount)
  cli a disconnectnode 127.0.0.1:19510 >/dev/null 2>&1; cli b disconnectnode 127.0.0.1:19500 >/dev/null 2>&1
  sleep 2
  cli a setban 127.0.0.1 add 60 >/dev/null 2>&1 || true
  cli a generate $1 >/dev/null; cli b generate $2 >/dev/null
  local atip=$(cli a getbestblockhash) btip=$(cli b getbestblockhash)
  echo "  split at height $base: A alone to $(cli a getblockcount), B alone to $(cli b getblockcount)"
  cli a clearbanned >/dev/null 2>&1 || true
  cli a addnode 127.0.0.1:19510 onetry >/dev/null; sleep 8
  local now=$(cli a getbestblockhash)
  if [ "$now" = "$btip" ]; then got=switch; elif [ "$now" = "$atip" ]; then got=refuse; else got="other($now)"; fi
  if [ "$got" = "$3" ]; then echo "  PASS: A did '$got' (expected '$3')"; else echo "  FAIL: A did '$got' (expected '$3')"; FAILED=1; fi
}
FAILED=0
echo "Case 1: shallow fork (A +20, B +25) -> A should switch to B's chain"
run_case 20 25 switch
echo "Case 2: fork exactly 179 deep (A +179, B +185) -> still allowed, A should switch"
run_case 179 185 switch
echo "Case 3: fork 180 deep (A +180, B +190) -> A should refuse B's chain"
run_case 180 190 refuse
echo "--- A's log lines about the refused reorg:"
grep -h "Will NOT reorg" $D/a/regtest/debug.log | tail -2
cli a stop >/dev/null; cli b stop >/dev/null; sleep 3
[ $FAILED = 0 ] && echo "ALL PASSED" || echo "SOME FAILED"
