"""Certificates for --setup-agent --tls (#31): a small private CA in the
user's ~/.config/spark-smi, and one certificate per agent.

The node that holds ca.key signs. Every other node makes its own key and
sends only a certificate request there, over the user's ssh; the answer is
the token, the CA certificate and the signed certificate. An agent's private
key never leaves its node and touches no disk before root writes it.

The work is done by the openssl command, with its own settings file, so the
system's openssl.cnf cannot add to a certificate."""
import os
import re
import shlex
import shutil
import socket
import subprocess

import psutil

from . import cluster, node

CA_DAYS = 3650
CERT_DAYS = 825

CA_CONF = """[req]
prompt = no
distinguished_name = dn
x509_extensions = ext
[dn]
CN = spark-smi agents CA
[ext]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
"""
REQ_CONF = """[req]
prompt = no
distinguished_name = dn
[dn]
CN = spark-smi agent
"""
CERT_EXT = """basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
subjectAltName = """

# Run in the folder that holds the CA, here or over ssh. Standard input: the
# certificate's extensions, then the request. Output: the token (if any), the
# CA certificate, the new certificate. Exit 3: no CA here. Fixed text.
SIGN = ('set -e; umask 077; if [ ! -s ca.key ] || [ ! -s ca.crt ]; then exit 3; fi; '
        't=$(mktemp -d); trap "rm -rf $t" EXIT; cat > "$t/in"; '
        'sed "/^-----BEGIN/,\\$d" "$t/in" > "$t/ext"; '
        'openssl x509 -req -in "$t/in" -CA ca.crt -CAkey ca.key '
        '-set_serial "0x$(openssl rand -hex 16)" '
        f'-days {CERT_DAYS} -sha256 -extfile "$t/ext" -out "$t/crt" 2> "$t/err" '
        '|| { cat "$t/err" >&2; exit 4; }; '
        'if [ -s token ]; then cat token; fi; echo; cat ca.crt "$t/crt"')
REMOTE_SIGN = "sh -c " + shlex.quote("cd .config/spark-smi 2>/dev/null || exit 3; " + SIGN)

_PEM = re.compile(r"-----BEGIN CERTIFICATE-----\n.+?\n-----END CERTIFICATE-----\n", re.S)


class CertError(Exception):
    """A reason to stop, worded for the person running the command."""


def folder():
    return os.path.dirname(cluster.default_ca_file())


def _openssl(args, fds=()):
    try:
        p = subprocess.run(["openssl"] + args, stdin=subprocess.DEVNULL, pass_fds=fds, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE)
    except OSError as e:
        raise CertError(f"cannot run openssl: {e.strerror}")
    if p.returncode:
        why = p.stderr.decode("utf-8", "replace").strip().splitlines()
        raise CertError(f"openssl {args[0]} failed: {why[-1] if why else 'no reason given'}")
    return p.stdout


def _need_memfd():
    if not hasattr(os, "memfd_create"):    # a Python built for an old glibc
        raise CertError("this Python cannot keep a key in memory (os.memfd_create); "
                        "use a spark-smi installed with /usr/bin/python3, or the Debian package")


def _new_key():
    return _openssl(["genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"])


def _with_conf(conf, args, key):
    """openssl req with `conf` as its settings file. Both reach it as files in
    memory: the key is never on a disk, and openssl can seek in it."""
    fds = [os.memfd_create(n) for n in ("conf", "key")]
    try:
        for fd, data in zip(fds, (conf.encode(), key)):
            os.write(fd, data)
            os.lseek(fd, 0, os.SEEK_SET)
        return _openssl(["req", "-new", "-config", f"/dev/fd/{fds[0]}", "-key", f"/dev/fd/{fds[1]}"] + args, fds)
    finally:
        for fd in fds:
            os.close(fd)


