#!/bin/bash
# SMIB server setup: turns a fresh Ubuntu 22.04 server into the always-on SMIB server
# (node, DNS seeder, mining pool + pool website, block explorer, payouts, HTTPS, firewall).
# Run as root (or with sudo). Safe to run again: finished steps are skipped or brought up to date.
#
#   sudo bash setup.sh --domain smibcoin.com --network testnet [options]
#
# Options:
#   --domain NAME          the project domain (default smibcoin.com): serves pool.NAME, explorer.NAME, seed.NAME
#   --network NET          testnet (public rehearsal) or mainnet (default testnet)
#   --repo URL|PATH        where to get the SMIB source (default: the GitHub repo over SSH, needs a deploy key;
#                          a local path or a git bundle file also works)
#   --branch NAME          branch or tag to build (default main)
#   --admin USER           your login account; it must already have an SSH key in ~USER/.ssh/authorized_keys.
#                          With it, password logins and root logins over SSH are switched off.
#   --public-ip IP         the server's public IPv4 (default: detected)
#   --letsencrypt-email E  get HTTPS certificates from Let's Encrypt for pool./explorer.NAME (agrees to the
#                          Let's Encrypt terms on your behalf). DNS must already point at this server.
#   --backup-nfs HOST:/PATH  also copy the daily wallet backups off the server, to Cherry Servers' Backup Storage
#                          over NFS (portal: server -> Backup Storage shows the address; access is by this
#                          server's IP, no password). Keeps 60 days there.
#   --jobs N               compile jobs (default: number of CPUs)
#   --skip-firewall        don't touch the firewall (testing in containers)
#   --skip-ssh             don't change SSH settings (testing)
#   --no-start             set everything up but don't start the SMIB service
#
# Steps (each prints "=== n. ... ==="):
#   1 checks  2 packages  3 swap  4 smib user  5 source  6 build  7 SMIB settings  8 systemd service
#   9 firewall (+ DNS port 53 -> seeder 5353)  10 web server (nginx) + HTTPS  11 SSH hardening
#   12 automatic security updates  13 daily wallet backups  14 start + checks  15 what to do next
set -uo pipefail

DOMAIN=smibcoin.com; NETWORK=testnet; REPO=https://github.com/smibcoin/smib.git; BRANCH=main
ADMIN=""; PUBIP=""; LEMAIL=""; JOBS=$(nproc); SKIPFW=0; SKIPSSH=0; NOSTART=0; BNFS=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --network) NETWORK="$2"; shift 2 ;;
    --repo) REPO="$2"; shift 2 ;;
    --branch) BRANCH="$2"; shift 2 ;;
    --admin) ADMIN="$2"; shift 2 ;;
    --public-ip) PUBIP="$2"; shift 2 ;;
    --letsencrypt-email) LEMAIL="$2"; shift 2 ;;
    --jobs) JOBS="$2"; shift 2 ;;
    --backup-nfs) BNFS="$2"; shift 2 ;;
    --skip-firewall) SKIPFW=1; shift ;;
    --skip-ssh) SKIPSSH=1; shift ;;
    --no-start) NOSTART=1; shift ;;
    -h|--help) sed -n '2,33p' "$0"; exit 0 ;;
    *) echo "unknown option: $1 (see --help)"; exit 2 ;;
  esac
done

step() { echo; echo "=== $* ==="; }
die() { echo; echo "SETUP STOPPED: $*"; exit 1; }
warn() { echo "WARNING: $*"; WARNINGS+=("$*"); }
WARNINGS=()
SU=smib; H=/home/$SU; SRC=$H/nexa
as_smib() { sudo -u "$SU" -H bash -c "$1"; }

# GitHub's published SSH host key fingerprint (checked before trusting github.com)
GITHUB_ED25519="SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU"

