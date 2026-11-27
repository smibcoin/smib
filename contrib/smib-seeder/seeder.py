#!/usr/bin/env python3
"""SMIB DNS seeder: answers DNS queries for the seed name with IPs of working SMIB nodes.

    python3 contrib/smib-seeder/seeder.py --zone seed.smibcoin.com --ns seed-ns.smibcoin.com \
        --mbox hostmaster.smibcoin.com --static <this server's public IP> --port 5353

New SMIB nodes look up the seed name (chainparams vSeeds) and connect to the returned addresses on
the default port. Python 3 standard library only.

Where the addresses come from: the SMIB node running next to the seeder (RPC, cookie auth). Only
peers that node made an OUTBOUND connection to on the network's default P2P port are served
(an outbound connection proves the peer accepts connections), plus any --static addresses (e.g.
the seed server's own node). Private/local/reserved addresses are skipped unless --allow-private.
Addresses stay in the list for --keep seconds after they were last seen connected.

DNS: answers A and AAAA (a random subset, at most --max-answers, so replies fit in 512 bytes),
NS and SOA for the zone, and the same A/AAAA for "x<hex>.<zone>" names (service-bit filtering
style queries). Other names in the zone: NXDOMAIN. Names outside the zone: REFUSED. Malformed
packets are dropped. Port 53 needs privileges: run on a high port and redirect 53 to it (see README).
"""
import argparse
import base64
import ipaddress
import json
import logging
import os
import random
import socket
import struct
import threading
import time
import urllib.error
import urllib.request

NETWORKS = {"mainnet": (7327, 7328, "~/.smib"), "testnet": (7329, 7330, "~/.smib/testnet"),
            "regtest": (18532, 18544, "~/.smib/regtest")}
T_A, T_NS, T_SOA, T_AAAA, T_ANY = 1, 2, 6, 28, 255
RC_OK, RC_FORMERR, RC_NXDOMAIN, RC_NOTIMP, RC_REFUSED = 0, 1, 3, 4, 5
log = logging.getLogger("seeder")


# ------------------------------------------------------------------------------------------ node
class Node:
    def __init__(self, url, cookie_file=None, user=None, password=None):
        self.url, self.cookie_file, self.user, self.password = url, cookie_file, user, password

    def call(self, method, *params):
        if self.user is not None:
            cred = f"{self.user}:{self.password}"
        else:
            with open(self.cookie_file) as f:
                cred = f.read().strip()
        req = urllib.request.Request(self.url, data=json.dumps(
            {"jsonrpc": "1.0", "id": 1, "method": method, "params": list(params)}).encode(), headers={
            "Content-Type": "application/json", "Authorization": "Basic " + base64.b64encode(cred.encode()).decode()})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                resp = json.loads(r.read())
        except urllib.error.HTTPError as e:
            resp = json.loads(e.read())
        if resp.get("error"):
            raise RuntimeError(f"{method}: {resp['error']}")
        return resp["result"]


def split_host_port(addr):
    """'1.2.3.4:7328' or '[2001:db8::1]:7328' -> (ip_address, port) or None."""
    try:
        if addr.startswith("["):
            host, _, port = addr[1:].partition("]:")
        else:
            host, _, port = addr.rpartition(":")
        return ipaddress.ip_address(host), int(port)
    except ValueError:
        return None


def usable(ip, allow_private):
    if allow_private:
        return not ip.is_unspecified and not ip.is_multicast
    return ip.is_global


MIN_PROTOCOL = 80000  # peers must have completed the version handshake with at least this protocol version
NODE_NETWORK = 1      # service bit: serves the full chain
PER_GROUP = 2         # at most this many served addresses per /16 (IPv4) or /32 (IPv6), so one operator can't
                      # fill the answers with many addresses from one range


def addr_group(ip):
    return ip.packed[:2] if ip.version == 4 else ip.packed[:4]


