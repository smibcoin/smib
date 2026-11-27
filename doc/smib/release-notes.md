# SMIB release notes

## v2.2.0.1, pre-launch build (November 2026)

The first SMIB build. It is based on the Nexa full node 2.2.0.1 and keeps Nexa's
version number, so it is easy to tell which Nexa release SMIB is built on.

This build is for testing before the mainnet launch. **The mainnet genesis block will
be replaced at launch**, so any mainnet chain data from this build will have to be deleted
then. Wallet keys (`wallet.dat`) can be kept.

### SMIB's own network

- New network identity: name "SMIB", `smib:` addresses, ports 7328 (P2P) and 7327 (RPC),
  separate data folder (`%APPDATA%\SMIB`, `~/.smib`) and settings file `smib.conf`.
  SMIB and Nexa nodes cannot connect to each other.
- New genesis blocks, no premine, no Nexa DNS seeds or checkpoints.
- Economics are the same as Nexa: 2-minute blocks, 10,000,000 SMIB per block, halving
  about every 4 years, 21 trillion maximum supply.
- Proof of work: the original NexaPow. Nexa's newer Tailstorm proof of work stays off.

### Fair launch

- A difficulty "launch anchor": block 1 starts at a realistic difficulty, and blocks
  timestamped before the launch time are exponentially harder.
- Difficulty half-life of 2 hours (Nexa: 2 days), so difficulty follows hashrate
  changes quickly in the first days.
- Nexa's fork-1 rules are active from the genesis block.

### Programs and wallet

- Programs renamed: `smib-qt`, `smibd`, `smib-cli`, `smib-tx`, `smib-miner`.
- Wallet rebranded: SMIB units (SMIB, kSMIB, MSMIB), `smib:` payment links, SMIB
  "perfect ashlar" artwork (placeholder), own settings, so it never reads a Nexa
  wallet's settings.
- No third-party block explorer is set by default.
- Windows installer: installs to `C:\Program Files\SMIB`, registers `smib:` links.

### Fixes (compared with Nexa 2.2.0.1)

- Pay-to-script-hash rules are now correctly applied to SMIB's main network.
- CAPD (message pool): fixed a proof-of-work solver bug that, on Windows, produced
  messages with an invalid nonce.
- Windows: several test-suite problems caused by Windows' 32-bit `long` type.
  All unit tests pass on Windows and Linux.

### Known limitations

- Not yet code-signed: Windows shows an "unknown publisher" warning.
- No DNS seeds yet, so the wallet cannot find peers on its own until launch.
- Translations other than English still contain Nexa's wording in places.
- The logo is a placeholder.

Contact: bugs@smibcoin.com (bugs), security@smibcoin.com (security problems).
