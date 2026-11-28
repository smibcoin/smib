# SMIB server

One rented Linux server runs everything public, so no home PC has to stay on:

| What | Reached at | Runs as |
|---|---|---|
| SMIB node | P2P port 7328 (mainnet) / 7330 (testnet) | `smibd` |
| DNS seeder | `seed.smibcoin.com` (UDP 53, redirected to 5353) | `seeder.py` |
| Mining pool | `stratum+tcp://pool.smibcoin.com:7350` | `echelon_bridge.py` |
| Pool website | `https://pool.smibcoin.com` | `stats_page.py` behind nginx |
| Block explorer | `https://explorer.smibcoin.com` | `explorer.py` behind nginx |
| Payouts | every 10 minutes (dry run until `PAY=1`) | `payouts.py` |

All of it runs as the unprivileged `smib` user under one systemd service (`smib`), supervised by
`contrib/smib-bridge/smib-service.sh` (restarts anything that dies). `setup.sh` installs and configures it all.

## 1. Choose and rent the server

- **Provider:** one that allows crypto nodes. Ask support in writing first, e.g.:
  > We'd like to run, on a VPS: a full node of our own open-source proof-of-work cryptocurrency (SMIB), a small
  > DNS seeder, a block explorer website and a mining pool server (it hands out work to our miners and checks
  > their results; no mining happens on the VPS). Is this allowed under your terms?
  Avoid Hetzner (bans any crypto use). Candidates: Contabo, OVHcloud, Cherry Servers (CLAUDE.md has notes).
- **Size:** Ubuntu **22.04**, 2+ vCPU, 4+ GB RAM, 40+ GB disk, a fixed public IPv4.
- **Login:** choose "SSH key" when creating it (not a password). Make the key on Windows once, in PowerShell:
  ```powershell
  ssh-keygen -t ed25519 -C "SMIB server admin"
  ```
  Press Enter for the default file; set a passphrase. Paste the contents of `C:\Users\<you>\.ssh\id_ed25519.pub`
  into the provider's "SSH key" box.

## 2. First login and your admin account

```powershell
ssh root@<server IP>
```
On the server (as root), make your own login with sudo, using the same key:
```bash
adduser youradmin                      # choose a password: it's for sudo, not for logging in
usermod -aG sudo youradmin
mkdir -p /home/youradmin/.ssh && cp ~/.ssh/authorized_keys /home/youradmin/.ssh/
chown -R youradmin:youradmin /home/youradmin/.ssh && chmod 700 /home/youradmin/.ssh
```
Check in a **second** window that `ssh youradmin@<server IP>` works and `sudo true` accepts the password,
before going on (setup switches root and password logins off).

## 3. Run the setup

Get the script onto the server (it's in the private repo, so copy it from the website kit, a release, or paste it),
then:
```bash
sudo bash setup.sh --domain smibcoin.com --network testnet --admin youradmin
```
- First run stops at step 5 and prints a **deploy key**. In GitHub: SMIB repo → Settings → Deploy keys → Add,
  title "SMIB server", paste the key, leave **Allow write access off**. Run the same command again.
- Step 6 compiles SMIB (30–90 minutes on a small server). Later runs skip it unless the code changed.
- It ends with checks (`ok` / `FAIL`) and the DNS records to create.

## 4. DNS (Porkbun → smibcoin.com → DNS)

| Type | Host | Answer |
|---|---|---|
| A | `pool` | server IP |
| A | `explorer` | server IP |
| A | `seed-ns` | server IP |
| NS | `seed` | `seed-ns.smibcoin.com` |

Wait until `nslookup pool.smibcoin.com` shows the server IP, then add HTTPS (this agrees to the Let's Encrypt terms):
```bash
sudo bash setup.sh --domain smibcoin.com --network testnet --admin youradmin --letsencrypt-email the project email (see https://www.smibcoin.com)
```
Certificates renew automatically. Check the seeder from any PC: `nslookup -type=NS seed.smibcoin.com`.

## 5. Miners

Point the Matchboxes (and anyone else) at `stratum+tcp://pool.smibcoin.com:7350`, username = SMIB address
(optionally `.rigname`), password `x`. The pool site shows them within a minute.

## Day to day

| Task | Command (on the server) |
|---|---|
| Status | `sudo -u smib ~smib/nexa/contrib/smib-bridge/smib-service.sh status` |
| Logs | `ls ~smib/smib-logs/` · `sudo journalctl -u smib -n 50` |
| Restart | `sudo systemctl restart smib` |
| Settings | `sudo -u smib nano ~smib/.smib/service.conf`, then restart |
| Update SMIB | `sudo bash ~smib/nexa/contrib/smib-server/setup.sh <same options>` (pulls, rebuilds if changed, restarts) |
| Turn on real payouts | set `PAY=1` in `service.conf`, restart (only after checking the dry runs in `payouts-*.log`) |

## Backups

**Off the server (recommended):** Cherry Servers includes Backup Storage. In the portal: the server →
**Backup Storage** → enable it if needed and note the **NFS** address (like `1.2.3.4:/export/...`); access is
limited to this server's IP, so no password is stored. Then on the server:
```bash
sudo -u smib git -C ~smib/nexa pull
sudo bash ~smib/nexa/contrib/smib-server/setup.sh --domain smibcoin.com --network testnet --admin youradmin \
     --backup-nfs <NFS address>
```
It copies `~smib/backups` there every day at 03:47 (keeps 60 days) and logs to `~smib/smib-logs/offsite-backup.log`.

Every day at 03:17 the pool wallet is backed up to `~smib/backups/` (newest 14 kept). Copy them off the
server now and then, e.g. from Windows PowerShell:
```powershell
scp youradmin@<server IP>:/home/smib/backups/* .\smib-backups\
```
(`youradmin` needs read access: `sudo cp ~smib/backups/* ~ && sudo chown youradmin ~/wallet-*` on the server first,
then delete those copies.) Keep only what payouts need in the pool wallet.

## Security summary

- SSH: keys only, no root login, sudo only for the admin account.
- Firewall (ufw): only SSH, 80/443, the P2P port, 7350 and DNS are open. Pool site (7351), explorer (7352) and
  the node's RPC stay on 127.0.0.1; nginx publishes the two sites with per-visitor request limits; any other
  host name gets the connection closed.
- Everything SMIB runs as `smib` (no password, no sudo); the GitHub key is read-only.
- Ubuntu security updates install automatically; when one needs a restart, the server restarts by itself at
  08:30 UTC (about a minute; everything starts again on its own).

## Launch day

**Never mine on the server.** Cherry Servers' fair use policy prohibits cryptocurrency mining, and
`launch.sh` mines the genesis block (and its checks mine test blocks), so run `launch.sh` on the laptop
(one-off, about an hour), push the launch commit and tag, and let GitHub CI build the Windows installer from the
tag. Then on the server: `sudo bash setup.sh ... --network mainnet` (pulls the launch commit, rebuilds, switches the
service to mainnet). Don't run `smib-miner`, `cpu_miner_test.py` or `pool_security_test.py` here either (they mine
test shares). See CLAUDE.md "Launch day".