# ------------------------------------------------------------------ 1. checks
step "1. checks"
[ "$(id -u)" = 0 ] || die "run as root: sudo bash $0 ..."
. /etc/os-release
[ "${VERSION_ID:-}" = "22.04" ] || warn "this script is tested on Ubuntu 22.04 (this is ${PRETTY_NAME:-unknown})"
case "$NETWORK" in testnet) P2P=7330 ;; mainnet) P2P=7328 ;; *) die "--network must be testnet or mainnet" ;; esac
[[ "$DOMAIN" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || die "--domain looks wrong: $DOMAIN"
if [ -n "$ADMIN" ]; then
  id "$ADMIN" >/dev/null 2>&1 || die "--admin user '$ADMIN' does not exist (see README: create it first)"
  [ -s "/home/$ADMIN/.ssh/authorized_keys" ] || die "'$ADMIN' has no SSH key in /home/$ADMIN/.ssh/authorized_keys: refusing to switch off password logins (you would be locked out)"
fi
if [ -z "$PUBIP" ]; then
  PUBIP=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") print $(i + 1)}')
fi
case "$PUBIP" in
  ""|10.*|127.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*|100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*)
    warn "no public IPv4 found (got '${PUBIP:-none}'): the seeder won't list this server; pass --public-ip if this is wrong"
    STATIC="" ;;
  *) STATIC="--static $PUBIP" ;;
esac
echo "domain $DOMAIN  network $NETWORK (P2P $P2P)  public IP ${PUBIP:-?}  source $REPO ($BRANCH)  jobs $JOBS"

# ------------------------------------------------------------------ 2. packages
step "2. packages (Ubuntu's own repositories only)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q || die "apt-get update failed"
apt-get install -y -q build-essential libtool autotools-dev automake autoconf pkg-config bsdmainutils python3 git \
  curl cmake libssl-dev libevent-dev libboost-all-dev libgmp-dev libzmq3-dev libminiupnpc-dev libdb-dev libdb++-dev \
  faketime dnsutils nginx certbot python3-certbot-nginx ufw unattended-upgrades sudo cron \
  || die "package install failed"

# ------------------------------------------------------------------ 3. swap
step "3. swap (the C++ build needs memory)"
MEM_MB=$(awk '/MemTotal/ {print int($2 / 1024)}' /proc/meminfo)
if [ "$MEM_MB" -lt 6000 ] && ! swapon --show=NAME --noheadings | grep -q .; then
  if fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile; then
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    echo "added 4 GB swap (RAM ${MEM_MB} MB)"
  else
    rm -f /swapfile; warn "could not add swap; the build may run out of memory (try --jobs 1)"
  fi
else
  echo "RAM ${MEM_MB} MB, swap: $(swapon --show=SIZE --noheadings | tr '\n' ' ')- nothing to do"
fi

# ------------------------------------------------------------------ 4. smib user
step "4. smib user (runs everything; no password, no sudo)"
if ! id "$SU" >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash "$SU" && passwd -l "$SU" >/dev/null && echo "created user $SU"
else
  echo "user $SU exists"
fi
install -d -o "$SU" -g "$SU" -m 700 "$H/.ssh" "$H/.smib" "$H/backups" "$H/nexa-build-logs" "$H/smib-logs"

# ------------------------------------------------------------------ 5. source
step "5. source code"
if [[ "$REPO" == git@github.com:* ]]; then
  [ -f "$H/.ssh/id_ed25519" ] || as_smib "ssh-keygen -q -t ed25519 -N '' -C 'SMIB server deploy key' -f ~/.ssh/id_ed25519"
  if ! as_smib "ssh-keygen -F github.com >/dev/null"; then
    KEYS=$(ssh-keyscan -t ed25519 github.com 2>/dev/null)
    FP=$(echo "$KEYS" | ssh-keygen -lf - 2>/dev/null | awk '{print $2}')
    [ "$FP" = "$GITHUB_ED25519" ] || die "github.com host key fingerprint is '$FP', expected $GITHUB_ED25519: not trusting it"
    echo "$KEYS" >> "$H/.ssh/known_hosts"; chown "$SU:$SU" "$H/.ssh/known_hosts"; chmod 600 "$H/.ssh/known_hosts"
    echo "github.com host key checked ($FP)"
  fi
