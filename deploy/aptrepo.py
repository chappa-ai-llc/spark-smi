#!/usr/bin/env python3
"""The apt repository (#41): each GitHub release is one.

apt reads https://github.com/<repo>/releases/latest/download/ as a flat
repository, following GitHub's redirect to the newest release. That needs two
more files beside the .deb: `Packages` (what it is, with its SHA-256) and
`InRelease` (the SHA-256 of `Packages`, signed). No site, no second copy.

The private key comes from the file named by APT_SIGNING_KEY_FILE. Its public
half is PUBLIC_KEY in this repository, and every signature is checked against
that file, so a wrong key stops the release before anything is published.
While PUBLIC_KEY does not exist the repository is off and releases go out
without it. gpg does the signing, in a throwaway home folder.
"""
import email.utils
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

try:
    from . import debpkg
except ImportError:
    import debpkg

PUBLIC_KEY = Path(__file__).resolve().parent / "apt" / "spark-smi.asc"
KEY_ENV = "APT_SIGNING_KEY_FILE"
ARCHITECTURES = "all amd64 arm64"


class AptError(Exception):
    pass


def enabled(public_key=None):
    return (public_key or PUBLIC_KEY).is_file()


def packages(deb):
    """The `Packages` index: the .deb's own control fields plus where it is
    (beside this file) and its digest."""
    deb = Path(deb)
    data = deb.read_bytes()
    text = debpkg.read_deb(deb)["control"]
    fields = f"Filename: {deb.name}\nSize: {len(data)}\nSHA256: {hashlib.sha256(data).hexdigest()}\n"
    head, desc = text.rstrip("\n").split("\nDescription:", 1)
    return f"{head}\n{fields}Description:{desc}\n\n"


def release_file(index, version, now=None):
    data = index.encode("utf-8")
    return (f"Origin: spark-smi\nLabel: spark-smi\nSuite: stable\nVersion: {version}\n"
            f"Date: {email.utils.formatdate(now, usegmt=True).replace('GMT', 'UTC')}\n"
            f"Architectures: {ARCHITECTURES}\n"
            f"Description: spark-smi, the DGX Spark system monitor\n"
            f"SHA256:\n {hashlib.sha256(data).hexdigest()} {len(data)} Packages\n")


def _gpg(home, *args, data=None):
    try:
        res = subprocess.run(["gpg", "--homedir", str(home), "--batch", "--no-tty", "--quiet", *args],
                             input=data, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise AptError(f"gpg: {e}")
    if res.returncode:
        raise AptError("gpg: " + (res.stderr.decode("utf-8", "replace").strip()[-300:] or "failed"))
    return res.stdout


def sign(text, key_file, public_key=None):
    """`text` clear-signed, checked against the public key in the repository."""
    public_key = public_key or PUBLIC_KEY
    with tempfile.TemporaryDirectory(prefix="ssmi-gpg-") as tmp:
        signer, checker = Path(tmp) / "s", Path(tmp) / "c"
        for d in (signer, checker):
            d.mkdir(mode=0o700)
        try:
            _gpg(signer, "--import", str(key_file))
            signed = _gpg(signer, "--digest-algo", "SHA512", "--pinentry-mode", "loopback",
                          "--passphrase", "", "--clearsign", data=text.encode("utf-8"))
            _gpg(checker, "--import", str(public_key))
            try:
                back = _gpg(checker, "--decrypt", data=signed)
            except AptError as e:
                raise AptError(f"the signing key does not match {public_key.name}: {e}")
            if back.decode("utf-8").strip() != text.strip():
                raise AptError("the signed text is not what was signed")
        finally:
            if shutil.which("gpgconf"):
                for d in (signer, checker):
                    subprocess.run(["gpgconf", "--homedir", str(d), "--kill", "all"], capture_output=True)
    return signed


def build(deb, version, out_dir, key_file, public_key=None):
    """Writes Packages and InRelease into out_dir; returns their paths."""
    index = packages(deb)
    out = Path(out_dir)
    pkg, rel = out / "Packages", out / "InRelease"
    pkg.write_bytes(index.encode("utf-8"))
    rel.write_bytes(sign(release_file(index, version), key_file, public_key))
    return [pkg, rel]


def key_file():
    """The private key's path, or an AptError when the repository is on
    without one."""
    path = os.environ.get(KEY_ENV)
    if not path or not os.path.isfile(path) or not os.path.getsize(path):
        raise AptError(f"{KEY_ENV} names no key file, and {PUBLIC_KEY.name} says releases are signed")
    return path
