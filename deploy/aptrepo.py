#!/usr/bin/env python3
"""The apt repository (#41): each GitHub release is one.

apt reads https://github.com/<repo>/releases/latest/download/ as a flat
repository, following GitHub's redirect to the newest release. That needs two
more files beside the .deb: `Packages` (what it is, with its SHA-256) and
`InRelease` (the SHA-256 of `Packages`, signed). No site, no second copy.

The private key never comes here. The release service signs: it listens on
the Unix socket named by $APT_SIGNER while the script runs. PUBLIC_KEY and
CREATED below are the public half, and every signature is checked against
them, so another key stops the release before anything is published. The
public key file users install, KEY_NAME, is made from the same two values,
the same bytes in every release. While PUBLIC_KEY is empty the repository is
off and releases go out without it.
"""
import base64
import email.utils
import hashlib
import os
import socket
from pathlib import Path

try:
    from . import debpkg, openpgp
except ImportError:
    import debpkg
    import openpgp

PUBLIC_KEY = ""                 # 32 bytes, base64. Changing it breaks every user's apt
CREATED = 1798588800            # 2026-12-30 00:00 UTC; part of the key's fingerprint
USER_ID = "spark-smi apt repository"
KEY_NAME = "spark-smi.asc"
SIGNER_ENV = "APT_SIGNER"
SIGNER_TIMEOUT = 60
ARCHITECTURES = "all amd64 arm64"


class AptError(Exception):
    pass


def enabled():
    return bool(PUBLIC_KEY)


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


def _ask(path, request):
    """One request to the signer; the bytes it answers with. The answer is
    one line: "OK <base64>" or "ERR <why>"."""
    try:
        with socket.socket(socket.AF_UNIX) as c:
            c.settimeout(SIGNER_TIMEOUT)
            c.connect(path)
            c.sendall(request)
            line = b""
            while not line.endswith(b"\n") and len(line) < 4096:
                more = c.recv(4096)
                if not more:
                    break
                line += more
    except OSError as e:
        raise AptError(f"cannot reach the signer: {e}")
    word, _, rest = line.decode("utf-8", "replace").strip().partition(" ")
    if word != "OK":
        raise AptError(f"the signer refused: {rest[:200] or 'no answer'}")
    try:
        return base64.b64decode(rest, validate=True)
    except ValueError:
        raise AptError("the signer's answer is not base64")


def signer():
    """A function that signs, for openpgp; an AptError when the repository is
    on and there is no signer, or it holds another key."""
    path = os.environ.get(SIGNER_ENV)
    if not path:
        raise AptError(f"{SIGNER_ENV} is not set, and releases are signed")
    if _ask(path, b"PUBLIC-KEY\n") != base64.b64decode(PUBLIC_KEY):
        raise AptError("the signer holds another key than PUBLIC_KEY")
    return lambda data: _ask(path, b"SIGN %d\n" % len(data) + data)


def build(deb, version, out_dir, sign):
    """Writes Packages, InRelease and the public key file into out_dir;
    returns their paths. `sign` is signer()'s result."""
    index = packages(deb)
    try:
        key = openpgp.Key(base64.b64decode(PUBLIC_KEY), CREATED)
        texts = {"Packages": index, "InRelease": key.clearsign(release_file(index, version), sign),
                 KEY_NAME: key.public_file(USER_ID, sign)}
    except (openpgp.PgpError, ValueError) as e:
        raise AptError(str(e))
    out = []
    for name, text in texts.items():
        out.append(Path(out_dir) / name)
        out[-1].write_bytes(text.encode("utf-8"))
    return out