fi
if [ -d "$SRC/.git" ]; then
  as_smib "cd ~/nexa && git fetch -q origin && git checkout -q '$BRANCH' && (git symbolic-ref -q HEAD >/dev/null && git merge -q --ff-only '@{u}' || true)" \
    || die "could not update the source in $SRC"
elif ! as_smib "git clone -q --branch '$BRANCH' '$REPO' ~/nexa"; then
  if [[ "$REPO" == git@github.com:* ]]; then
    echo
    echo "The server can't read the private GitHub repo yet. Add this server's key as a READ-ONLY deploy key:"
    echo "  GitHub -> smibcoin/smib -> Settings -> Deploy keys -> Add deploy key"
    echo "  Title: SMIB server    Key (copy the whole line):"
    echo
    cat "$H/.ssh/id_ed25519.pub"
    echo
    echo "Leave 'Allow write access' OFF. Then run this script again with the same options."
    exit 3
  fi
  die "git clone of $REPO failed"
fi
# The chmod below changes file modes; tell git to ignore modes, or later `git pull`s abort ("local changes").
as_smib "git -C ~/nexa config core.fileMode false"
chmod +x "$SRC"/contrib/smib-*/*.sh "$SRC"/contrib/smib-*/*.py 2>/dev/null
echo "source: $(as_smib "cd ~/nexa && git log --oneline -1")"

# ------------------------------------------------------------------ 6. build
step "6. build (no GUI; first build takes 30-90 minutes on a small server)"
BUILT_AT=$(cat "$H/.smib/built-commit" 2>/dev/null || true)
HEAD_AT=$(as_smib "cd ~/nexa && git rev-parse HEAD")
if [ "$BUILT_AT" = "$HEAD_AT" ] && [ -x "$SRC/src/smibd" ]; then
  echo "already built at $HEAD_AT"
else
  LOG="$H/nexa-build-logs/server-build.log"
  echo "building $HEAD_AT (log: $LOG)"
  as_smib "cd ~/nexa && { [ -x configure ] || ./autogen.sh; } && { [ -f Makefile ] || ./configure --with-gui=no --disable-bench; } && make -j$JOBS" \
    > "$LOG" 2>&1 || { tail -n 30 "$LOG"; die "build failed (full log: $LOG)"; }
  echo "$HEAD_AT" > "$H/.smib/built-commit"; chown "$SU:$SU" "$H/.smib/built-commit"
fi
as_smib "~/nexa/src/smibd -version | head -1"

# ------------------------------------------------------------------ 7. SMIB settings
step "7. SMIB settings (~smib/.smib/service.conf)"
CONF="$H/.smib/service.conf"
NEW=$(cat <<EOF
# Written by contrib/smib-server/setup.sh. Edit, then: sudo systemctl restart smib
NETWORK=$NETWORK
POOL_ARGS="--public-stratum-url stratum+tcp://pool.$DOMAIN:7350 --gpu-port 7353 --public-gpu-stratum-url stratum+tcp://pool.$DOMAIN:7353 --explorer-url https://explorer.$DOMAIN --website-url https://www.$DOMAIN"
EXPLORER=1
EXPLORER_ARGS=""
SEEDER=1
SEEDER_ARGS="--zone seed.$DOMAIN --ns seed-ns.$DOMAIN --mbox hostmaster.$DOMAIN --port 5353 $STATIC"
PAYOUT_INTERVAL=600
PAY=0                 # 1 = really send payouts (only after you've checked the dry runs)
EOF
)
if [ -f "$CONF" ] && ! grep -qx "NETWORK=$NETWORK" "$CONF"; then
  # switching networks (e.g. testnet rehearsal -> mainnet at launch): change only that line, keep other edits
  sed -i "s/^NETWORK=.*/NETWORK=$NETWORK/" "$CONF" && echo "switched $CONF to NETWORK=$NETWORK"
