"""The little of OpenPGP (RFC 4880 and 9580) an apt repository needs, with
the standard library: one Ed25519 key, its public key file, and clear-signed
text. The private key is never here: `signer` is a function that takes a
32-byte SHA-256 digest and returns the 64-byte Ed25519 signature of it.

Every signature is checked against the public key before it is returned."""
import base64
import hashlib
import re
import struct
import time

OID = bytes.fromhex("2b06010401da470f01")     # Ed25519, as version 4 keys name it
EDDSA, SHA256 = 22, 8
CERT, TEXT = 0x13, 0x01                        # self-signature, signed text


class PgpError(Exception):
    pass


# --- Ed25519 verification (RFC 8032, 5.1.7). Public data only, so it need
# not run in constant time.

P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
I = pow(2, (P - 1) // 4, P)


def _add(a, b):
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    e, f = (y1 - x1) * (y2 - x2) % P, (y1 + x1) * (y2 + x2) % P
    g, h = 2 * t1 * t2 * D % P, 2 * z1 * z2 % P
    e, f, g, h = f - e, h - g, h + g, f + e
    return e * f % P, g * h % P, f * g % P, e * h % P


def _mul(n, a):
    out = (0, 1, 1, 0)
    while n:
        if n & 1:
            out = _add(out, a)
        a, n = _add(a, a), n >> 1
    return out


def _point(raw):
    n = int.from_bytes(raw, "little")
    y, sign = n & (2 ** 255 - 1), n >> 255
    if y >= P:
        return None
    x2 = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P:
        x = x * I % P
    if (x * x - x2) % P or (not x and sign):
        return None
    if x & 1 != sign:
        x = P - x
    return x, y, 1, x * y % P


BASE = _point((4 * pow(5, P - 2, P) % P).to_bytes(32, "little"))


def ed25519_ok(public, message, sig):
    if len(public) != 32 or len(sig) != 64:
        return False
    a, r, s = _point(public), _point(sig[:32]), int.from_bytes(sig[32:], "little")
    if a is None or r is None or s >= L:
        return False
    k = int.from_bytes(hashlib.sha512(sig[:32] + public + message).digest(), "little") % L
    x1, y1, z1, _ = _mul(s, BASE)
    x2, y2, z2, _ = _add(r, _mul(k, a))
    return not (x1 * z2 - x2 * z1) % P and not (y1 * z2 - y2 * z1) % P


# --- packets

def _len(n):
    if n < 192:
        return bytes([n])
    if n < 8384:
        return bytes([((n - 192) >> 8) + 192, (n - 192) & 255])
    return b"\xff" + struct.pack(">I", n)


def _packet(tag, body):
    return bytes([0xC0 | tag]) + _len(len(body)) + body


def _mpi(raw):
    n = int.from_bytes(raw, "big")
    return struct.pack(">H", n.bit_length()) + n.to_bytes((n.bit_length() + 7) // 8, "big")


def _sub(kind, data):
    return _len(len(data) + 1) + bytes([kind]) + data


def _armor(what, data):
    crc = 0xB704CE
    for b in data:
        crc ^= b << 16
        for _ in range(8):
            crc = crc << 1 ^ (0x1864CFB if crc & 0x800000 else 0)
    text = base64.b64encode(data).decode()
    lines = [text[i:i + 64] for i in range(0, len(text), 64)]
    return "\n".join([f"-----BEGIN PGP {what}-----", "", *lines,
                      "=" + base64.b64encode((crc & 0xFFFFFF).to_bytes(3, "big")).decode(),
                      f"-----END PGP {what}-----", ""])


class Key:
    """The public key: 32 bytes and the creation time, which together make
    the fingerprint."""

    def __init__(self, public, created):
        if len(public) != 32 or _point(public) is None:
            raise PgpError("not an Ed25519 public key")
        self.public, self.created = public, created
        self.body = (struct.pack(">BIB", 4, created, EDDSA) + bytes([len(OID)]) + OID + _mpi(b"\x40" + public))
        self.hashed = b"\x99" + struct.pack(">H", len(self.body)) + self.body
        self.fingerprint = hashlib.sha1(self.hashed).digest()

    @classmethod
    def read(cls, text):
        """The key in a public key file that public_file() wrote."""
        m = re.search(r"-----BEGIN PGP PUBLIC KEY BLOCK-----\n(?:[^\n]+\n)*\n(.+?)\n=", text, re.S)
        try:
            raw = base64.b64decode(m.group(1))
            body = raw[2:2 + raw[1]]
            key = cls(body[-32:], struct.unpack(">I", body[1:5])[0])
        except (AttributeError, ValueError, IndexError, struct.error):
            raise PgpError("not a public key file of ours")
        if raw[0] != 0xC0 | 6 or key.body != body:
            raise PgpError("not a public key file of ours")
        return key

    def _digest(self, kind, data, when, extra):
        hashed = _sub(2, struct.pack(">I", when)) + _sub(33, b"\x04" + self.fingerprint) + extra
        head = bytes([4, kind, EDDSA, SHA256]) + struct.pack(">H", len(hashed)) + hashed
        return head, hashlib.sha256(data + head + b"\x04\xff" + struct.pack(">I", len(head))).digest()

    def _packet(self, signer, kind, data, when, extra=b""):
        head, digest = self._digest(kind, data, when, extra)
        sig = signer(digest)
        if not ed25519_ok(self.public, digest, sig):
            raise PgpError("the signing key is not the one in the public key file")
        issuer = _sub(16, self.fingerprint[-8:])
        return _packet(2, head + struct.pack(">H", len(issuer)) + issuer + digest[:2]
                       + _mpi(sig[:32]) + _mpi(sig[32:]))

    def _self(self, user):
        uid = user.encode()
        # may certify and sign; hashes SHA-512, SHA-256
        return (self.hashed + b"\xb4" + struct.pack(">I", len(uid)) + uid,
                self.created, _sub(27, b"\x03") + _sub(21, bytes([10, 8])))

    def self_digest(self, user):
        """What the signer must sign for public_file()."""
        data, when, extra = self._self(user)
        return self._digest(CERT, data, when, extra)[1]

    def public_file(self, user, signer):
        data, when, extra = self._self(user)
        return _armor("PUBLIC KEY BLOCK", _packet(6, self.body) + _packet(13, user.encode())
                      + self._packet(signer, CERT, data, when, extra))

    def clearsign(self, text, signer, now=None):
        lines = [ln.rstrip(" \t\r") for ln in text.rstrip("\n").split("\n")]
        sig = self._packet(signer, TEXT, "\r\n".join(lines).encode(), int(time.time() if now is None else now))
        body = "\n".join("- " + ln if ln.startswith("-") else ln for ln in lines)
        return f"-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n{body}\n" + _armor("SIGNATURE", sig)
