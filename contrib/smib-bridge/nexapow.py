#!/usr/bin/env python3
"""
NexaPow proof-of-work check in pure Python (standard library only), for the SMIB pool.

    mining_hash = sha256d(commitment || varint(len(nonce)) || nonce)
    key         = mining_hash (as a secp256k1 secret key, big-endian)
    sig         = BCH-style Schnorr(key, sha256(mining_hash)), RFC6979 nonce with algo tag "Schnorr+SHA256  "
    pow         = sha256(sig), read as a little-endian 256-bit integer; valid if pow <= target

The commitment is in smibd's internal byte order (the reverse of the headerCommitment hex that
getminingcandidate prints). Verified against the Nexa spec test vector and real IniMiner shares.

Speed: both elliptic-curve multiplications are by the generator G, so we use a precomputed table
of 2^i * G and Jacobian coordinates (one modular inverse per multiplication). See self_test().
"""
import hashlib
import hmac

P = 2**256 - 2**32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8

DIFF1_TARGET = 0xFFFF * 2**208  # Bitcoin-style difficulty 1; same units as smibd's "difficulty"


def _sha(b):
    return hashlib.sha256(b).digest()


# ---------- secp256k1 in Jacobian coordinates ----------
def _jdouble(p):
    x, y, z = p
    if y == 0:
        return (0, 0, 0)
    ysq = y * y % P
    s = 4 * x * ysq % P
    m = 3 * x * x % P  # a = 0
    nx = (m * m - 2 * s) % P
    ny = (m * (s - nx) - 8 * ysq * ysq) % P
    nz = 2 * y * z % P
    return (nx, ny, nz)


def _jadd_affine(p, q):
    """Jacobian p + affine q."""
    x1, y1, z1 = p
    if z1 == 0:
        return (q[0], q[1], 1)
    x2, y2 = q
    z1z1 = z1 * z1 % P
    u2 = x2 * z1z1 % P
    s2 = y2 * z1 * z1z1 % P
    if u2 == x1:
        if s2 == y1:
            return _jdouble(p)
        return (0, 0, 0)
    h = (u2 - x1) % P
    hh = h * h % P
    hhh = h * hh % P
    r = (s2 - y1) % P
    v = x1 * hh % P
    nx = (r * r - hhh - 2 * v) % P
    ny = (r * (v - nx) - y1 * hhh) % P
    nz = z1 * h % P
    return (nx, ny, nz)


def _to_affine(p):
    x, y, z = p
    if z == 0:
        return None
    zi = pow(z, P - 2, P)
    zi2 = zi * zi % P
    return (x * zi2 % P, y * zi2 * zi % P)


def _build_table():
    tbl = []
    cur = (GX, GY, 1)
    for _ in range(256):
        tbl.append(_to_affine(cur))
        cur = _jdouble(cur)
    return tbl


_G_TABLE = _build_table()  # _G_TABLE[i] = 2^i * G (affine)


def g_mul(k):
    """k * G, affine (x, y)."""
    acc = (0, 0, 0)
    i = 0
    while k:
        if k & 1:
            acc = _jadd_affine(acc, _G_TABLE[i])
        k >>= 1
        i += 1
    return _to_affine(acc)


# ---------- BCH Schnorr signing as libsecp256k1 does it ----------
def _rfc6979(key32, msg32, algo16):
    seed = key32 + msg32 + algo16
    v, k = b"\x01" * 32, b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + seed, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + seed, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        t = int.from_bytes(v, "big")
        if 0 < t < N:
            return t
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def schnorr_sign(seckey32, msg32):
    x = int.from_bytes(seckey32, "big")
    if not (0 < x < N):
        return None
    k = _rfc6979(seckey32, msg32, b"Schnorr+SHA256  ")
    R = g_mul(k)
    if pow(R[1], (P - 1) // 2, P) != 1:  # R.y must be a quadratic residue
        k = N - k
    pub = g_mul(x)
    pub33 = bytes([2 + (pub[1] & 1)]) + pub[0].to_bytes(32, "big")
    e = int.from_bytes(_sha(R[0].to_bytes(32, "big") + pub33 + msg32), "big") % N
    s = (k + e * x) % N
    return R[0].to_bytes(32, "big") + s.to_bytes(32, "big")


# ---------- NexaPow ----------
def pow_value(commitment_internal: bytes, nonce: bytes):
    """The NexaPow value for this commitment (internal byte order) and nonce, or None if the
    mining hash is not a valid secret key (then no target is met)."""
    if len(nonce) >= 0xFD:
        return None  # nonces are short; keep the varint to one byte
    mh = _sha(_sha(commitment_internal + bytes([len(nonce)]) + nonce))
    sig = schnorr_sign(mh, _sha(mh))
    if sig is None:
        return None
    return int.from_bytes(_sha(sig), "little")


def pow_value_from_display(commitment_display_hex: str, nonce: bytes):
    """Same, with the commitment as smibd prints it (headerCommitment from getminingcandidate)."""
    return pow_value(bytes.fromhex(commitment_display_hex)[::-1], nonce)


def target_for_difficulty(diff: float) -> int:
    return int(DIFF1_TARGET / diff)


def bits_to_target(bits: int) -> int:
    size, mant = bits >> 24, bits & 0x7FFFFF
    return mant >> (8 * (3 - size)) if size <= 3 else mant << (8 * (size - 3))


def difficulty_of(pow_val: int) -> float:
    """The difficulty a pow value achieves (higher is better)."""
    return DIFF1_TARGET / pow_val if pow_val else float("inf")


def self_test(verbose=True):
    import time

    # Nexa spec test vector
    v = pow_value_from_display("0a4ac49b2d02e3c8d12c7093255ba7c49624f9c374d9f1c2f8e37c58705e74b0",
                               bytes.fromhex("10000000000000001182dc5800000000"))
    ok = f"{v:064x}" == "00000042cbc240375242e14641488a0e2dca7b54458a2cea23dc1d2c178bb188"
    t0 = time.time()
    n = 200
    for i in range(n):
        pow_value(bytes(32), i.to_bytes(8, "little"))
    dt = (time.time() - t0) / n
    if verbose:
        print("spec test vector:", "OK" if ok else "MISMATCH", f"{v:064x}")
        print(f"speed: {dt * 1000:.2f} ms per check ({1 / dt:.0f} checks/s on one core)")
    return ok


if __name__ == "__main__":
    import sys
    sys.exit(0 if self_test() else 1)
