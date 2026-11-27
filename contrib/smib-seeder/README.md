# SMIB DNS seeder

New SMIB nodes look up `seed.smibcoin.com` (mainnet `vSeeds` in `src/chainparams.cpp`) to find their
first peers. `seeder.py` is the DNS server that answers that name with the IPs of working SMIB nodes.
Python 3 standard library only.

## How it works

- It runs next to an always-on SMIB node and reads that node's peers over RPC every minute.
- It serves only peers the node **connected out to on the default P2P port** (7328 on mainnet): an
  outbound connection proves the peer accepts connections. Private/local addresses are skipped.
  `--static <ip>` adds addresses that are always served (e.g. the seed server's own node).
- Answers: up to 16 random `A` records (and `AAAA` for IPv6), shuffled per query, TTL 60 s; `NS` and `SOA`
  for the zone; the same `A` records for `x<hex>.seed.smibcoin.com` (service-bit style names). Other
  names in the zone get NXDOMAIN, names outside it REFUSED; malformed packets are dropped.

## Run it (launch checklist)

On a server with a **fixed public IP** and an SMIB node with open port 7328:

```bash
python3 contrib/smib-seeder/seeder.py --zone seed.smibcoin.com --ns seed-ns.smibcoin.com \
  --mbox hostmaster.smibcoin.com --static <server public IP> --port 5353
# DNS must be on UDP 53, which needs root. Redirect 53 to 5353 instead of running Python as root:
sudo iptables  -t nat -A PREROUTING -p udp --dport 53 -j REDIRECT --to-ports 5353
sudo ip6tables -t nat -A PREROUTING -p udp --dport 53 -j REDIRECT --to-ports 5353   # if the server has IPv6
```

Open UDP 53 (and TCP/UDP 7328 for the node) in the server's firewall.

DNS records at Porkbun (smibcoin.com → DNS):

| Type | Host | Answer |
|---|---|---|
| A | `seed-ns` | the server's public IP |
| NS | `seed` | `seed-ns.smibcoin.com` |

The NS record hands `seed.smibcoin.com` to the seeder. Check with `dig seed.smibcoin.com A` from anywhere.
Don't touch the email (MX/SPF) or website (`www`, root forward) records.

At launch there are few nodes: run 2–3 always-on nodes (main PC, a small VPS) and list them with
`--static`. A second seeder on another server (e.g. `seed2.smibcoin.com`) adds redundancy: add it to
`vSeeds` too.

## Testing

`python3 contrib/smib-seeder/seeder_test.py` checks the DNS answers (record types, 512-byte limit,
shuffling, NXDOMAIN/REFUSED, 3,000 random junk packets, a pointer loop, address filtering).
`--live` also starts two regtest nodes and the real seeder and queries it with `dig`. All pass (2026-11-27).
