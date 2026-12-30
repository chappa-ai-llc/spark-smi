"""Tests for deploy/aptrepo.py, with a throwaway key made for each run."""
import base64
import hashlib
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import aptrepo
import debpkg
from test_debpkg import LICENSE, nvml, wheel
from test_openpgp import make_signer


class Signer:
    """The release service's signer, on a socket: one request a connection."""

    def __init__(self, d, seed=b"\x01" * 32, answer=None):
        self.public, self.sign = make_signer(seed)
        self.answer, self.path = answer, str(Path(d) / f"s{seed[0]}")
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(self.path)
        self.sock.listen(4)
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c, c.makefile("rwb") as f:
                word, _, n = f.readline().strip().partition(b" ")
                out = self.public if word == b"PUBLIC-KEY" else self.sign(f.read(int(n)))
                f.write(self.answer or b"OK " + base64.b64encode(out) + b"\n")


class Index(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.deb = debpkg.build_deb(wheel(self.d), nvml(self.d), "1.2.0", LICENSE, self.d, mtime=1700000000)

    def test_packages(self):
        text = aptrepo.packages(self.deb)
        fields = dict(re.findall(r"^([A-Za-z0-9-]+): (.*)$", text, re.M))
        data = self.deb.read_bytes()
        self.assertEqual(fields["Package"], "spark-smi")
        self.assertEqual(fields["Version"], "1.2.0")
        self.assertEqual(fields["Filename"], "spark-smi_1.2.0_all.deb")
        self.assertEqual(fields["Size"], str(len(data)))
        self.assertEqual(fields["SHA256"], hashlib.sha256(data).hexdigest())
        self.assertTrue(text.endswith("\n\n"))
        self.assertNotIn("\n\n", text[:-2])     # one stanza

    def test_release_names_the_index(self):
        index = aptrepo.packages(self.deb)
        text = aptrepo.release_file(index, "1.2.0", now=0)
        self.assertIn("Date: Thu, 01 Jan 1970 00:00:00 UTC\n", text)
        want = f" {hashlib.sha256(index.encode()).hexdigest()} {len(index.encode())} Packages\n"
        self.assertTrue(text.endswith(want))

    def signer(self, **kw):
        s = Signer(self.d, **kw)
        self.addCleanup(s.sock.close)
        for p in (mock.patch.dict(os.environ, {aptrepo.SIGNER_ENV: s.path}),
                  mock.patch.object(aptrepo, "PUBLIC_KEY", base64.b64encode(make_signer(b"\x01" * 32)[0]).decode())):
            p.start()
            self.addCleanup(p.stop)
        return s

    def test_three_files_signed_through_the_socket(self):
        self.signer()
        made = aptrepo.build(self.deb, "1.2.0", self.d, aptrepo.signer())
        self.assertEqual([p.name for p in made], ["Packages", "InRelease", "spark-smi.asc"])
        self.assertTrue(made[1].read_text().startswith("-----BEGIN PGP SIGNED MESSAGE-----"))
        if shutil.which("sqv"):
            subprocess.run(["sqv", "--keyring", str(made[2]), "--cleartext", "--output", self.d + "/o", str(made[1])],
                           check=True, capture_output=True)

    def test_another_key_no_signer_and_errors_stop(self):
        self.signer(seed=b"\x02" * 32)
        with self.assertRaisesRegex(aptrepo.AptError, "another key"):
            aptrepo.signer()
        for answer, why in ((b"ERR no key here\n", "refused: no key here"), (b"OK ?\n", "base64"), (b"\n", "no answer")):
            self.signer(seed=bytes([len(answer)]) * 32, answer=answer)
            with self.subTest(answer), self.assertRaisesRegex(aptrepo.AptError, why):
                aptrepo.signer()
        for value, why in (("", "not set"), ("/nonexistent", "cannot reach")):
            with mock.patch.dict(os.environ, {aptrepo.SIGNER_ENV: value}), self.assertRaisesRegex(aptrepo.AptError, why):
                aptrepo.signer()


if __name__ == "__main__":
    unittest.main()
