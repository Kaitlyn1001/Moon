"""HTTPS for the iPad (2026-12-08). Safari only allows the microphone on https pages, so the game server also
listens on https (port 8443) when HOST=0.0.0.0.

Pure Python (no openssl, no extra package): RSA keys, X.509 certificates in DER, PKCS#1 v1.5 SHA-256 signatures.
  - a private certificate authority, made once: data/https/moon-ca.pem + moon-ca.key ("Who Stole the Moon local CA").
    The iPad installs and trusts it once (http://<PC>:8020/ipad shows how).
  - the server's certificate, signed by that CA, for this PC's current addresses; made again whenever an address
    changes (school Wi-Fi gives new ones) or it is near its end. The iPad keeps trusting it: same CA.
Nothing here leaves the PC; data/https/ is not in git (the CA's key must stay private).
"""
import datetime
import hashlib
import json
import os
import secrets
import socket
import ssl

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "data", "https")
CA_CERT, CA_KEY = os.path.join(DIR, "moon-ca.pem"), os.path.join(DIR, "moon-ca.key")
SRV_CERT, SRV_KEY, SRV_INFO = os.path.join(DIR, "server.pem"), os.path.join(DIR, "server.key"), os.path.join(DIR, "server.json")
CA_NAME = "Who Stole the Moon local CA"


# ------------------------------------------------------------------ RSA
_SMALL = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p ** 0.5) + 1, 2))]


def _is_prime(n, rounds=40):
    if n < 2:
        return False
    for p in _SMALL:
        if n % p == 0:
            return n == p
    d, r = n - 1, 0
    while d % 2 == 0:
        d //= 2
        r += 1
    for _ in range(rounds):
        a = secrets.randbelow(n - 3) + 2
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(bits, e):
    while True:
        c = secrets.randbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1   # top two bits: n has full size
        if (c - 1) % e and _is_prime(c):
            return c


