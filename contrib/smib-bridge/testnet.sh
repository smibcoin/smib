#!/bin/bash
# Start / stop / reset a 2-node private SMIB testnet on this machine.
#   node A: data ~/.smib/testnet          P2P 7330  RPC 7329   (the bridge talks to this one)
#   node B: data ~/smib-testnet-b/testnet P2P 7340  RPC 7339
#
# Usage:
#   contrib/smib-bridge/testnet.sh start|stop|status
#   contrib/smib-bridge/testnet.sh reset        # stop, then DELETE both nodes' testnet chain + wallet data
#
# Launch time: ASERT difficulty starts at the testnet launch difficulty at the "anchor time".
# For a fresh test, launch "now":
#   contrib/smib-bridge/testnet.sh reset
#   echo $(date +%s) > ~/.smib/testnet-anchor     # remembered for later starts
#   contrib/smib-bridge/testnet.sh start
# Both nodes always get the same -testnetanchortime (read from ~/.smib/testnet-anchor if present).
set -u
SRC="$(cd "$(dirname "$0")/../../src" && pwd)"
ANCHOR_FILE="$HOME/.smib/testnet-anchor"
ANCHOR_ARG=""
if [ -s "$ANCHOR_FILE" ]; then ANCHOR_ARG="-testnetanchortime=$(cat "$ANCHOR_FILE")"; fi
A="-testnet"
B="-testnet -datadir=$HOME/smib-testnet-b -port=7340 -rpcport=7339"

stop_nodes() { "$SRC/nexa-cli" $A stop 2>/dev/null; "$SRC/nexa-cli" $B stop 2>/dev/null; sleep 4; }

case "${1:-status}" in
  start)
    mkdir -p "$HOME/.smib" "$HOME/smib-testnet-b"
    [ -n "$ANCHOR_ARG" ] && echo "launch anchor: $ANCHOR_ARG ($(date -u -d @"$(cat "$ANCHOR_FILE")"))"
    # -maxtipage: a node whose newest block is older than this (default 24 h) thinks it is still downloading
    # the chain and refuses getminingcandidate. A fresh test chain's tip is the genesis block (2026-11-25), so
    # allow 10 years. (Same problem at mainnet launch: see CLAUDE.md "Launch requirements".)
    "$SRC/nexad" $A $ANCHOR_ARG -maxtipage=315360000 -daemon -addnode=127.0.0.1:7340
    "$SRC/nexad" $B $ANCHOR_ARG -maxtipage=315360000 -daemon -addnode=127.0.0.1:7330
    for i in $(seq 1 60); do
      "$SRC/nexa-cli" $A getblockcount >/dev/null 2>&1 && "$SRC/nexa-cli" $B getblockcount >/dev/null 2>&1 && break
      sleep 1
    done
    sleep 3
    ;;
  stop)
    stop_nodes ;;
  reset)
    stop_nodes
    echo "deleting testnet data: $HOME/.smib/testnet and $HOME/smib-testnet-b/testnet"
    rm -rf "$HOME/.smib/testnet" "$HOME/smib-testnet-b/testnet" "$ANCHOR_FILE"
    ;;
esac
for n in A B; do
  eval args=\$$n
  printf "node %s: " "$n"
  "$SRC/nexa-cli" $args getblockchaininfo 2>/dev/null | grep -E '"blocks"|"difficulty"' | tr -d ' \n'
  printf " peers=%s\n" "$("$SRC/nexa-cli" $args getconnectioncount 2>/dev/null || echo down)"
done