def write_private(path, data):
    """Write a file only the user can read, whole or not at all."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".new"
    if os.path.lexists(tmp):
        os.unlink(tmp)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def has_ca():
    return all(os.path.exists(os.path.join(folder(), n)) for n in ("ca.key", "ca.crt"))


def _own_names(pem):
    """The names in a self-signed certificate that names machines: an agent's
    own, not a CA. [] for anything else."""
    try:
        p = subprocess.run(["openssl", "x509", "-noout", "-subject", "-issuer", "-ext", "subjectAltName"],
                           input=pem.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return []
    text = p.stdout.decode("utf-8", "replace")
    who = dict(re.findall(r"^(subject|issuer)=(.*)$", text, re.M))
    if p.returncode or not who.get("subject", "").strip() or who["subject"] != who.get("issuer"):
        return []
    return re.findall(r"(?:DNS|IP Address):([A-Za-z0-9_.:-]+)", text)


def node_certs():
    """[(name, PEM)] when ca.crt, with no ca.key beside it, holds only
    agents' own certificates: before --trust, that file was where a viewer
    kept them (#45). [] when it is a CA, or there is none."""
    crt = cluster.default_ca_file()
    if os.path.lexists(os.path.join(folder(), "ca.key")):
        return []
    try:
        with open(crt, encoding="utf-8") as f:
            pems = _PEM.findall(f.read().replace("\r\n", "\n"))
    except (OSError, UnicodeDecodeError):
        return []
    named = [(_own_names(pem), pem) for pem in pems]
    return [(n, pem) for names_, pem in named for n in names_] if all(ns for ns, _ in named) else []


def move_node_certs():
    """Keep node_certs() where --trust does, each for its own names only, so
    ca.crt is free for a CA. Returns a line to print, or None."""
    found = node_certs()
    if not found:
        return None
    try:
        entries = cluster.read_trusted()
    except cluster.TLSError as e:
        raise CertError(str(e))
    have = {m for m, _ in entries}
    for name, pem in found:
        mark = cluster.trust_mark(name, cluster.DEFAULT_PORT)
        if mark not in have:
            have.add(mark)
            entries.append((mark, pem.strip()))
    text = "".join((f"# {m}\n" if m else "") + pem + "\n" for m, pem in entries)
    write_private(cluster.default_trusted_file(), text.encode())
    crt = cluster.default_ca_file()
    os.replace(crt, crt + ".old")
    return (f"{crt} held the certificate of {found[0][0]}, not a CA. --cluster still trusts that node on port "
            f"{cluster.DEFAULT_PORT}: it is now in {cluster.default_trusted_file()}. The old file is kept as .old.")


def ensure_ca():
    """Make the CA unless one is here. True when it was made now. A lone
    ca.crt means the key is on another node: making a second CA would leave
    the nodes not trusting each other."""
    if has_ca():
        return False
    crt, key = os.path.join(folder(), "ca.crt"), os.path.join(folder(), "ca.key")
    for path, other in ((crt, "ca.key"), (key, "ca.crt")):
        # an empty ca.crt (a copy that failed) is nobody's CA
        if os.path.lexists(path) and not (path == crt and os.path.isfile(path) and not os.path.getsize(path)):
            raise CertError(f"{path} is here without its {other}. If --setup-agent --tls made it on another "
                            "node, add --token-from with that node's name. If you made it by hand, move it away "
                            "first")
    _need_memfd()
    new = _new_key()
    cert = _with_conf(CA_CONF, ["-x509", "-sha256", "-days", str(CA_DAYS)], new)
    write_private(key, new)
    write_private(crt, cert)
    return True


def names():
    """What a viewer may call this node, as subjectAltName entries: its short
    name, that name under each local domain and .local, and its addresses."""
    host = node.hostname()
    dns = [host] + [f"{host}.{d.strip('.')}" for d in cluster._local_domains() + ["local"]]
    out = [f"DNS:{n}" for n in dns if re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*", n)]
    for iface, addrs in sorted(psutil.net_if_addrs().items()):
        if iface == "lo" or iface.startswith(("docker", "br-", "veth", "virbr")):
            continue
        out += [f"IP:{a.address}" for a in addrs if a.family == socket.AF_INET]
    return list(dict.fromkeys(out))


def _signed(out, key, where):
    """(token text, CA certificate, key + certificate) from SIGN's output."""
    text = out.decode("utf-8", "replace")
    certs = _PEM.findall(text)
    if len(certs) < 2:
        raise CertError(f"{where} did not send a certificate")
    return text.split("-----BEGIN", 1)[0].strip(), certs[0], key + certs[-1].encode()


def request(remote=None):
    """A new key and certificate for this node, signed by this node's CA or,
    over ssh, by `remote`'s (a host name the caller has checked)."""
    if not shutil.which("openssl"):
        raise CertError("--tls needs the openssl command; install the openssl package")
    _need_memfd()
    key = _new_key()
    data = (CERT_EXT + ",".join(names()) + "\n").encode() + _with_conf(REQ_CONF, [], key)
    where = remote or "this node's CA"
    if remote:
        cmd, cwd = ["ssh", "-o", "ConnectTimeout=10", "--", remote, REMOTE_SIGN], None
    else:
        cmd, cwd = ["sh", "-c", SIGN], folder()
    try:
        p = subprocess.run(cmd, input=data, stdout=subprocess.PIPE, cwd=cwd)
    except OSError as e:
        raise CertError(f"cannot run {cmd[0]}: {e.strerror}")
    if p.returncode == 3:
        raise CertError(f"{where} does not hold the CA's key. Give --token-from the first node, the one "
                        "where spark-smi --setup-agent --tls ran without --token-from")
    if p.returncode:
        raise CertError(f"could not get a certificate from {where}")
    return _signed(p.stdout, key, where)


def save_ca(cert):
    """Trust the CA another node sent. A different one already here is kept
    as *.old. Returns a line to print, or None when nothing changed."""
    path = cluster.default_ca_file()
    try:
        with open(path, encoding="utf-8") as f:
            if f.read().strip() == cert.strip():
                return None
    except (OSError, UnicodeDecodeError):
        pass
    moved = [p for p in (path, os.path.join(folder(), "ca.key")) if os.path.lexists(p)]
    for p in moved:
        os.replace(p, p + ".old")
    write_private(path, cert.encode())
    line = f"Saved the CA certificate for --cluster in {path}."
    return line + (" The one it replaces is kept beside it as .old." if moved else "")
