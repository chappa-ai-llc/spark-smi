"""Tests for deploy/aptrepo.py, with a throwaway key made for each run."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import aptrepo
import debpkg
from test_debpkg import LICENSE, nvml, wheel


def make_key(d, name):
    """(private file, public file) of a new Ed25519 signing key."""
    home = Path(d) / f"home-{name}"
    home.mkdir(mode=0o700)
    gpg = ["gpg", "--homedir", str(home), "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", ""]
    subprocess.run(gpg + ["--quick-generate-key", f"{name} (test)", "ed25519", "sign", "never"],
                   check=True, capture_output=True)
    out = []
    for flag, ext in (("--export-secret-keys", "key"), ("--export", "asc")):
        path = Path(d) / f"{name}.{ext}"
        path.write_bytes(subprocess.run(gpg + ["--armor", flag], check=True, capture_output=True).stdout)
        out.append(path)
    subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"], capture_output=True)
    return out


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

    def test_key_file_must_exist(self):
        for value in ("", "/nonexistent"):
            with mock.patch.dict(os.environ, {aptrepo.KEY_ENV: value}), self.assertRaises(aptrepo.AptError):
                aptrepo.key_file()

    @unittest.skipUnless(shutil.which("gpg"), "needs gpg")
    def test_signed_by_the_right_key_only(self):
        key, public = make_key(self.d, "good")
        _, other = make_key(self.d, "other")
        made = aptrepo.build(self.deb, "1.2.0", self.d, key, public)
        self.assertEqual([p.name for p in made], ["Packages", "InRelease"])
        self.assertTrue(made[1].read_text().startswith("-----BEGIN PGP SIGNED MESSAGE-----"))
        self.assertNotIn("PRIVATE", made[1].read_text())
        with self.assertRaisesRegex(aptrepo.AptError, "does not match"):
            aptrepo.build(self.deb, "1.2.0", self.d, key, other)


if __name__ == "__main__":
    unittest.main()
