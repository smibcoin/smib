#!/bin/bash
# SMIB service: keeps the SMIB node(s), the stratum pool, the payouts, the block explorer and the
# DNS seeder running.
#
#   smib-service.sh run      run in the foreground (what the Windows auto-start task uses)
#   smib-service.sh start    run in the background
#   smib-service.sh stop     stop the service, its helpers and the node(s)
#   smib-service.sh status   show what is running
#
# What "run" does:
#   * starts the node(s): testnet = the 2-node test network (testnet.sh); mainnet = one smibd
#   * starts the helpers and restarts any that die (backs off if one keeps crashing):
#       pool      echelon_bridge.py (stratum + stats page)          POOL=1 (default)
#       explorer  contrib/smib-explorer/explorer.py (127.0.0.1:7352) EXPLORER=1 (default)
#       seeder    contrib/smib-seeder/seeder.py (DNS)               SEEDER=0 (default; needs SEEDER_ARGS)
#   * restarts the node(s) if RPC stops answering
#   * runs payouts.py every PAYOUT_INTERVAL seconds: a DRY RUN unless PAY=1 in the config
#   * trims logs in LOGDIR when they grow past 50 MB
#
# Settings: ~/.smib/service.conf (or $SMIB_SERVICE_CONF), a bash file of VAR=value lines. See the defaults below.
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
NEXA="$(cd "$DIR/../.." && pwd)"
CONF="${SMIB_SERVICE_CONF:-$HOME/.smib/service.conf}"

# ---------- defaults (override in the config file) ----------
NETWORK=testnet          # testnet | mainnet
NODE_ARGS=""             # extra smibd arguments (mainnet), e.g. -maxtipage=315360000 at launch
POOL_ARGS=""             # extra echelon_bridge.py arguments, e.g. --address smib:... or --stats-listen
PAYOUT_ARGS=""           # extra payouts.py arguments, e.g. --min-payout 500
PAYOUT_INTERVAL=600      # seconds between payout runs (0 = never)
PAY=0                    # 1 = payouts.py really sends coins; 0 = dry run (report only)
POOL=1                   # 1 = run the stratum pool
EXPLORER=1               # 1 = run the block explorer (127.0.0.1:7352 unless EXPLORER_ARGS says otherwise)
EXPLORER_ARGS=""         # extra explorer.py arguments, e.g. --port 7352
SEEDER=0                 # 1 = run the DNS seeder (a server with a public IP; see contrib/smib-seeder/README.md)
SEEDER_ARGS=""           # required with SEEDER=1, e.g. "--zone seed.smibcoin.com --ns seed-ns.smibcoin.com --static <ip>"
LOGDIR="$HOME/smib-logs"
CHECK_INTERVAL=15        # seconds between health checks
[ -f "$CONF" ] && . "$CONF"

case "$NETWORK" in
  testnet) RPC_URL=http://127.0.0.1:7329; DATADIR="$HOME/.smib/testnet"; CLI=("$NEXA/src/smib-cli" -testnet) ;;
  mainnet) RPC_URL=http://127.0.0.1:7327; DATADIR="$HOME/.smib";         CLI=("$NEXA/src/smib-cli") ;;
  *) echo "NETWORK must be testnet or mainnet (got '$NETWORK')"; exit 1 ;;
esac
# Separate pool state per network, so testnet shares can never be paid with mainnet coins.
SHARE_LOG="$HOME/smib-shares-$NETWORK.jsonl"
PAYOUT_DB="$HOME/smib-pool-$NETWORK.db"
PIDFILE="$HOME/.smib/service-$NETWORK.pid"
LOCKFILE="$HOME/.smib/service-$NETWORK.lock"
mkdir -p "$LOGDIR" "$HOME/.smib"
SLOG="$LOGDIR/service-$NETWORK.log"

say() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" | tee -a "$SLOG"; }

node_ok() { "${CLI[@]}" getblockcount >/dev/null 2>&1; }