fi
if [ -f "$CONF" ] && [ "$(cat "$CONF")" != "$NEW" ]; then
  echo "$NEW" > "$CONF.new"; chown "$SU:$SU" "$CONF.new"
  echo "kept your existing $CONF; the settings this run would write are in $CONF.new (compare: diff $CONF $CONF.new)"
else
  echo "$NEW" > "$CONF"; chown "$SU:$SU" "$CONF"; chmod 600 "$CONF"; cat "$CONF"
fi
# smibd: no config file needed. Its defaults already keep RPC on 127.0.0.1 (cookie authentication), and
# connection/cache sizes suit the server. (In this code base those are "tweaks" with other names; a wrong option
# name in smib.conf stops the node from starting, found by the test server.)

# ------------------------------------------------------------------ 8. systemd service
step "8. systemd service 'smib' (starts at boot, restarts on failure)"
cat > /etc/systemd/system/smib.service <<EOF
[Unit]
Description=SMIB node, pool, explorer, seeder and payouts
After=network-online.target
Wants=network-online.target

[Service]
User=$SU
Group=$SU
WorkingDirectory=$H
ExecStart=$SRC/contrib/smib-bridge/smib-service.sh run
Restart=on-failure
RestartSec=30
TimeoutStopSec=180
LimitNOFILE=8192
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload && systemctl enable smib >/dev/null 2>&1 && echo "smib.service installed and enabled"

# ------------------------------------------------------------------ 9. firewall
step "9. firewall"
if [ "$SKIPFW" = 1 ]; then
  echo "skipped (--skip-firewall)"
else
  # Start from a clean ufw (this script owns the server's firewall; reset keeps backups of the old rules).
  ufw --force reset >/dev/null
  # DNS: the seeder listens on 5353 as the smib user; redirect public port 53 to it (no root Python).
  for f in /etc/ufw/before.rules /etc/ufw/before6.rules; do
    [ -f "$f" ] && ! grep -q "SMIB seeder" "$f" && { printf '# SMIB seeder: DNS port 53 -> 5353\n*nat\n:PREROUTING ACCEPT [0:0]\n-A PREROUTING -p udp --dport 53 -j REDIRECT --to-ports 5353\nCOMMIT\n\n'; cat "$f"; } > "$f.smib" && mv "$f.smib" "$f"
  done
  ufw default deny incoming >/dev/null; ufw default allow outgoing >/dev/null
  ufw allow OpenSSH >/dev/null
  ufw allow 80/tcp comment 'web (HTTPS certificates + redirect)' >/dev/null
  ufw allow 443/tcp comment 'pool site + explorer (HTTPS)' >/dev/null
  ufw allow "$P2P/tcp" comment "SMIB $NETWORK P2P" >/dev/null
  ufw allow 7350/tcp comment 'SMIB stratum pool' >/dev/null
  ufw allow 7353/tcp comment 'SMIB stratum pool, GPU port' >/dev/null
  ufw allow 53/udp comment 'SMIB DNS seeder' >/dev/null
  ufw allow 5353/udp comment 'SMIB DNS seeder (after redirect)' >/dev/null
  ufw --force enable >/dev/null || die "ufw enable failed"
  ufw status verbose | sed -n '1,30p'
fi

