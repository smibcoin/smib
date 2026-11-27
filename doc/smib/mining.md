# Mining SMIB

SMIB uses the **original NexaPow** proof of work, unchanged from Nexa. Hardware and
software that mine Nexa with NexaPow can mine SMIB: GPU miners and NexaPow ASICs
such as the DragonBall A21 and the Matchbox.

> **Status: pre-launch.** Mainnet mining starts at the launch time announced on
> https://smibcoin.com. Pool addresses will be published there.

## Key facts

| | |
|---|---|
| Algorithm | NexaPow (original; Nexa's newer Tailstorm proof of work is off) |
| Block time | 2 minutes on average |
| Block reward | 10,000,000 SMIB, halving every 1,050,000 blocks (about 4 years) |
| Maximum supply | 21 trillion SMIB |
| Premine | None. The genesis block pays nothing. |
| Coinbase maturity | 5,000 blocks (about 7 days) before mined coins can be spent |
| Difficulty adjustment | ASERT, every block |

## A fair start

New coins are often mined out in the first hours, when large miners arrive and
the difficulty is still at its minimum. SMIB avoids this:

- **Block 1 starts at a realistic difficulty** (about 10 GH/s of hashrate), not the minimum.
- The difficulty follows a **launch schedule**: blocks timestamped before the launch
  time are exponentially harder, so nobody can mine early.
- For the launch, the difficulty reacts within hours (2-hour half-life) rather than days.
- The genesis block is mined a few hours before launch, and its text and time are
  published, so anyone can check that nothing was mined in advance.

## Pool mining

SMIB pools speak the same stratum protocol (Echelon) that NexaPow miners already use.
In your miner's pool settings:

| Setting | Value |
|---|---|
| URL | `stratum+tcp://<pool address>:<port>` (published at launch) |
| Worker | `<your smib: address>.<rig name>`, e.g. `smib:nqtsq5g5...xyz.rig1` |
| Password | leave blank (or `x`) |

Payouts go to the address before the dot, so **use your own `smib:` address**
from the SMIB wallet (Receive tab).

## Solo mining

Run a full node (`smibd`, or `smib-qt` with `-server`) with a wallet. Mining software
gets work from the node over RPC (`getminingcandidate` / `submitminingsolution`).
`smib-miner` is a CPU miner for testing; it is far too slow for real mining.
The node only hands out work when it has at least one peer and is in sync.

## Help

Questions and bug reports: bugs@smibcoin.com
