"""Our OpenPGP writer, against RFC 8032's vectors and the real gpg and sqv."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import openpgp as o  # noqa: E402

USER = "spark-smi apt repository"
TEXT = "Origin: spark-smi  \n- dashed\nSHA256:\n abc 12 Packages\n"


def _raw(p):
    z = pow(p[2], o.P - 2, o.P)
    x, y = p[0] * z % o.P, p[1] * z % o.P
    return (y | (x & 1) << 255).to_bytes(32, "little")


def make_signer(seed):
    """(public key, signer) for a test seed. Only tests hold a private key."""
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little") & (2 ** 254 - 8) | 2 ** 254
    pub = _raw(o._mul(a, o.BASE))

    def sign(msg):
        r = int.from_bytes(hashlib.sha512(h[32:] + msg).digest(), "little") % o.L
        big = _raw(o._mul(r, o.BASE))
        k = int.from_bytes(hashlib.sha512(big + pub + msg).digest(), "little") % o.L
        return big + ((r + k * a) % o.L).to_bytes(32, "little")
    return pub, sign


class Ed25519(unittest.TestCase):
    def test_rfc8032_vector_2(self):
        pub, sign = make_signer(bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb"))
        self.assertEqual(pub.hex(), "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        sig = bytes.fromhex("92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
                            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00")
        self.assertEqual(sign(b"\x72"), sig)
        self.assertTrue(o.ed25519_ok(pub, b"\x72", sig))
        self.assertFalse(o.ed25519_ok(pub, b"\x73", sig))
        self.assertFalse(o.ed25519_ok(pub, b"\x72", sig[:-1] + b"\x01"))
        self.assertFalse(o.ed25519_ok(pub, b"\x72", b""))


class Files(unittest.TestCase):
    def setUp(self):
        self.pub, self.signer = make_signer(b"\x07" * 32)
        self.key = o.Key(self.pub, 1767000000)
        self.asc = self.key.public_file(USER, self.signer)

    def test_public_file_reads_back(self):
        k = o.Key.read(self.asc)
        self.assertEqual((k.public, k.created, k.fingerprint), (self.pub, 1767000000, self.key.fingerprint))
        for bad in ("", "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\nAAAA\n=x"):
            with self.assertRaises(o.PgpError):
                o.Key.read(bad)

    def test_another_key_is_refused(self):
        with self.assertRaises(o.PgpError):
            self.key.clearsign(TEXT, make_signer(b"\x08" * 32)[1])

    def check(self, tool, asc, signed):
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o700)
            key, msg = Path(d, "k.asc"), Path(d, "InRelease")
            key.write_text(asc)
            msg.write_text(signed)
            if tool == "sqv":
                return subprocess.run(["sqv", "--keyring", str(key), "--cleartext", "--output", d + "/out", str(msg)],
                                      capture_output=True, text=True)
            g = ["gpg", "--homedir", d, "--batch", "--no-autostart"]
            p = subprocess.run(g + ["--import", str(key)], capture_output=True, text=True)
            return p if p.returncode else subprocess.run(g + ["--verify", str(msg)], capture_output=True, text=True)

    def test_gpg_and_sqv_accept_many_signatures(self):
        """Many, because a number with leading zeros is written shorter."""
        tools = [t for t in ("gpg", "sqv") if shutil.which(t)]
        if not tools:
            self.skipTest("needs gpg or sqv")
        short = [n for n in range(1000) if self.short(n)][:2]
        self.assertTrue(short)
        for now in [None] + [1767000001 + n for n in short]:
            signed = self.key.clearsign(TEXT, self.signer, now)
            for tool in tools:
                with self.subTest(tool=tool, now=now):
                    p = self.check(tool, self.asc, signed)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertNotEqual(self.check(tool, self.asc, signed.replace("abc", "abd")).returncode, 0)

    def short(self, n):
        """True when that second's signature has a number under 31.x bytes."""
        lines = "\r\n".join(ln.rstrip() for ln in TEXT.rstrip("\n").split("\n")).encode()
        sig = self.signer(self.key._digest(o.TEXT, lines, 1767000001 + n, b"")[1])
        return sig[0] == 0


if __name__ == "__main__":
    unittest.main()
