[Website](https://smibcoin.com) | [Getting started](doc/smib/getting-started.md) | [Mining](doc/smib/mining.md) | [Release notes](doc/smib/release-notes.md)

# SMIB: "So mote it be"

SMIB is a proof-of-work cryptocurrency mined with the original **NexaPow** algorithm,
so existing NexaPow GPU miners and ASICs (DragonBall A21, Matchbox) can mine it.
It is a fork of the [Nexa](https://gitlab.com/nexa/nexa) full node 2.2.0.1, with its
own network, its own genesis block and **no premine**.

> **Status: pre-launch.** The main network has not launched yet; the launch date will be
> announced on [smibcoin.com](https://smibcoin.com).

| | |
|---|---|
| Proof of work | NexaPow (original; Nexa's Tailstorm proof of work is off) |
| Block time | 2 minutes |
| Block reward | 10,000,000 SMIB, halving every 1,050,000 blocks (~4 years) |
| Max supply | 21 trillion SMIB (2 decimal places) |
| Premine | none |
| Addresses | `smib:` (testnet `smibtest:`) |
| Ports | P2P 7328, RPC 7327 (testnet 7330 / 7329) |
| Fair launch | difficulty launch anchor + 2-hour half-life (see [Mining](doc/smib/mining.md)) |

## Programs

`smib-qt` (wallet with a window), `smibd` (node), `smib-cli` (RPC client),
`smib-tx` (offline transaction tool), `smib-miner` (CPU test miner).
See [Getting started](doc/smib/getting-started.md).

## Building

SMIB builds exactly like Nexa (autotools). On Ubuntu 22.04:

```bash
./autogen.sh
./configure            # add --with-gui=no for a node without the wallet window
make -j$(nproc)
src/test/test_nexa     # unit tests
```

Library packages and other platforms: [Unix build notes](doc/build-unix.md),
[Windows (cross-compile) notes](doc/build-windows.md), [dependencies](doc/dependencies.md).
Nexa's other documents in [`doc/`](doc/) describe the protocol SMIB inherits; where they
say `nexad`, `nexa-cli` or `nexa:`, read `smibd`, `smib-cli` and `smib:`.

## Contact

- Bugs: bugs@smibcoin.com
- Security problems: security@smibcoin.com (please report privately)

SMIB is not affiliated with, or endorsed by, any Masonic body.

## Credits and license

SMIB is built on the work of the [Nexa](https://gitlab.com/nexa/nexa), Bitcoin Unlimited
and Bitcoin Core developers. Protocol specification: [spec.nexa.org](https://spec.nexa.org).

Released under the terms of the [MIT software license](http://www.opensource.org/licenses/mit-license.php).
See [COPYING](COPYING) for more information.

This product includes software developed by the OpenSSL Project for use in the
[OpenSSL Toolkit](https://www.openssl.org/). This product includes cryptographic software
written by Eric Young ([eay@cryptsoft.com](mailto:eay@cryptsoft.com)), and UPnP software
written by Thomas Bernard.