start_nodes() {
  if [ "$NETWORK" = testnet ]; then
    "$DIR/testnet.sh" start >> "$SLOG" 2>&1
  else
    "$NEXA/src/smibd" -daemon $NODE_ARGS >> "$SLOG" 2>&1
  fi
  for _ in $(seq 1 120); do node_ok && return 0; sleep 1; done
  return 1
}

stop_nodes() {
  if [ "$NETWORK" = testnet ]; then "$DIR/testnet.sh" stop >> "$SLOG" 2>&1
  else "${CLI[@]}" stop >> "$SLOG" 2>&1; fi
}

# ---------- helpers (pool, explorer, seeder): started, watched and restarted the same way ----------
declare -A HPID=() HCRASH=()
HELPERS=()
[ "$POOL" = 1 ] && HELPERS+=(pool)
[ "$EXPLORER" = 1 ] && HELPERS+=(explorer)
if [ "$SEEDER" = 1 ]; then
  if [ -z "$SEEDER_ARGS" ]; then echo "SEEDER=1 needs SEEDER_ARGS (at least --zone and --ns)"; exit 1; fi
  HELPERS+=(seeder)
fi

start_helper() {  # $1 = pool | explorer | seeder
  local log="$LOGDIR/$1-$NETWORK.log"
  case "$1" in
    pool) python3 -u "$DIR/echelon_bridge.py" --rpc-url "$RPC_URL" --datadir "$DATADIR" \
            --share-log "$SHARE_LOG" --payout-db "$PAYOUT_DB" $POOL_ARGS >> "$log" 2>&1 < /dev/null & ;;
    explorer) python3 -u "$NEXA/contrib/smib-explorer/explorer.py" --network "$NETWORK" --rpc-url "$RPC_URL" \
            --datadir "$DATADIR" $EXPLORER_ARGS >> "$log" 2>&1 < /dev/null & ;;
    seeder) python3 -u "$NEXA/contrib/smib-seeder/seeder.py" --network "$NETWORK" --rpc-url "$RPC_URL" \
            --datadir "$DATADIR" $SEEDER_ARGS >> "$log" 2>&1 < /dev/null & ;;
  esac
  HPID[$1]=$!
  say "$1 started (pid ${HPID[$1]})"
}

stop_helpers() {
  local h
  for h in "${HELPERS[@]+"${HELPERS[@]}"}"; do
    if [ -n "${HPID[$h]:-}" ] && kill -0 "${HPID[$h]}" 2>/dev/null; then
      kill "${HPID[$h]}"; wait "${HPID[$h]}" 2>/dev/null
      say "$h stopped"
    fi
    HPID[$h]=""
  done
}

check_helpers() {  # restart dead helpers; back off 5 min if one died more than 5 times in 5 min
  local h now t kept
  now=$(date +%s)
  for h in "${HELPERS[@]+"${HELPERS[@]}"}"; do
    [ -n "${HPID[$h]:-}" ] && kill -0 "${HPID[$h]}" 2>/dev/null && continue
    kept=""
    for t in ${HCRASH[$h]:-}; do [ $((now - t)) -lt 300 ] && kept="$kept $t"; done
    HCRASH[$h]="$kept $now"
    if [ "$(echo ${HCRASH[$h]} | wc -w)" -gt 5 ]; then
      say "$h died more than 5 times in 5 minutes: waiting 5 minutes before the next try (see $h-$NETWORK.log)"
      sleep 300 & wait $!
      HCRASH[$h]=""
    else
      say "$h not running: restarting"
    fi
    start_helper "$h"
  done
}

run_payouts() {
  local pay=""
  [ "$PAY" = 1 ] && pay="--pay"
  say "payouts run ($([ -n "$pay" ] && echo PAYING || echo dry run))"
  python3 "$DIR/payouts.py" --rpc-url "$RPC_URL" --datadir "$DATADIR" --share-log "$SHARE_LOG" \
    --db "$PAYOUT_DB" $PAYOUT_ARGS $pay >> "$LOGDIR/payouts-$NETWORK.log" 2>&1 \
    || say "payouts.py exited with an error (see payouts-$NETWORK.log)"
}

