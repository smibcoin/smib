# Getting started with SMIB

SMIB ("So mote it be") is a proof-of-work cryptocurrency mined with the original
**NexaPow** algorithm. It is a fork of the Nexa full node with its own network,
its own genesis block and no premine.

> **Status: pre-launch.** The SMIB main network has not launched yet. Until it
> does, the wallet starts, but it shows 0 connections and no blocks. The launch
> date will be announced on https://smibcoin.com.

## The programs

| Program | What it is |
|---|---|
| `smib-qt` | The wallet with a window (a full node plus a wallet). Most people want this one. |
| `smibd` | The node without a window (for servers, pools and miners). |
| `smib-cli` | Sends commands to a running `smibd` or `smib-qt -server`. |
| `smib-tx` | Creates and edits raw transactions offline. |
| `smib-miner` | A simple CPU miner for testing; real mining uses GPUs or NexaPow ASICs. |

## Where SMIB keeps its files

| | Windows | Linux |
|---|---|---|
| Data folder | `%APPDATA%\SMIB` | `~/.smib` |
| Wallet file | `%APPDATA%\SMIB\wallet.dat` | `~/.smib/wallet.dat` |
| Settings file (optional) | `%APPDATA%\SMIB\smib.conf` | `~/.smib/smib.conf` |
| Log | `%APPDATA%\SMIB\debug.log` | `~/.smib/debug.log` |

Testnet data goes in a `testnet` subfolder.

## Keep your coins safe

1. **Encrypt the wallet:** Settings → Encrypt Wallet. Choose a strong passphrase and
   write it down somewhere safe. If you lose it, nobody can recover your coins.
2. **Back it up:** File → Backup Wallet. Keep copies off this computer (e.g. a USB
   stick in a safe place). Make a new backup after encrypting.
3. Never share `wallet.dat`, your passphrase or private keys with anyone, including
   anyone claiming to be SMIB support.

## Addresses and payment links

- Mainnet addresses start with **`smib:`**, testnet addresses with `smibtest:`.
- Amounts are shown in **SMIB** (also kSMIB and MSMIB). One SMIB has 2 decimal places.
- `smib:` payment links open the wallet when it is installed.

## Network

| | Mainnet | Testnet |
|---|---|---|
| P2P port | 7328 | 7330 |
| RPC port | 7327 | 7329 |

To help the network, allow incoming connections on the P2P port.

## Help and contact

- Website: https://smibcoin.com
- Bug reports: bugs@smibcoin.com
- Security problems: security@smibcoin.com (please report privately first)

SMIB is not affiliated with, or endorsed by, any Masonic body.
