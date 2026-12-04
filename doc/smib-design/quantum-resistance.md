# Design note: quantum-resistant signatures for SMIB

Status: **proposal, post-launch.** Nothing here is implemented. Written 2026-12-04.
Not part of the January 9, 2027 mainnet launch.

## 1. Summary

SMIB can get quantum-resistant (post-quantum, "PQ") signatures **without redoing the coin**.
Signatures are one replaceable part of the system. The proof of work (NexaPow), the chain,
the block format, the pool, the explorer and existing coins all stay as they are.

The plan has three stages:

1. **Now (free):** rely on hashed addresses and no address reuse (section 3).
2. **Research (no consensus change):** prototype a hash-based one-time signature written
   purely in Nexa script templates (section 5). If it fits the script limits, PQ addresses
   become possible with only wallet changes.
3. **Upgrade (scheduled fork):** add a native PQ signature-check opcode for a NIST-standard
   scheme (ML-DSA or SLH-DSA), activated by time like Nexa's earlier forks (section 6).

Users then move coins to the new address type at their own pace. Old addresses keep working.

## 2. What a quantum computer threatens

| Part | Quantum threat | Why |
|---|---|---|
| Signatures (Schnorr / ECDSA on secp256k1) | **Broken** by a large enough quantum computer (Shor's algorithm) | Anyone who sees a public key could derive the private key and forge spends |
| Address hashes (HASH160 / SHA-256) | Weakened only slightly (Grover's algorithm) | 160/256-bit hashes keep a large security margin |
| Proof of work (NexaPow) | Minor speed-up at most (Grover) | Mining stays a hashing race; no change needed |

So the job is to replace **how coins are authorized to be spent**, nothing else.

No quantum computer today can break secp256k1, and most public estimates put that years away.
This is planned work, not an emergency. Rushing new cryptography into consensus code is
the bigger risk.

## 3. Protection SMIB already has (no code change)

- A SMIB address commits to a **hash** of the owner's script/public key. The public key is
  revealed only when coins are **spent** from that address.
- Coins sitting at an address that has **never sent** anything do not expose a public key,
  so a quantum attacker has nothing to work on until the owner spends.
- The wallet already hands out a fresh address for every receive, and change goes to a new
  address.

**User guidance to publish (docs/FAQ):** don't reuse addresses. Once you've spent from an
address, treat it as used and move remaining coins to a fresh one.

**Remaining exposure:**
- addresses that were reused;
- the short window between broadcasting a spend and it being mined (a very fast quantum
  attacker could race it);
- public keys revealed in other ways (multisig setups, token authorities, shared xpubs).

## 4. What already makes this easier in our code base

Checked in `src/script/script.h` and `src/script/pushtxstate.h` (2.2.0.1-based `main`):

- **Big signatures fit.** The 520-byte push limit (`GENESIS_MAX_SCRIPT_ELEMENT_SIZE`) was
  relaxed in Fork 1, which is active on SMIB from genesis. The stack can now hold up to
  1 MB (`MAX_SCRIPT_STACK_SIZE`), and script templates up to 100,000 bytes
  (`MAX_SCRIPT_TEMPLATE_SIZE`) and 50,000 non-push opcodes (`MAX_OPS_PER_SCRIPT_TEMPLATE`).
  PQ signatures (2–8 KB) are within these limits.
- **Script templates** let a new kind of locking rule be added as a new template, without
  touching existing address types.
- **A message to sign is available in script.** `OP_PUSH_TX_STATE` with `TX_IDEM` pushes the
  transaction's idem. *To confirm:* that idem commits to inputs and outputs but not to
  the unlocking (satisfier) scripts, so it can serve as the signed message.
- **Useful opcodes exist:** `OP_CHECKDATASIG` (signature over arbitrary data), `OP_MERKLEROOT`
  (for hash-tree public keys), `OP_EXEC` (subscripts), plus SHA-256 and `OP_CAT`/`OP_SPLIT`.
- **Unused opcode slots:** `OP_NOP4`–`OP_NOP10` (0xb3–0xb9) and values from `0xef` up.
  Redefining a NOP as a "verify" opcode is a **soft fork** (old nodes still accept the
  blocks). Using a currently-undefined opcode is a **hard fork** (everyone must upgrade).
- **Fork machinery exists:** `consensus.nextForkActivationTime` (`src/consensus/params.h`,
  set in `src/chainparams.cpp`) gates rule changes by time, as Nexa's own forks did.

## 5. Option A (research): hash-based one-time signatures in script only

**Idea.** Lock coins with a script template that checks a Winternitz (WOTS) or Lamport
one-time signature over the transaction's `TX_IDEM`, using only SHA-256 and existing opcodes.
Hash-based signatures are considered quantum-safe and need no new cryptographic library.

**Why it's attractive:**
- possibly **no fork at all**: only new wallet code;
- uses only SHA-256, the most conservative assumption there is.

**Limits and open questions:**
- **One-time:** each key may sign only once. Each address must be spent exactly once, with
  change going to a fresh PQ address. The wallet must enforce this strictly, because signing
  twice with the same key leaks it.
- **Size and cost:** a WOTS signature is about 2.1 KB (67 chains × 32 bytes at w = 16), and
  checking it takes on the order of 1,000 hash operations. That is within the opcode limit,
  but it must be measured against the per-input hashed-bytes limit (`MAX_HASHED_BYTES_BASE`
  = 8192 plus scriptSig and script sizes) and the visited-bytes limit. It may not fit;
  w = 4 or 256 changes the trade-off.
- Confirm that `TX_IDEM` excludes satisfier scripts and commits to everything an attacker
  could change (outputs, amounts, inputs).
- Fees: transactions become roughly 20–40× larger per input than Schnorr ones.

**Deliverable:** a regtest prototype (template + signer in a Python test) and measured costs.
If it doesn't fit, go to Option B.

## 6. Option B (main path): native PQ signature opcode via a scheduled fork

Add one opcode, e.g. `OP_CHECKPQSIG` / `OP_CHECKPQSIGVERIFY`. Its stack input is
(signature, public key, algorithm id), and it verifies against the transaction's signature
hash. Add a matching PQ address template in the wallet.

**Candidate schemes** (NIST standards, August 2024):

| Scheme | Standard | Public key | Signature | Notes |
|---|---|---|---|---|
| ML-DSA-44 (Dilithium) | FIPS 204 | 1,312 B | 2,420 B | Fast; lattice-based; the main NIST pick |
| SLH-DSA-SHA2-128s (SPHINCS+) | FIPS 205 | 32 B | 7,856 B | Hash-based (most conservative); slow to sign; large signatures |
| FN-DSA / Falcon-512 | standard in progress | 897 B | ~666 B | Smallest; floating-point signing is hard to implement safely |
| *Today: Schnorr secp256k1* | | *33 B* | *64 B* | |

**Suggestion:** support **ML-DSA-44** for everyday use. Consider **SLH-DSA** as a
conservative alternative for cold storage, using the algorithm-id byte.

**Hybrid option:** a template requiring **both** a Schnorr and a PQ signature. It stays
secure as long as either scheme holds, which protects against a flaw in the new PQ code.

**Work involved:**
1. Choose a vetted, constant-time implementation (e.g. PQClean or liboqs reference code),
   vendored like `secp256k1` and pinned to a reviewed version.
2. Opcode in the script interpreter, behind a new script flag that turns on at
   `nextForkActivationTime`.
3. Signature-operation cost accounting (verification is more expensive than Schnorr; count
   it in the sigop/visited-bytes budget so blocks can't be made slow to validate).
4. Wallet: key generation and storage (larger keys), new address type/prefix, signing,
   sweeping coins from old addresses into PQ addresses.
5. Tests: NIST known-answer test vectors, interpreter unit tests, functional tests on
   regtest, fork activation tests (before/after the activation time).
6. Explorer, pool payout code and docs: recognize the new address type.
7. Outside review of the new consensus code before activation on mainnet.

**Hard fork or soft fork:** using a free `OP_NOPx` as a verify-only opcode can be a soft fork.
A new template type or new opcode value is a hard fork. On a young chain where we ship
the only node software, a well-announced hard fork with a long lead time is simpler and
cleaner.

**Rough effort:** weeks to a few months, mostly testing and review rather than code.

## 7. Migration and emergency plan

- **Normal migration:** after activation, the wallet offers "Upgrade to quantum-safe
  address" (sweep all coins in one transaction). Pools and exchanges are asked to switch
  payout addresses.
- **If a real quantum threat appears suddenly:** a further fork could stop spends
  from exposed-public-key outputs unless a PQ proof is given. This is controversial
  (it can freeze lost or unmigrated coins) and would need broad community agreement.
  Mention as a contingency only.

## 8. Next steps (when we pick this up after launch)

1. [ ] Publish the "don't reuse addresses" guidance (docs/FAQ).
2. [ ] Add "quantum-resistant addresses" to the public roadmap (post-launch).
3. [ ] Confirm `TX_IDEM` semantics (what it commits to).
4. [ ] Option A prototype on regtest; measure size and script-limit fit.
5. [ ] Decide A vs B (or both: A as stop-gap, B as the long-term standard).
6. [ ] For B: choose library and scheme, implement behind a fork flag, test, get review, and
   set an activation date with several months' notice.
