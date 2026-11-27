# SMIB block explorer

`explorer.py` reads a SMIB node over RPC, keeps its own index in SQLite, and serves web pages
and a JSON API. Python 3 standard library only; the node needs no extra options.

```bash
python3 contrib/smib-explorer/explorer.py --network testnet      # node RPC 7329, cookie ~/.smib/testnet
python3 contrib/smib-explorer/explorer.py                        # mainnet: node RPC 7327, cookie ~/.smib
# then open http://127.0.0.1:7352/
```

Options: `--network mainnet|testnet|regtest`, `--rpc-url`, `--datadir` (where the node's `.cookie` is;
the node's `-datadir` works too), `--rpc-user/--rpc-password`, `--db` (default
`~/.smib/explorer-<network>.db`), `--listen` (default 127.0.0.1), `--port` (default 7352),
`--poll` (seconds between checks for new blocks, default 5).

## Pages and API

| Page | JSON |
|---|---|
| `/` latest blocks and chain stats | `/api/stats` |
| `/block/<height or hash>` | `/api/block/<..>` |
| `/tx/<txidem, txid or outpoint>` (also unconfirmed ones) | `/api/tx/<..>` |
| `/address/<smib:...>?page=N` balance, received, history | `/api/address/<..>` |
| `/search?q=...` (redirects) | |

## How it works

- Every block is read with `getblock <hash> 2`. Each output is stored as outpoint → address, value,
  height, and the transaction that later spent it. That is what makes address pages possible
  (the node has no address index).
- **Nexa sorts the transactions in a block by id**, so a transaction can appear before the one
  whose coins it spends. The indexer therefore stores all of a block's outputs first, then the spends.
- Reorgs: on each poll the stored block hashes are compared with the node's from the tip down;
  anything above the fork is rolled back and re-indexed.
- Amounts are integers in base units (1 SMIB = 100).
- Zero-value outputs with no address (each coinbase's `OP_RETURN` data, genesis) are stored but
  can never be spent.

## Testing

`python3 contrib/smib-explorer/explorer_test.py` starts a throwaway regtest node, makes blocks and
payments, and checks the index against the node: all block hashes, every output's spent/unspent
state and value (`gettxout`), the UTXO total (`gettxoutsetinfo`), a forced reorg (`invalidateblock`),
syncing from a background thread, and every page and API answer (including HTML escaping of a
`<script>` search). All checks pass (2026-11-27).

## Publishing it (launch checklist)

- Run it next to an always-on SMIB node (main PC or a small server), as a service like the pool.
- Keep it on 127.0.0.1 and publish through HTTPS: a reverse proxy (Caddy/nginx) or a Cloudflare
  Tunnel to `explorer.smibcoin.com` (a CNAME at Porkbun). Don't open port 7352 directly.
- Pages have a strict Content-Security-Policy (no scripts, no outside requests), and all chain data
  (addresses, OP_RETURN text) is HTML-escaped.
- Then set the wallet's explorer link (`src/qt/optionsmodel.cpp`, default is empty) to
  `https://explorer.smibcoin.com/tx/%s` and link the explorer from the website.
- First index of a long chain: one `getblock` per block; at launch the chain is short, so this is quick.