class Peers:
    """Thread-safe set of good node addresses with last-seen times."""

    def __init__(self, keep, static=(), min_conn_age=300, max_behind=10):
        self.keep = keep
        self.static = [ipaddress.ip_address(s) for s in static]
        self.min_conn_age, self.max_behind = min_conn_age, max_behind
        self.seen = {}
        self.lock = threading.Lock()

    def good(self, p, tip, now):
        """A peer is served only if it is a real, working SMIB node: handshake done (protocol version), full
        node (NODE_NETWORK), connected for a while (not a short feeler/probe), and nearly in sync."""
        try:
            if int(p.get("version", 0)) < MIN_PROTOCOL:
                return False
            if not int(str(p.get("services", "0")), 16) & NODE_NETWORK:
                return False
            if now - int(p.get("conntime", now)) < self.min_conn_age:
                return False
            synced = int(p.get("synced_blocks", -1))
            return synced >= tip - self.max_behind
        except (TypeError, ValueError):
            return False

    def update_from_node(self, node, p2p_port, allow_private):
        now = time.time()
        tip = int(node.call("getblockcount"))
        added = 0
        for p in node.call("getpeerinfo"):
            if p.get("inbound", True):
                continue  # only peers we connected to (they proved they accept connections)
            hp = split_host_port(p.get("addr", ""))
            if not hp or hp[1] != p2p_port or not usable(hp[0], allow_private) or not self.good(p, tip, now):
                continue
            with self.lock:
                added += hp[0] not in self.seen
                self.seen[hp[0]] = now
        return added

    def expire(self):
        cutoff = time.time() - self.keep
        with self.lock:
            for ip in [ip for ip, t in self.seen.items() if t < cutoff]:
                del self.seen[ip]

    def pick(self, version, n):
        self.expire()  # here too, so a node outage can't keep stale addresses served forever
        with self.lock:
            pool = [ip for ip in set(self.static) | set(self.seen) if ip.version == version]
        random.shuffle(pool)
        out, per = [], {}
        for ip in pool:
            g = addr_group(ip)
            if per.get(g, 0) >= PER_GROUP and ip not in self.static:
                continue
            per[g] = per.get(g, 0) + 1
            out.append(ip)
            if len(out) >= n:
                break
        return out

    def count(self):
        with self.lock:
            return len(set(self.static) | set(self.seen))


# ------------------------------------------------------------------------------------------ dns
def parse_name(msg, off, allow_pointers=True):
    """(lower-case dotted name, offset after it). Questions are parsed with allow_pointers=False: real
    resolvers never compress the question, and echoing a compressed question would make a broken reply."""
    labels, jumps = [], 0
    end = None
    length = 0
    while True:
        if off >= len(msg):
            raise ValueError("name past end")
        n = msg[off]
        if n == 0:
            off += 1
            break
        if n & 0xC0 == 0xC0:  # compression pointer
            if not allow_pointers:
                raise ValueError("compressed name in question")
            if off + 1 >= len(msg) or jumps > 10:
                raise ValueError("bad pointer")
            if end is None:
                end = off + 2
            off = ((n & 0x3F) << 8) | msg[off + 1]
            jumps += 1
            continue
        if n > 63 or off + 1 + n > len(msg):
            raise ValueError("bad label")
        label = msg[off + 1:off + 1 + n]
        if b"." in label:  # a literal dot inside one label must not be mistaken for a label boundary
            raise ValueError("dot inside a label")
        length += n + 1
        if length > 255:
            raise ValueError("name too long")
        labels.append(label.decode("ascii", "replace").lower())
        off += 1 + n
    return ".".join(labels), (end if end is not None else off)


def encode_name(name):
    out = b""
    for label in name.strip(".").split("."):
        b = label.encode("ascii")
        out += bytes([len(b)]) + b
    return out + b"\x00"


def rr(name_ptr, rtype, ttl, rdata):
    return name_ptr + struct.pack(">HHIH", rtype, 1, ttl, len(rdata)) + rdata


