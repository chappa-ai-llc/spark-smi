"""--trust HOST (#32): keep an agent's own certificate, once the user has
agreed to its fingerprint, where --cluster looks for it.

For an agent whose certificate no CA here signed (self-signed, or from a CA
this viewer lacks). The certificates are in trusted.crt, beside the token,
each under a "# host:port" line; ca.crt stays --setup-agent --tls's own.
Nothing is trusted without the user's word: a "y" at a terminal, or the
fingerprint itself on the command line. Sends no token."""
import hashlib
import os
import re
import socket
import ssl
import sys
from types import SimpleNamespace

from . import agenttls, cluster

_ENTRY = re.compile(r"(?:^# (\S+)\n)?(-----BEGIN CERTIFICATE-----\n.+?\n-----END CERTIFICATE-----)\n?", re.S | re.M)


class TrustError(Exception):
    """A reason to stop, worded for the person running the command."""


def target(text):
    """(host, port) of a --cluster entry that is polled over the network."""
    entry = cluster._parse_entry(text or "")
    if entry["kind"] != "http" or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]*", entry["host"]) \
            or not 0 < entry["port"] < 65536:
        raise TrustError("give the node's name as you use it with --cluster, such as node-1")
    return entry["host"], entry["port"]


def label(host, port):
    """How the person would type it, for messages."""
    return host if port == cluster.DEFAULT_PORT else f"{host}:{port}"


def _handshake(ctx, address, port, name=None):
    """(certificate as DER, its facts; {} unless ctx verifies)."""
    with socket.create_connection((address, port), timeout=cluster.POLL_TIMEOUT) as s:
        with ctx.wrap_socket(s, server_hostname=name or address) as tls:
            return tls.getpeercert(True), tls.getpeercert()


def _viewer_error(address, port):
    """Why --cluster would refuse this agent's certificate now, as page 3
    words it, or None when it would not. An unusable CA file -> TLSError."""
    ctx = cluster.client_tls_context(default=cluster.default_ca_file(), trusted=cluster.default_trusted_file())
    try:
        _handshake(ctx, address, port)
    except (OSError, ValueError) as e:
        return cluster._short_error(e)
    return None


def _resolve(host):
    return cluster._resolve_host(SimpleNamespace(entry={"host": host}))


def fetch(address, port):
    """The certificate the agent shows, unverified, as DER."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return _handshake(ctx, address, port)[0]


def facts(address, port, der):
    """The certificate's names and dates, from a second handshake that
    trusts it alone: this also proves that keeping it will work."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.load_verify_locations(cadata=der)
    cluster.trust_leaf(ctx)
    try:
        again, info = _handshake(ctx, address, port)
    except (OSError, ValueError) as e:
        if cluster._short_error(e) == "tls expired":
            raise TrustError("its certificate has expired; renew it on that node first")
        raise TrustError(f"its certificate cannot be used: {getattr(e, 'verify_message', None) or e}")
    if again != der:
        raise TrustError("it showed two different certificates; try again")
    return info


def _plain(text):
    return "".join(c if c.isprintable() else "?" for c in str(text))


def names(info):
    return [_plain(v) for k, v in info.get("subjectAltName", ()) if k in ("DNS", "IP Address")]


def fingerprint(der):
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def _bare(fp):
    """A fingerprint as typed, with or without openssl's "...=" and colons."""
    return re.sub(r"[\s:]", "", fp.rsplit("=", 1)[-1]).upper()


def read_kept():
    """[(label or None, PEM)] of trusted.crt."""
    path = cluster.default_trusted_file()
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as e:
        raise TrustError(f"cannot read {path}: {getattr(e, 'strerror', None) or 'it is not text'}")
    found = [(m.group(1), m.group(2)) for m in _ENTRY.finditer(text)]
    if text.strip() and not found:
        raise TrustError(f"{path} holds no certificate; delete it, then run this again")
    return found