def new_key(bits=2048, e=65537):
    while True:
        p, q = _prime(bits // 2, e), _prime(bits // 2, e)
        n = p * q
        if p != q and n.bit_length() == bits:
            break
    d = pow(e, -1, (p - 1) * (q - 1))
    return {"n": n, "e": e, "d": d, "p": p, "q": q}


# ------------------------------------------------------------------ DER
def _len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(tag, body):
    return bytes([tag]) + _len(len(body)) + body


def seq(*parts):
    return tlv(0x30, b"".join(parts))


def integer(v):
    b = v.to_bytes(max(1, (v.bit_length() + 7) // 8), "big")
    if b[0] & 0x80:
        b = b"\x00" + b
    return tlv(0x02, b)


def oid(dotted):
    a = [int(x) for x in dotted.split(".")]
    out = bytearray([40 * a[0] + a[1]])
    for v in a[2:]:
        chunk = [v & 0x7F]
        v >>= 7
        while v:
            chunk.append(0x80 | (v & 0x7F))
            v >>= 7
        out += bytes(reversed(chunk))
    return tlv(0x06, bytes(out))


NULL = b"\x05\x00"
TRUE = b"\x01\x01\xff"
SHA256_RSA = seq(oid("1.2.840.113549.1.1.11"), NULL)


def bitstring(b, unused=0):
    return tlv(0x03, bytes([unused]) + b)


def octets(b):
    return tlv(0x04, b)


def utf8(s):
    return tlv(0x0C, s.encode("utf-8"))


def name(cn):
    rdn = lambda o, v: tlv(0x31, seq(oid(o), utf8(v)))
    return seq(rdn("2.5.4.10", "Who Stole the Moon"), rdn("2.5.4.3", cn))


def _time(t):
    if t.year < 2050:
        return tlv(0x17, t.strftime("%y%m%d%H%M%SZ").encode())
    return tlv(0x18, t.strftime("%Y%m%d%H%M%SZ").encode())


def ext(o, value, critical=False):
    return seq(oid(o), *( [TRUE] if critical else [] ), octets(value))


def pub_der(k):
    return seq(integer(k["n"]), integer(k["e"]))           # RSAPublicKey


def spki(k):
    return seq(seq(oid("1.2.840.113549.1.1.1"), NULL), bitstring(pub_der(k)))


def key_id(k):
    return hashlib.sha1(pub_der(k)).digest()


def sign(k, data):
    digest_info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(data).digest()
    size = (k["n"].bit_length() + 7) // 8
    em = b"\x00\x01" + b"\xff" * (size - len(digest_info) - 3) + b"\x00" + digest_info
    return pow(int.from_bytes(em, "big"), k["d"], k["n"]).to_bytes(size, "big")


def certificate(subject_key, subject_cn, issuer_key, issuer_cn, days, extensions):
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    tbs = seq(
        tlv(0xA0, integer(2)),                                          # v3
        integer(secrets.randbits(63) | 1),
        SHA256_RSA,
        name(issuer_cn),
        seq(_time(now - datetime.timedelta(days=1)), _time(now + datetime.timedelta(days=days))),
        name(subject_cn),
        spki(subject_key),
        tlv(0xA3, seq(*extensions)),
    )
    return seq(tbs, SHA256_RSA, bitstring(sign(issuer_key, tbs)))


# ------------------------------------------------------------------ PEM files
def _pem(kind, der):
    import base64
    b = base64.b64encode(der).decode()
    return f"-----BEGIN {kind}-----\n" + "\n".join(b[i:i + 64] for i in range(0, len(b), 64)) + f"\n-----END {kind}-----\n"


def key_pem(k):
    p, q, d = k["p"], k["q"], k["d"]
    der = seq(integer(0), integer(k["n"]), integer(k["e"]), integer(d), integer(p), integer(q),
              integer(d % (p - 1)), integer(d % (q - 1)), integer(pow(q, -1, p)))
    return _pem("RSA PRIVATE KEY", der)


def _key_from_pem(path):
    """Reads back a key written by key_pem (only that layout)."""
    import base64
    der = base64.b64decode("".join(l for l in open(path, encoding="ascii") if not l.startswith("-----")))

    def items(buf):
        pos = 0
        while pos < len(buf):
            n = buf[pos + 1]; pos += 2
            if n & 0x80:
                k = n & 0x7F
                n = int.from_bytes(buf[pos:pos + k], "big"); pos += k
            yield buf[pos:pos + n]
            pos += n
    body = next(items(der))                                  # the outer SEQUENCE
    _, n, e, d, p, q = [int.from_bytes(b, "big") for b in list(items(body))[:6]]
    return {"n": n, "e": e, "d": d, "p": p, "q": q}


def _write(path, text):
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write(text)


# ------------------------------------------------------------------ this PC
def local_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))          # no packet is sent; picks the network interface used for the Wi-Fi
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    ips.discard("0.0.0.0")
    ips.add("127.0.0.1")
    return sorted(ips)


def main_ip():
    """The address an iPad on the same Wi-Fi uses."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))           # no packet is sent
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def ensure_ca():
    os.makedirs(DIR, exist_ok=True)
    if os.path.exists(CA_CERT) and os.path.exists(CA_KEY):
        return
    k = new_key()
    der = certificate(k, CA_NAME, k, CA_NAME, 3650, [
        ext("2.5.29.19", seq(TRUE), critical=True),                     # basicConstraints CA:TRUE
        ext("2.5.29.15", bitstring(b"\x86", 1), critical=True),         # keyUsage: digitalSignature, keyCertSign, cRLSign
        ext("2.5.29.14", octets(key_id(k))),                            # subjectKeyIdentifier
    ])
    _write(CA_KEY, key_pem(k))
    _write(CA_CERT, _pem("CERTIFICATE", der))
    try:
        os.chmod(CA_KEY, 0o600)
    except OSError:
        pass


def ca_der():
    import base64
    ensure_ca()
    return base64.b64decode("".join(l for l in open(CA_CERT, encoding="ascii") if not l.startswith("-----")))


def ensure_server_cert():
    """The server's certificate for this PC's addresses; returns (chain file, key file, addresses)."""
    ensure_ca()
    ips = local_ips()
    host = socket.gethostname()
    want = {"ips": ips, "host": host}
    try:
        info = json.load(open(SRV_INFO, encoding="utf-8"))
        fresh = (info.get("ips") == ips and info.get("host") == host and os.path.exists(SRV_CERT)
                 and os.path.exists(SRV_KEY)
                 and datetime.datetime.now().timestamp() < info.get("renew_after", 0))
    except (OSError, ValueError):
        fresh = False
    if not fresh:
        ca = _key_from_pem(CA_KEY)
        k = new_key()
        names = [tlv(0x82, n.encode()) for n in ("localhost", host, host + ".local") if n]
        names += [tlv(0x87, socket.inet_aton(ip)) for ip in ips]
        der = certificate(k, "Who Stole the Moon game", ca, CA_NAME, 397, [   # ≤ 398 days (Apple's limit)
            ext("2.5.29.19", seq(), critical=True),                          # not a CA
            ext("2.5.29.15", bitstring(b"\xa0", 5), critical=True),          # digitalSignature, keyEncipherment
            ext("2.5.29.37", seq(oid("1.3.6.1.5.5.7.3.1"))),                 # serverAuth (iOS requires it)
            ext("2.5.29.17", seq(*names)),                                   # the addresses the iPad uses
            ext("2.5.29.14", octets(key_id(k))),
            ext("2.5.29.35", seq(tlv(0x80, key_id(ca)))),                    # authorityKeyIdentifier
        ])
        _write(SRV_KEY, key_pem(k))
        _write(SRV_CERT, _pem("CERTIFICATE", der) + open(CA_CERT, encoding="ascii").read())   # chain: server + CA
        want["renew_after"] = (datetime.datetime.now() + datetime.timedelta(days=300)).timestamp()
        json.dump(want, open(SRV_INFO, "w", encoding="utf-8"))
    return SRV_CERT, SRV_KEY, ips


def server_context():
    chain, key, ips = ensure_server_cert()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(chain, key)
    return ctx, ips


if __name__ == "__main__":
    import time
    t = time.time()
    ctx, ips = server_context()
    print(f"ok in {time.time() - t:.1f}s; addresses: {', '.join(ips)}; files in {DIR}")