class RateLimit:
    """Per-source token bucket (by /24 for IPv4, /56 for IPv6): answers to one source are limited, so the
    seeder is useless as a reflector for spoofed queries. Over-limit queries are dropped silently."""

    def __init__(self, rate=10.0, burst=20, max_sources=100000):
        self.rate, self.burst, self.max_sources = rate, burst, max_sources
        self.buckets = {}

    def allow(self, ip_text):
        try:
            ip = ipaddress.ip_address(ip_text.split("%")[0])
        except ValueError:
            return False
        key = ip.packed[:3] if ip.version == 4 else ip.packed[:7]
        now = time.monotonic()
        if len(self.buckets) > self.max_sources:  # forget everything rather than grow without bound
            self.buckets.clear()
        tokens, last = self.buckets.get(key, (float(self.burst), now))
        tokens = min(float(self.burst), tokens + (now - last) * self.rate)
        if tokens < 1:
            self.buckets[key] = (tokens, now)
            return False
        self.buckets[key] = (tokens - 1, now)
        return True


class Responder:
    def __init__(self, zone, ns, mbox, peers, max_answers=8, ttl=60):
        self.zone, self.ns, self.mbox = zone.lower().strip("."), ns.lower().strip("."), mbox.lower().strip(".")
        self.peers, self.max_answers, self.ttl = peers, max_answers, ttl
        self.serial = int(time.time())

    def soa_rdata(self):
        return encode_name(self.ns) + encode_name(self.mbox) + struct.pack(">IIIII", self.serial, 3600, 600, 86400, self.ttl)

    def answer(self, msg):
        """Build the reply for one query packet. Returns bytes, or None to drop the packet."""
        if len(msg) < 12:
            return None
        qid, flags, qd, an, ns, ar = struct.unpack(">HHHHHH", msg[:12])
        if flags & 0x8000:
            return None  # a response, not a query
        rd = flags & 0x0100
        opcode = (flags >> 11) & 0xF
        base_flags = 0x8000 | 0x0400 | rd  # QR, AA, copy RD
        if opcode != 0 or qd != 1:
            return struct.pack(">HHHHHH", qid, base_flags | (RC_NOTIMP if opcode else RC_FORMERR), 0, 0, 0, 0)
        try:
            qname, off = parse_name(msg, 12, allow_pointers=False)
            qtype, qclass = struct.unpack(">HH", msg[off:off + 4])
        except (ValueError, struct.error):
            return struct.pack(">HHHHHH", qid, base_flags | RC_FORMERR, 0, 0, 0, 0)
        question = msg[12:off + 4]  # echo the question exactly as asked
        ptr = b"\xc0\x0c"  # the question's name
        reply = lambda rcode, ans=(), auth=(): (
            struct.pack(">HHHHHH", qid, base_flags | rcode, 1, len(ans), len(auth), 0) + question + b"".join(ans) + b"".join(auth))
        in_zone = qname == self.zone or qname.endswith("." + self.zone)
        if not in_zone or qclass not in (1, 255):
            return struct.pack(">HHHHHH", qid, (base_flags & ~0x0400) | RC_REFUSED, 1, 0, 0, 0) + question
        sub = qname[:-len(self.zone)].rstrip(".")
        if sub and not (sub.startswith("x") and all(c in "0123456789abcdef" for c in sub[1:]) and len(sub) > 1):
            return reply(RC_NXDOMAIN, auth=[rr(encode_name(self.zone), T_SOA, self.ttl, self.soa_rdata())])
        ans = []
        if qtype == T_ANY:  # RFC 8482: a minimal answer to ANY (one record), so ANY can't be used to amplify
            one = self.peers.pick(4, 1)
            ans = [rr(ptr, T_A, self.ttl, one[0].packed)] if one else []
            if not ans and not sub:
                ans.append(rr(ptr, T_SOA, 3600, self.soa_rdata()))
        if qtype == T_A:
            ans += [rr(ptr, T_A, self.ttl, ip.packed) for ip in self.peers.pick(4, self.max_answers)]
        if qtype == T_AAAA:
            ans += [rr(ptr, T_AAAA, self.ttl, ip.packed) for ip in self.peers.pick(6, max(1, self.max_answers // 2))]
        if not sub and qtype == T_NS:
            ans.append(rr(ptr, T_NS, 3600, encode_name(self.ns)))
        if not sub and qtype == T_SOA:
            ans.append(rr(ptr, T_SOA, 3600, self.soa_rdata()))
        if not ans:  # name exists, no records of this type
            return reply(RC_OK, auth=[rr(encode_name(self.zone), T_SOA, self.ttl, self.soa_rdata())])
        out = reply(RC_OK, ans)
        while len(out) > 512 and len(ans) > 1:  # keep under the classic UDP limit
            ans.pop()
            out = reply(RC_OK, ans)
        return out


def serve(sock, responder, limiter=None):
    while True:
        try:
            msg, addr = sock.recvfrom(1500)
        except OSError as e:  # e.g. an ICMP error for an earlier reply: keep serving
            log.debug("recvfrom: %s", e)
            time.sleep(0.01)
            continue
        if limiter is not None and not limiter.allow(addr[0]):
            continue
        try:
            out = responder.answer(msg)
        except Exception:
            log.exception("error answering %s", addr)
            continue
        if out:
            try:
                sock.sendto(out, addr)
            except OSError:
                pass


def crawl_forever(peers, node, p2p_port, allow_private, interval):
    while True:
        try:
            n = peers.update_from_node(node, p2p_port, allow_private)
            log.info("node peers checked: %d new, %d addresses served", n, peers.count())
        except Exception as e:
            log.warning("could not read peers from the node: %s", e)
        time.sleep(interval)


def main():
    p = argparse.ArgumentParser(description="SMIB DNS seeder")
    p.add_argument("--zone", required=True, help="seed name, e.g. seed.smibcoin.com")
    p.add_argument("--ns", required=True, help="this server's DNS name (the zone's NS record), e.g. seed-ns.smibcoin.com")
    p.add_argument("--mbox", default=None, help="SOA contact, e.g. hostmaster.smibcoin.com")
    p.add_argument("--network", choices=NETWORKS, default="mainnet")
    p.add_argument("--rpc-url")
    p.add_argument("--datadir", help="node data dir holding .cookie (default: the network's)")
    p.add_argument("--rpc-user")
    p.add_argument("--rpc-password")
    p.add_argument("--static", action="append", default=[], help="always serve this IP (repeatable)")
    p.add_argument("--listen", default="0.0.0.0")
    p.add_argument("--port", type=int, default=5353, help="UDP port (53 needs privileges; see README)")
    p.add_argument("--max-answers", type=int, default=8)
    p.add_argument("--min-conn-age", type=int, default=300,
                   help="serve a peer only after the node has been connected to it this many seconds")
    p.add_argument("--rate", type=float, default=10, help="answers per second per source network (/24, /56)")
    p.add_argument("--burst", type=int, default=20, help="burst of answers per source network")
    p.add_argument("--ttl", type=int, default=60)
    p.add_argument("--keep", type=int, default=6 * 3600, help="serve an address this long after it was last connected")
    p.add_argument("--interval", type=int, default=60, help="seconds between reads of the node's peers")
    p.add_argument("--allow-private", action="store_true", help="also serve private/local addresses (testing)")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    rpc_port, p2p_port, datadir = NETWORKS[a.network]
    datadir = os.path.expanduser(a.datadir or datadir)
    node = Node(a.rpc_url or f"http://127.0.0.1:{rpc_port}", os.path.join(datadir, ".cookie"), a.rpc_user, a.rpc_password)
    peers = Peers(a.keep, a.static, min_conn_age=a.min_conn_age)
    responder = Responder(a.zone, a.ns, a.mbox or f"hostmaster.{a.zone}", peers, a.max_answers, a.ttl)
    threading.Thread(target=crawl_forever, args=(peers, node, p2p_port, a.allow_private, a.interval), daemon=True).start()
    sock = socket.socket(socket.AF_INET6 if ":" in a.listen else socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((a.listen, a.port))
    log.info("SMIB seeder for %s on udp %s:%d (%s, p2p port %d)", a.zone, a.listen, a.port, a.network, p2p_port)
    serve(sock, responder, RateLimit(a.rate, a.burst))


if __name__ == "__main__":
    main()
