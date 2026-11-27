#!/bin/bash
# Back up the SMIB node wallet (the pool wallet) to ~/backups and keep the newest 14.
#   contrib/smib-server/backup-wallet.sh [testnet|mainnet]      (run as the smib user; cron does it daily)
# Copy the backups OFF the server now and then (see contrib/smib-server/README.md "Backups").
set -u
NET=${1:-mainnet}
CLI="$(cd "$(dirname "$0")/../../src" && pwd)/smib-cli"
[ "$NET" = testnet ] && CLI="$CLI -testnet"
mkdir -p "$HOME/backups"
F="$HOME/backups/wallet-$NET-$(date -u +%Y%m%d-%H%M%S).dat"
if $CLI backupwallet "$F"; then
  chmod 600 "$F"
  echo "$(date -u '+%F %T') backed up to $F ($(stat -c %s "$F") bytes)"
else
  echo "$(date -u '+%F %T') BACKUP FAILED (is the node running?)"; exit 1
fi
ls -1t "$HOME"/backups/wallet-"$NET"-*.dat | tail -n +15 | xargs -r rm -f