# ------------------------------------------------------------------ 10. web server + HTTPS
step "10. web server (nginx in front of the pool site and the explorer)"
cat > /etc/nginx/conf.d/smib-limits.conf <<'EOF'
# SMIB: per-visitor request limits and no version banner
limit_req_zone $binary_remote_addr zone=smib:10m rate=10r/s;
limit_conn_zone $binary_remote_addr zone=smibconn:10m;
server_tokens off;
EOF
site() {  # $1 = name, $2 = local port
  cat <<EOF
server {
    listen 80;
    listen [::]:80;
    server_name $1.$DOMAIN;
    client_max_body_size 16k;
    limit_req zone=smib burst=40 nodelay;
    limit_conn smibconn 20;
    location / {
        limit_except GET HEAD { deny all; }
        proxy_pass http://127.0.0.1:$2;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_connect_timeout 5s;
        proxy_read_timeout 20s;
    }
}
EOF
}
{ site pool 7351; echo; site explorer 7352; echo
  cat <<'EOF'
# anything else (scanners asking for the bare IP): close the connection
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    return 444;
}
EOF
  # Same for HTTPS once a certificate exists (otherwise https://<bare IP> would show the first site).
  # nginx 1.18 (Ubuntu 22.04) has no ssl_reject_handshake, so it presents our certificate and closes.
  if [ -f "/etc/letsencrypt/live/pool.$DOMAIN/fullchain.pem" ]; then
    cat <<EOF
server {
    listen 443 ssl default_server;
    listen [::]:443 ssl default_server;
    server_name _;
    ssl_certificate /etc/letsencrypt/live/pool.$DOMAIN/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/pool.$DOMAIN/privkey.pem;
    return 444;
}
EOF
  fi
} > /etc/nginx/sites-available/smib
ln -sf /etc/nginx/sites-available/smib /etc/nginx/sites-enabled/smib
rm -f /etc/nginx/sites-enabled/default
nginx -t 2>&1 | tail -1 && { systemctl reload nginx 2>/dev/null || systemctl restart nginx || service nginx restart; }
if [ -d "/etc/letsencrypt/live/pool.$DOMAIN" ]; then
  # certificates exist (earlier run): put the HTTPS settings back into the freshly written site file
  certbot install --nginx -n --cert-name "pool.$DOMAIN" --redirect -d "pool.$DOMAIN" -d "explorer.$DOMAIN" \
    && echo "HTTPS re-applied (certificates renew automatically)" || warn "certbot install failed"
elif [ -n "$LEMAIL" ]; then
  ok=1
  for n in pool explorer; do
    got=$(dig +short "$n.$DOMAIN" A | tail -1)
    [ "$got" = "$PUBIP" ] || { warn "$n.$DOMAIN points to '${got:-nothing}', not $PUBIP: skipping HTTPS (set the DNS records, wait, run again)"; ok=0; }
  done
  if [ "$ok" = 1 ]; then
    certbot --nginx -n --agree-tos --email "$LEMAIL" --redirect -d "pool.$DOMAIN" -d "explorer.$DOMAIN" \
      || warn "certbot failed (see /var/log/letsencrypt/letsencrypt.log)"
  fi
else
  echo "HTTPS: not requested yet (add --letsencrypt-email you@example.com once DNS points here)"
fi

# ------------------------------------------------------------------ 11. SSH hardening
step "11. SSH"
if [ "$SKIPSSH" = 1 ]; then
  echo "skipped (--skip-ssh)"
elif [ -z "$ADMIN" ]; then
  warn "SSH not hardened: pass --admin <your login user> (with an SSH key) to switch off password and root logins"
else
  usermod -aG sudo "$ADMIN"
  # 10-: sshd uses the first value it reads, so this must sort before cloud images' 50-cloud-init.conf
  cat > /etc/ssh/sshd_config.d/10-smib.conf <<'EOF'
# SMIB server: keys only, no root login
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
MaxAuthTries 4
EOF
  if sshd -t; then systemctl reload ssh 2>/dev/null || systemctl reload sshd; echo "SSH: keys only, no root login (user $ADMIN can sudo)"
  else rm -f /etc/ssh/sshd_config.d/10-smib.conf; warn "sshd rejected the new settings; left SSH unchanged"; fi
fi