trim_logs() {
  for f in "$LOGDIR"/*.log; do
    [ -f "$f" ] || continue
    if [ "$(stat -c %s "$f")" -gt 52428800 ]; then
      cp "$f" "$f.1" && : > "$f"   # copy + truncate: the writers keep their open file
    fi
  done
}

cmd_run() {
  exec 9>"$LOCKFILE"
  if ! flock -n 9; then echo "smib-service ($NETWORK) is already running"; exit 1; fi
  echo $$ > "$PIDFILE"
  trap 'say "stopping"; stop_helpers; stop_nodes; rm -f "$PIDFILE"; exit 0' TERM INT
  say "service starting: network=$NETWORK helpers=[${HELPERS[*]+${HELPERS[*]}}] pay=$PAY payout_interval=${PAYOUT_INTERVAL}s config=$CONF"
  [ "$PAY" = 1 ] || say "payouts are a DRY RUN (set PAY=1 in $CONF to send coins)"
  node_ok || start_nodes || say "WARNING: node RPC not answering after start; will keep trying"
  local h
  for h in "${HELPERS[@]+"${HELPERS[@]}"}"; do start_helper "$h"; done
  local last_payout=$(date +%s) node_fail=0 now
  while true; do
    sleep "$CHECK_INTERVAL" & wait $!   # wait: lets the TERM trap run at once
    now=$(date +%s)
    if node_ok; then node_fail=0; else
      node_fail=$((node_fail + 1))
      if [ "$node_fail" -ge 3 ]; then
        say "node RPC not answering ($node_fail checks): restarting node(s)"
        stop_nodes; sleep 5; start_nodes && say "node(s) back" || say "WARNING: node(s) still not answering"
        node_fail=0
      fi
    fi
    check_helpers
    if [ "$POOL" = 1 ] && [ "$PAYOUT_INTERVAL" -gt 0 ] && [ $((now - last_payout)) -ge "$PAYOUT_INTERVAL" ]; then
      run_payouts
      last_payout=$now
    fi
    trim_logs
  done
}

cmd_status() {
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "service ($NETWORK): running (pid $(cat "$PIDFILE"))"
  else
    echo "service ($NETWORK): not running"
  fi
  if [ "$NETWORK" = testnet ]; then "$DIR/testnet.sh" status; else
    node_ok && echo "node: height $("${CLI[@]}" getblockcount), peers $("${CLI[@]}" getconnectioncount)" || echo "node: not answering"
  fi
  local h script
  for h in pool explorer seeder; do
    case "$h" in pool) script="$DIR/echelon_bridge.py" ;; explorer) script="$NEXA/contrib/smib-explorer/explorer.py" ;;
                 seeder) script="$NEXA/contrib/smib-seeder/seeder.py" ;; esac
    if pgrep -f "python3 -u $script --.*$NETWORK" >/dev/null || { [ "$h" = pool ] && pgrep -f "python3 -u $script" >/dev/null; }; then
      echo "$h: running"
    else
      echo "$h: not running$(echo " ${HELPERS[*]+${HELPERS[*]}} " | grep -q " $h " || echo " (off in config)")"
    fi
  done
  echo "payouts: $([ "$PAY" = 1 ] && echo "PAYING" || echo "dry run"), every ${PAYOUT_INTERVAL}s"
  echo "stats page: http://127.0.0.1:7351/   explorer: http://127.0.0.1:7352/   logs: $LOGDIR"
  tail -n 5 "$SLOG" 2>/dev/null
}

case "${1:-status}" in
  run) cmd_run ;;
  start)
    nohup "$0" run > /dev/null 2>&1 < /dev/null &
    sleep 3; cmd_status ;;
  stop)
    if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
      kill "$(cat "$PIDFILE")"
      for _ in $(seq 1 60); do kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null || break; sleep 1; done
      echo "stopped"
    else
      echo "service ($NETWORK) was not running"
    fi ;;
  status) cmd_status ;;
  *) echo "usage: $0 run|start|stop|status"; exit 1 ;;
esac