def keep(host, port, der):
    """Save the certificate in place of the one kept for this host:port."""
    mark = f"{host}:{port}"
    entries = [e for e in read_kept() if e[0] != mark]
    entries.append((mark, ssl.DER_cert_to_PEM_cert(der).strip()))
    text = "".join((f"# {m}\n" if m else "") + pem + "\n" for m, pem in entries)
    agenttls.write_private(cluster.default_trusted_file(), text.encode())


def needed(host):
    """True when host's agent speaks TLS and only its certificate stands in
    the way. Never raises: --setup-agent asks this after its own work."""
    try:
        name, port = target(host)
        return _viewer_error(_resolve(name), port) == "tls cert"
    except (TrustError, cluster.TLSError):
        return False


def trust(text, expect=None):
    host, port = target(text)
    shown = label(host, port)
    if expect is not None and not re.fullmatch(r"[0-9A-F]{64}", _bare(expect)):
        raise TrustError("--fingerprint: give the certificate's SHA-256 fingerprint, 64 hex digits")
    address = _resolve(host)
    try:
        der = fetch(address, port)
    except (OSError, ValueError) as e:
        err = cluster._short_error(e)
        if err in ("not tls", "closed"):
            raise TrustError(f"the agent on {shown} does not speak HTTPS, so there is nothing to trust")
        hint = cluster.fix_hint(err, {"kind": "http", "host": host, "port": port})
        raise TrustError(f"cannot reach the agent on {shown}: {hint or err}")
    fp = fingerprint(der)
    if expect is not None and _bare(expect) != _bare(fp):
        raise TrustError(f"{shown} shows another certificate, so nothing was saved. Its fingerprint is {fp}")
    before = _viewer_error(address, port)
    if before is None:
        print(f"--cluster already trusts {shown}. Nothing to do.")
        return 0
    info = facts(address, port, der)
    if before == "tls name":
        raise TrustError(f"its certificate does not name {address}. Use a name it holds: "
                         f"{', '.join(names(info)) or 'it holds none'}")
    old = [ssl.PEM_cert_to_DER_cert(pem) for m, pem in read_kept() if m == f"{host}:{port}"]
    print(f"The agent on {shown} shows this certificate:")
    print(f"  names:       {', '.join(names(info)) or 'none'}")
    print(f"  valid:       {_plain(info.get('notBefore'))} to {_plain(info.get('notAfter'))}")
    print(f"  fingerprint: {fp}  (SHA-256)")
    if any(o != der for o in old):
        print(f"It is NOT the one you trusted for {shown} before. Go on only if you know it was renewed.")
    if expect is None:
        print(f"To check it, run this on {host} itself and compare:")
        print(f"  openssl s_client -connect localhost:{port} </dev/null 2>/dev/null | "
              "openssl x509 -noout -fingerprint -sha256")
        if not sys.stdin.isatty():
            raise TrustError("there is no terminal to ask on; add --fingerprint with the value you checked")
        if input("Trust it? [y/N] ").strip().lower() not in ("y", "yes"):
            raise TrustError("nothing was saved")
    try:
        keep(host, port, der)
    except OSError as e:
        raise TrustError(f"cannot write {cluster.default_trusted_file()}: {e.strerror}")
    print(f"Saved in {cluster.default_trusted_file()}.")
    after = _viewer_error(address, port)
    if after:
        raise TrustError(f"it is saved, but --cluster still refuses {shown}: "
                         + ("the certificate does not name " + address + ". Use a name it holds: "
                            + (", ".join(names(info)) or "it holds none") if after == "tls name" else after))
    print(f"--cluster now trusts {shown}. Restart any open viewer.")
    return 0


def run(text, expect=None):
    """app.main()'s entry: the exit status, every refusal one plain line."""
    try:
        return trust(text, expect)
    except (TrustError, cluster.TLSError) as e:
        print(f"--trust: {e}.", file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        print("\nstopped.", file=sys.stderr)
    return 1
