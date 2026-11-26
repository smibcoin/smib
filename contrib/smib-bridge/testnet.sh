#!/bin/bash
# Start / stop a 2-node private SMIB testnet on this machine.
#   node A: data ~/.smib/testnet  P2P 7330  RPC 7329   (the bridge talks to this one)
#   node B: data ~/smib-testnet-b/testnet  P2P 7340  RPC 7339
# Usage: contrib/smib-bridge/testnet.sh start|stop|status
set -u
SRC="$(cd "$(dirname "$0")/../../src" && pwd)"
A="-testnet"
B="-testnet -datadir=$HOME/smib-testnet-b -port=7340 -rpcport=7339"

case "${1:-status}" in
  start)
    mkdir -p "$HOME/.smib" "$HOME/smib-testnet-b"
    "$SRC/nexad" $A -daemon -addnode=127.0.0.1:7340 -debuglogfile=0 >/dev/null 2>&1 || "$SRC/nexad" $A -daemon -addnode=127.0.0.1:7340
    "$SRC/nexad" $B -daemon -addnode=127.0.0.1:7330
    for i in $(seq 1 60); do
      "$SRC/nexa-cli" $A getblockcount >/dev/null 2>&1 && "$SRC/nexa-cli" $B getblockcount >/dev/null 2>&1 && break
      sleep 1
    done
    sleep 3
    ;;
  stop)
    "$SRC/nexa-cli" $A stop 2>/dev/null; "$SRC/nexa-cli" $B stop 2>/dev/null; sleep 3 ;;
esac
for n in A B; do
  eval args=\$$n
  printf "node %s: " "$n"
  "$SRC/nexa-cli" $args getblockchaininfo 2>/dev/null | grep -E '"blocks"|"difficulty"' | tr -d ' \n'
  printf " peers=%s\n" "$("$SRC/nexa-cli" $args getconnectioncount 2>/dev/null || echo down)"
done