# ------------------------------------------------------------------ 12. automatic security updates
step "12. automatic security updates"
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' > /etc/apt/apt.conf.d/20auto-upgrades
# Some fixes (kernel, core libraries) only take effect after a restart. Restart by itself only when an update needs
# it (/var/run/reboot-required), at 08:30 UTC = early morning in the Americas, afternoon in Asia. The smib service
# starts again at boot (systemd), so the outage is about a minute; the health check may report one failed run.
REBOOT_LOCAL=$(TZ=$(cat /etc/timezone 2>/dev/null || echo UTC) date -d "08:30 UTC" +%H:%M)
cat > /etc/apt/apt.conf.d/52smib-reboot <<EOF
// SMIB: restart automatically when an update requires it, at 08:30 UTC ($REBOOT_LOCAL server time)
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-WithUsers "true";
Unattended-Upgrade::Automatic-Reboot-Time "$REBOOT_LOCAL";
EOF
echo "on (security updates install daily; when one needs a restart, the server restarts at 08:30 UTC)"
[ -f /var/run/reboot-required ] && echo "note: a restart is already pending; it will happen at 08:30 UTC (or now: sudo reboot)"

# ------------------------------------------------------------------ 13. wallet backups
step "13. daily wallet backup (~smib/backups, last 14 kept)"
cat > /etc/cron.d/smib-backup <<EOF
# SMIB: back up the pool wallet every day at 03:17 (copy these off the server now and then: see README)
17 3 * * * $SU $SRC/contrib/smib-server/backup-wallet.sh $NETWORK >> $H/smib-logs/backup.log 2>&1
EOF
echo "installed /etc/cron.d/smib-backup"
if [ -n "$BNFS" ]; then
  [[ "$BNFS" =~ ^[A-Za-z0-9.-]+:/[A-Za-z0-9._/-]*$ ]] || die "--backup-nfs should look like 1.2.3.4:/export/path"
  apt-get install -y -q nfs-common rsync >/dev/null || die "could not install nfs-common"
  cat > /usr/local/sbin/smib-offsite-backup <<EOF
#!/bin/bash
# SMIB: copy ~smib/backups to Cherry Servers Backup Storage (NFS $BNFS), keep 60 days there. Written by setup.sh.
set -u
M=/mnt/smib-offsite; mkdir -p "\$M"
mountpoint -q "\$M" || mount -t nfs -o soft,timeo=100,retrans=2 "$BNFS" "\$M" || { echo "\$(date -u '+%F %T') mount of $BNFS FAILED"; exit 1; }
mkdir -p "\$M/$(hostname)"
rsync -a "$H/backups/" "\$M/$(hostname)/" && echo "\$(date -u '+%F %T') copied \$(ls "$H/backups" | wc -l) backups to $BNFS"
find "\$M/$(hostname)" -name 'wallet-*.dat' -mtime +60 -delete
umount "\$M"
EOF
  chmod 700 /usr/local/sbin/smib-offsite-backup
  echo "47 3 * * * root /usr/local/sbin/smib-offsite-backup >> $H/smib-logs/offsite-backup.log 2>&1" > /etc/cron.d/smib-offsite-backup
  /usr/local/sbin/smib-offsite-backup && echo "off-server backup: works (daily at 03:47)" || warn "off-server backup to $BNFS failed (is Backup Storage enabled for this server, and NFS allowed for its IP?)"
else
  echo "off-server copy: not set up (add --backup-nfs HOST:/PATH; see README 'Backups')"
fi

# ------------------------------------------------------------------ 14. start + checks
step "14. start and check"
if [ "$NOSTART" = 1 ]; then
  echo "not started (--no-start): sudo systemctl start smib"
else
  systemctl restart smib
  echo "waiting for the node, pool, explorer and seeder (up to 2 minutes)..."
  for _ in $(seq 1 24); do
    sleep 5
    curl -fs -o /dev/null http://127.0.0.1:7351/ && curl -fs -o /dev/null http://127.0.0.1:7352/ && break
  done
  as_smib "SMIB_SERVICE_CONF=~/.smib/service.conf ~/nexa/contrib/smib-bridge/smib-service.sh status" | sed -n '1,12p'
  check() { if eval "$2" >/dev/null 2>&1; then echo "  ok    $1"; else echo "  FAIL  $1"; WARNINGS+=("check failed: $1"); fi; }
  # --resolve: talk to this server for both http and https (follows the HTTPS redirect once certificates exist)
  R="--resolve pool.$DOMAIN:80:127.0.0.1 --resolve pool.$DOMAIN:443:127.0.0.1 --resolve explorer.$DOMAIN:80:127.0.0.1 --resolve explorer.$DOMAIN:443:127.0.0.1"
  check "pool site via nginx (pool.$DOMAIN)" "curl -fsL $R http://pool.$DOMAIN/ | grep -q 'SMIB pool'"
  check "explorer via nginx (explorer.$DOMAIN)" "curl -fsL $R http://explorer.$DOMAIN/ | grep -qi 'explorer'"
  check "unknown host names are refused (http)" "! curl -fs -H 'Host: other.example' http://127.0.0.1/"
  if [ -d "/etc/letsencrypt/live/pool.$DOMAIN" ]; then
    check "HTTPS certificate valid (pool.$DOMAIN)" "curl -fs $R https://pool.$DOMAIN/ -o /dev/null"
    check "unknown host names are refused (https)" "! curl -fsk https://127.0.0.1/"
  fi
  check "stratum port 7350 open" "timeout 3 bash -c '</dev/tcp/127.0.0.1/7350'"
  check "GPU stratum port 7353 open" "timeout 3 bash -c '</dev/tcp/127.0.0.1/7353'"
  check "DNS seeder answers (seed.$DOMAIN on 5353)" "dig +short +time=2 +tries=1 @127.0.0.1 -p 5353 seed.$DOMAIN NS | grep -q seed-ns"
  check "explorer/pool not exposed directly" "! ss -ltn | grep -E '0.0.0.0:(7351|7352) '"
fi

# ------------------------------------------------------------------ 15. next steps
step "15. next steps"
cat <<EOF
DNS records at Porkbun (smibcoin.com -> DNS) pointing at this server ($PUBIP):
  A   pool.$DOMAIN       $PUBIP
  A   explorer.$DOMAIN   $PUBIP
  A   seed-ns.$DOMAIN    $PUBIP
  NS  seed.$DOMAIN       seed-ns.$DOMAIN
HTTPS: $([ -d "/etc/letsencrypt/live/pool.$DOMAIN" ] && echo "on (certificates renew automatically)" || echo "run this script again with --letsencrypt-email <address> once DNS points here")
Updates:  security updates daily; automatic restart at 08:30 UTC only when an update needs one
Off-server backup: $([ -f /etc/cron.d/smib-offsite-backup ] && echo "on, daily 03:47 (log: ~smib/smib-logs/offsite-backup.log)" || echo "off (see README 'Backups')")
Miners:   stratum+tcp://pool.$DOMAIN:7350   (username = SMIB address, optionally .rigname)
GPUs:     stratum+tcp://pool.$DOMAIN:7353   (GPU-only port: low starting difficulty, no ASICs)
Status:   sudo -u smib ~smib/nexa/contrib/smib-bridge/smib-service.sh status
Logs:     ~smib/smib-logs/  and  sudo journalctl -u smib
Payouts are a DRY RUN until you set PAY=1 in ~smib/.smib/service.conf and restart (sudo systemctl restart smib).
EOF
if [ ${#WARNINGS[@]} -gt 0 ]; then echo; echo "Warnings:"; printf '  - %s\n' "${WARNINGS[@]}"; fi
echo; echo "SETUP FINISHED"
