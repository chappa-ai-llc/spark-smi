"""Cluster mode (Phase 6): JSON wire format for one node's sample, a
read-only HTTP sample server (--serve), --cluster host-list parsing, and the
background aggregator that polls every member once per tick without ever
blocking the render thread. Stdlib only (json/threading/urllib/http.server/
subprocess) -- no new dependencies, matching the rest of the app.

Wire format: State.sample() is already plain dicts/lists/primitives EXCEPT
mem.vm/mem.swap, which are psutil named tuples -- to_wire()/from_wire() are
the only two functions that know that; every other collector field round-
trips through json.dumps/json.loads unchanged. build_json_payload() is what
`--json`, `--serve`'s /sample, and the aggregator's HTTP/ssh polls all
produce/consume, so a node polling itself over HTTP sees exactly the same
shape it would have gotten from a local State.sample() call.
"""
import hmac
import http.client
import http.server
import ipaddress
import re
import socket
import ssl
import json
import os
import platform
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import Future
from types import SimpleNamespace

import psutil

from . import metrics
from . import node
from . import tasks

try:
    from . import VERSION
except ImportError:
    VERSION = "5.19.2"

DEFAULT_PORT = 8817
CONNECT_TIMEOUT = 2.0        # reaching an agent, TLS handshake included
POLL_TIMEOUT = 6.0           # its answer: a sample may wait on collectors.SMI_TIMEOUT (#47)
SSH_CONNECT_TIMEOUT = 3.0    # ssh bootstrap fallback -- much slower than HTTP
SSH_TOTAL_TIMEOUT = 5.0
STALE_MULTIPLIER = 3         # a member is "stale" after 3 * rate seconds
HIST_LONG = 3600             # page 3's per-node history, in polls (app.HIST_LONG)
FABRIC_MIN_MBIT = 25000      # a NIC this fast or faster counts as cluster fabric
CACHE_TTL = 0.5              # --serve response cache (spec: no poll-storm hammering)
SCHEME_HEADER = "X-Spark-Scheme"  # a TLS agent's answer to a plain request: "https"
REQUEST_TIMEOUT = 30        # --serve: seconds a connection may sit idle (handshake, request)
TLS_RELOAD_CHECK = 60       # --serve: seconds between looks at the cert/key files' mtimes
MAX_CONNECTIONS = 64        # --serve: open connections at once, all clients together (#26)
MAX_PER_CLIENT = 8          # --serve: open connections at once from one address (#26)
DEFAULT_CONFIG_PATH = os.path.expanduser(os.path.join("~", ".config", "spark-smi", "cluster"))


def local_hostname():
    """The machine's real short hostname -- used to recognise this node's
    own cluster-list entry and by fabtest to choose local vs ssh. Never the
    display name: see node.py."""
    return node.hostname()


def _own_addresses():
    """This machine's interface addresses, loopback left out."""
    out = set()
    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            try:
                ip = ipaddress.ip_address(a.address.split("%")[0])
            except ValueError:
                continue   # a MAC address
            if not ip.is_loopback:
                out.add(ip)
    return out


def is_this_machine(host):
    """True when a cluster-list host is this machine: by its real short
    hostname, or by one of its own addresses (#34). A loopback address does
    not count: it can be a tunnel to another node."""
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host.strip("[]").split("%")[0])
    except ValueError:
        return host.split(".")[0] == local_hostname()
    return ip in _safe(_own_addresses, set())


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def _read_text_stripped(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
        text = data.decode("utf-8", "ignore").replace("\x00", "").strip()
        return text or None
    except Exception:
        return None


def machine_model():
    """Same device-tree/DMI probe pages.py's header uses -- duplicated here
    (rather than imported) because it's one tiny, dependency-free helper and
    importing pages.py from cluster.py just for this would risk a cycle
    (pages.py has no reason to import cluster.py, but app.py imports both)."""
    m = (_read_text_stripped("/proc/device-tree/model")
         or _read_text_stripped("/sys/devices/virtual/dmi/id/product_name"))
    return m.replace("_", " ") if m else None


# =========================================================================
# Wire format
# =========================================================================

def _tuple_to_dict(obj):
    if obj is None:
        return None
    if hasattr(obj, "_asdict"):
        try:
            return dict(obj._asdict())
        except Exception:
            return None
    if isinstance(obj, dict):
        return obj
    return None


def to_wire(sample):
    """sample() -> a JSON-safe plain dict. mem.vm/mem.swap (psutil named
    tuples) are the only fields in State.sample() that aren't already plain
    dicts/lists/primitives -- everything else passes through untouched."""
    out = dict(sample)
    # Local long histories (#14) stay on this machine: a second's sample
    # carries HIST_LEN points per series, never the hour behind them.
    out.pop("long", None)
    mem = dict(out.get("mem") or {})
    mem["vm"] = _tuple_to_dict(mem.get("vm"))
    mem["swap"] = _tuple_to_dict(mem.get("swap"))
    out["mem"] = mem
    return out


def from_wire(payload):
    """Reverse of to_wire(): reconstructs mem.vm/mem.swap as SimpleNamespace
    so pages.py's build_page1/build_page2 -- written against psutil's named-
    tuple attribute access (vm.total, vm.percent, getattr(vm, "cached", 0),
    ...) -- work UNMODIFIED against a remote sample. This is the whole point
    of the wire format being "the same shape sample() already produces"."""
    sample = dict(payload)
    mem = dict(sample.get("mem") or {})
    vm, swap = mem.get("vm"), mem.get("swap")
    mem["vm"] = SimpleNamespace(**vm) if isinstance(vm, dict) else None
    mem["swap"] = SimpleNamespace(**swap) if isinstance(swap, dict) else None
    sample["mem"] = mem
    return sample


def build_json_payload(state):
    """The --json / HTTP /sample wire payload: State.sample() plus node
    metadata, merged at the TOP level (payload["node"] alongside
    payload["cpu"], not nested under a "meta" key) so every consumer --
    --json's stdout, /sample's response body, the cluster aggregator -- sees
    one flat dict."""
    sample = state.sample()
    payload = to_wire(sample)
    payload["tasks"] = tasks_payload(state, sample)
    payload["node"] = node.display_name()
    payload["model"] = machine_model()
    payload["version"] = VERSION
    payload["ts"] = time.time()
    return payload


def tasks_payload(state, sample):
    """The payload's "tasks" key (#14 step 4): {"shared": False} unless
    this agent was started with --share-tasks (state.share_tasks), then
    tasks.wire_tree() of a fresh TaskCollector sample -- command lines only
    with --share-args too. A failure shares nothing rather than raise."""
    if not getattr(state, "share_tasks", False):
        return {"shared": False}
    try:
        tree = state.tasks.sample(sample.get("gpus") or [])
        return tasks.wire_tree(tree, share_args=getattr(state, "share_args", False))
    except Exception:
        return {"shared": False}


def dumps(payload):
    """json.dumps with the default=str safety net the spec calls for -- a
    guard against some future collector field sneaking in a non-primitive
    (e.g. a Path); nothing in the current sample() shape needs it."""
    return json.dumps(payload, default=str)


# =========================================================================
# HTTP server (--serve)
# =========================================================================

class _SampleCache:
    """Serializes the same sample for CACHE_TTL seconds so a poll storm from
    many cluster members can't hammer the local collectors -- collection
    still happens on whichever request thread misses the cache
    (ThreadingHTTPServer), but at most once per CACHE_TTL window."""

    def __init__(self, state):
        self.state = state
        self.lock = threading.Lock()
        self._payload = None
        self._body = None
        self._metrics = None
        self._ts = 0.0

    def _fresh(self):
        # under self.lock: one sample serves /sample and /metrics alike
        now = time.time()
        if self._payload is None or now - self._ts >= CACHE_TTL:
            self._payload = build_json_payload(self.state)
            self._body = self._metrics = None
            self._ts = now

    def get(self):
        with self.lock:
            self._fresh()
            if self._body is None:
                self._body = dumps(self._payload).encode("utf-8")
            return self._body

    def metrics(self):
        """GET /metrics's body: the same sample in Prometheus text."""
        with self.lock:
            self._fresh()
            if self._metrics is None:
                self._metrics = metrics.render(self._payload).encode("utf-8")
            return self._metrics


def _plain_http_first(sock):
    """True when a connection's first byte is an ASCII capital, the start
    of a plain HTTP method ("GET"), where a TLS ClientHello starts 0x16.
    Peeks only: the bytes stay for the handshake or the request parser."""
    try:
        first = sock.recv(1, socket.MSG_PEEK)
    except (BlockingIOError, InterruptedError):
        return False
    return len(first) == 1 and 0x41 <= first[0] <= 0x5A


def _make_handler(cache, token, verbose):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = f"spark-smi/{VERSION}"
        protocol_version = "HTTP/1.1"
        timeout = REQUEST_TIMEOUT   # StreamRequestHandler applies it per connection

        _plain_on_tls = False
        _wrapped = False

        def setup(self):
            # TLS wrap and handshake here, in the connection's own thread
            # with its timeout, never in the accept loop, so a client that
            # never finishes it holds only its own thread.
            self.request.settimeout(REQUEST_TIMEOUT)
            tls = getattr(self.server, "tls", None)
            if tls is not None:
                if _plain_http_first(self.request):
                    # A plain HTTP request on the TLS port: answer it in
                    # plain HTTP with where to go (parse_request), rather
                    # than close it without a word.
                    self._plain_on_tls = True
                else:
                    sock = tls.context.wrap_socket(
                        self.request, server_side=True, do_handshake_on_connect=False)
                    self.request, self._wrapped = sock, True
                    try:
                        sock.do_handshake()
                    except BaseException:
                        sock.close()
                        raise
            super().setup()

        def finish(self):
            try:
                super().finish()
            finally:
                if self._wrapped:
                    # the accepted socket was handed to the TLS wrapper, so
                    # the server's own shutdown_request cannot close it
                    try:
                        self.request.close()
                    except Exception:
                        pass

        def parse_request(self):
            if not super().parse_request():
                return False
            if self._plain_on_tls:
                body = dumps({"error": "this agent speaks https", "use": "https"}).encode("utf-8")
                self.close_connection = True
                self.send_response(400)
                self.send_header(SCHEME_HEADER, "https")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except Exception:
                    pass
                return False
            return True

        def log_message(self, fmt, *args):
            if verbose:
                print(f"{self.address_string()} - {fmt % args}", file=sys.stderr)

        def _authorized(self):
            # X-Spark-Token (cluster polls) or "Authorization: Bearer"
            # (what Prometheus sends from its credentials_file)
            if not token:
                return True
            got = self.headers.get("X-Spark-Token", "")
            auth = self.headers.get("Authorization", "")
            if not got and auth[:7].lower() == "bearer ":
                got = auth[7:].strip()
            return hmac.compare_digest(got.encode("utf-8"), token.encode("utf-8"))

        def _send_json(self, code, obj_or_bytes):
            body = obj_or_bytes if isinstance(obj_or_bytes, bytes) else dumps(obj_or_bytes).encode("utf-8")
            self._send(code, body, "application/json")

        def _send(self, code, body, content_type):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def do_GET(self):
            try:
                path = self.path.split("?", 1)[0]
                if path == "/healthz":
                    self._send_json(200, {"ok": True, "node": node.display_name(), "version": VERSION})
                    return
                if path == "/sample":
                    if not self._authorized():
                        self._send_json(403, {"error": "forbidden"})
                        return
                    self._send_json(200, cache.get())
                    return
                if path == "/metrics":
                    if not self._authorized():
                        self._send_json(403, {"error": "forbidden"})
                        return
                    self._send(200, cache.metrics(), metrics.CONTENT_TYPE)
                    return
                self._send_json(404, {"error": "not found"})
            except Exception:
                try:
                    self._send_json(500, {"error": "internal"})
                except Exception:
                    pass

        # Read-only server: every other method is rejected outright.
        def _method_not_allowed(self):
            self._send_json(405, {"error": "method not allowed"})

        do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = _method_not_allowed

    return Handler


class TokenError(Exception):
    """The shared secret was asked for but cannot be used (unreadable or empty
    $SPARK_SMI_TOKEN_FILE, or both variables set). Callers exit on it rather
    than run without the token the operator meant to require."""


def default_token_file():
    """Where a viewer's token lives when no variable names one; written by
    --setup-agent."""
    return os.path.join(os.path.expanduser("~"), ".config", "spark-smi", "token")


def default_ca_file():
    """The CA certificate --setup-agent --tls leaves for this user's viewer."""
    return os.path.join(os.path.dirname(default_token_file()), "ca.crt")


def default_trusted_file():
    """The agents' own certificates the user agreed to with --trust (#32)."""
    return os.path.join(os.path.dirname(default_token_file()), "trusted.crt")


_TRUSTED = re.compile(r"(?:^# (\S+)\n)?(-----BEGIN CERTIFICATE-----\n.+?\n-----END CERTIFICATE-----)\n?",
                      re.S | re.M)


def trust_mark(host, port):
    """The name a --trust certificate is kept under."""
    return f"{host.lower()}:{port}"


def read_trusted(path=None):
    """[(trust_mark or None, PEM)] of the --trust file; [] when there is
    none. One without a mark is nobody's, so it is never used."""
    path = path or default_trusted_file()
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as e:
        raise TLSError(f"cannot read {path}: {getattr(e, 'strerror', None) or 'it is not text'}")
    found = [(m.group(1), m.group(2)) for m in _TRUSTED.finditer(text)]
    if text.strip() and not found:
        raise TLSError(f"{path} holds no certificate. Delete that file")
    return found


def pinned_contexts(entries, default=None):
    """{trust_mark: SSLContext} for the --cluster entries that have a
    --trust certificate. Each context trusts that one certificate besides
    the usual CAs: a self-signed one is often marked as a CA, and must not
    vouch for any other node."""
    kept = {mark: pem for mark, pem in read_trusted() if mark}
    marks = {trust_mark(e["host"], e["port"]) for e in entries if e["kind"] == "http"}
    return {m: client_tls_context(default=default, pin=kept[m]) for m in marks if m in kept}


def trust_leaf(ctx):
    """Let a loaded certificate vouch for itself even when it is not
    self-signed. X509_V_FLAG_PARTIAL_CHAIN; ssl names it from Python 3.10."""
    ctx.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0x80000)


def read_token(environ=None, default=None):
    """The cluster shared secret and where it came from, as (token, source).

    $SPARK_SMI_TOKEN_FILE names a file holding the token (a Docker secret
    under /run/secrets, a systemd LoadCredential file); trailing whitespace
    and newlines are stripped. $SPARK_SMI_TOKEN, the token itself, still
    works for older setups. Neither set -> (None, None). Both set, or a file
    that cannot be read or holds nothing -> TokenError: fail closed, never
    fall back to an open server.

    `default` is a file to use when neither is set and it exists. Only
    --cluster passes one: an agent that served without a token must not
    start asking for one because a file appeared."""
    env = os.environ if environ is None else environ
    path = env.get("SPARK_SMI_TOKEN_FILE") or ""
    inline = env.get("SPARK_SMI_TOKEN") or ""
    if path and inline:
        raise TokenError("set $SPARK_SMI_TOKEN_FILE or $SPARK_SMI_TOKEN, not both")
    if path:
        try:
            with open(path, "r", encoding="utf-8") as f:
                token = f.read().strip()
        except (OSError, UnicodeDecodeError) as e:
            raise TokenError(f"$SPARK_SMI_TOKEN_FILE: cannot read {path}: "
                             f"{getattr(e, 'strerror', None) or e}")
        if not token:
            raise TokenError(f"$SPARK_SMI_TOKEN_FILE: {path} is empty")
        return token, "file"
    if inline:
        return inline, "env"
    if default and os.path.exists(default):
        try:
            return read_token({"SPARK_SMI_TOKEN_FILE": default})[0], "default"
        except TokenError as e:
            raise TokenError(str(e).replace("$SPARK_SMI_TOKEN_FILE: ", ""))
    return None, None


class TLSError(Exception):
    """TLS was asked for but cannot be used (one of the two server files
    named without the other, a file that cannot be loaded, a CA file that
    cannot be read). Callers exit on it rather than serve or poll in clear
    text when the operator meant TLS."""


def _tls_server_context(cert, key):
    """A server SSLContext for this cert/key pair: TLS 1.2 at least, the
    Python ssl module's default ciphers and key-exchange groups (TLS 1.3's
    include the hybrid post-quantum X25519MLKEM768 where the system OpenSSL
    has it, 3.5 and later). Raises TLSError with the reason."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        ctx.load_cert_chain(cert, key)
    except (OSError, ssl.SSLError) as e:
        why = getattr(e, "strerror", None) or getattr(e, "reason", None) or str(e)
        raise TLSError(f"cannot load {cert} with {key}: {why}")
    return ctx


def _mtimes(*paths):
    out = []
    for p in paths:
        try:
            out.append(os.stat(p).st_mtime_ns)
        except OSError:
            out.append(None)
    return tuple(out)


class ServerTLS:
    """--serve's certificate and key. `context` is the SSLContext new
    connections are wrapped with; maybe_reload() swaps in a fresh one when
    either file changes (a renewed certificate), keeping the old one if
    the new pair does not load, so a half-written renewal never stops the
    agent. A fresh context, not load_cert_chain on the live one: a failed
    load can leave a context holding the new cert with the old key."""

    def __init__(self, cert, key, log=None):
        self.cert, self.key = cert, key
        self.context = _tls_server_context(cert, key)
        self._stamp = _mtimes(cert, key)
        self._checked = time.monotonic()
        self._log = log or (lambda msg: print(msg, file=sys.stderr))

    def maybe_reload(self, now=None):
        """Look at the files at most every TLS_RELOAD_CHECK seconds. True
        when a new context was loaded."""
        now = time.monotonic() if now is None else now
        if now - self._checked < TLS_RELOAD_CHECK:
            return False
        self._checked = now
        stamp = _mtimes(self.cert, self.key)
        if stamp == self._stamp:
            return False
        try:
            ctx = _tls_server_context(self.cert, self.key)
        except TLSError as e:
            # Keep serving with the loaded pair; try again next look (the
            # stamp is not taken, so a finished renewal still loads).
            self._log(f"spark-smi --serve: kept the loaded certificate: {e}")
            return False
        self.context = ctx
        self._stamp = stamp
        self._log(f"spark-smi --serve: loaded the renewed certificate {self.cert}")
        return True


def read_tls(environ=None):
    """--serve's TLS from $SPARK_SMI_TLS_CERT_FILE and $SPARK_SMI_TLS_KEY_FILE
    (PEM; the cert file may carry the chain): a ServerTLS, or None when
    neither is set. One without the other, or a pair that does not load ->
    TLSError: fail closed, never fall back to clear text."""
    env = os.environ if environ is None else environ
    cert = env.get("SPARK_SMI_TLS_CERT_FILE") or ""
    key = env.get("SPARK_SMI_TLS_KEY_FILE") or ""
    if not cert and not key:
        return None
    if not (cert and key):
        raise TLSError("set both $SPARK_SMI_TLS_CERT_FILE and $SPARK_SMI_TLS_KEY_FILE, or neither")
    return ServerTLS(cert, key)


def client_tls_context(environ=None, default=None, pin=None):
    """The SSLContext --cluster's https:// polls use: the certificate is
    always verified (hostname too), against $SPARK_SMI_TLS_CA_FILE alone
    when it names a CA file (a private CA), else the system trust store,
    plus the CA in the file `default` when it exists and is not empty
    (default_ca_file(), passed by --cluster). Either way `pin`, a PEM
    certificate the user accepted with --trust, is added: use that context
    for its own node only (pinned_contexts()). TLS 1.2 at least. An unreadable CA file -> TLSError."""
    env = os.environ if environ is None else environ
    ca = env.get("SPARK_SMI_TLS_CA_FILE") or None
    try:
        ctx = ssl.create_default_context(cafile=ca)
    except (OSError, ssl.SSLError) as e:
        why = getattr(e, "strerror", None) or getattr(e, "reason", None) or str(e)
        raise TLSError(f"$SPARK_SMI_TLS_CA_FILE: cannot load {ca}: {why}. Unset the variable if you no longer need it")
    if not ca and default and os.path.exists(default):
        try:
            if os.path.getsize(default):
                ctx.load_verify_locations(cafile=default)
        except (OSError, ssl.SSLError) as e:
            why = getattr(e, "strerror", None) or getattr(e, "reason", None) or str(e)
            raise TLSError(f"cannot load the CA certificate {default}: {why}. Delete or replace that file")
    if pin:
        try:
            ctx.load_verify_locations(cadata=pin)
        except (ValueError, ssl.SSLError):
            raise TLSError(f"{default_trusted_file()} holds a damaged certificate. Delete that file, "
                           "then run --trust again")
        trust_leaf(ctx)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class _Server(http.server.ThreadingHTTPServer):
    """ThreadingHTTPServer that serves TLS when `tls` is set (the handler
    wraps the connection and shakes hands in its own thread; a plain HTTP
    request gets a plain 400 naming https, SCHEME_HEADER), looks for a
    renewed certificate between requests, and reports a client's failed
    connection (bad handshake, reset, timeout) as one stderr line under
    --serve-verbose instead of a traceback.

    Open connections are capped (#26): MAX_CONNECTIONS in all and
    MAX_PER_CLIENT from one address. One over either cap is closed in the
    accept loop, before any handshake or parsing, so a flood of idle
    connections cannot use up the node's threads. A viewer or a Prometheus
    scrape holds one connection at a time."""
    daemon_threads = True
    tls = None
    verbose = False
    max_connections = MAX_CONNECTIONS
    max_per_client = MAX_PER_CLIENT

    def __init__(self, *args, **kwargs):
        self._conn_lock = threading.Lock()
        self._open = {}         # client address -> open connections
        self._open_total = 0
        super().__init__(*args, **kwargs)

    def open_connections(self):
        with self._conn_lock:
            return self._open_total

    def _take(self, ip):
        with self._conn_lock:
            if self._open_total >= self.max_connections:
                return "too many connections"
            if self._open.get(ip, 0) >= self.max_per_client:
                return "too many connections from this address"
            self._open_total += 1
            self._open[ip] = self._open.get(ip, 0) + 1
            return None

    def _release(self, ip):
        with self._conn_lock:
            self._open_total -= 1
            left = self._open.get(ip, 0) - 1
            if left > 0:
                self._open[ip] = left
            else:
                self._open.pop(ip, None)

    def process_request(self, request, client_address):
        ip = client_address[0]
        why = self._take(ip)
        if why is not None:
            if self.verbose:
                print(f"{ip} - refused: {why}", file=sys.stderr)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release(ip)   # the thread never started
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release(client_address[0])

    def service_actions(self):
        if self.tls is not None:
            try:
                self.tls.maybe_reload()
            except Exception:
                pass

    def handle_error(self, request, client_address):
        if self.verbose:
            err = sys.exc_info()[1]
            print(f"{client_address[0]} - connection failed: {err}", file=sys.stderr)


def _is_loopback(host):
    return host in ("localhost", "127.0.0.1", "::1")


def run_server(state, port=DEFAULT_PORT, verbose=False, host="", token=None,
               token_source=None, tls=None):
    """Blocks serving GET /sample, /metrics + /healthz until Ctrl-C. Read-only: any
    other method/path gets 404/405. Optional shared-secret auth: `token`
    from read_token() (header X-Spark-Token or "Authorization: Bearer",
    constant-time compare -> 403
    when set and missing/wrong). HTTPS when `tls` (read_tls()) is given.
    Logs one line per request to stderr only when `verbose`
    (--serve-verbose)."""
    cache = _SampleCache(state)
    handler = _make_handler(cache, token, verbose)
    httpd = _Server((host, port), handler)
    httpd.tls = tls
    httpd.verbose = verbose
    print(f"spark-smi --serve: listening on :{port} (node {node.display_name()})"
          + (" [https]" if tls else " [http]")
          + (" [token required]" if token else " [no token -- open on this port]"), file=sys.stderr)
    if token_source == "env":
        print("spark-smi --serve: token read from $SPARK_SMI_TOKEN; prefer "
              "$SPARK_SMI_TOKEN_FILE (a file only this user can read)", file=sys.stderr)
    if token and not tls and not _is_loopback(host):
        print("spark-smi --serve: the token and samples cross the network in clear "
              "text; set $SPARK_SMI_TLS_CERT_FILE and $SPARK_SMI_TLS_KEY_FILE to "
              "serve HTTPS", file=sys.stderr)
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


# =========================================================================
# --cluster host-list parsing
# =========================================================================

def _parse_entry(raw):
    """One --cluster entry -> {"kind", "scheme", "host", "port", "raw"}.
    "ssh:host"; "https://host[:port]" (TLS, certificate verified) or
    "http://host[:port]"; "host[:port]" stays plain HTTP, as before."""
    raw = raw.strip()
    if raw.startswith("ssh:"):
        return {"kind": "ssh", "scheme": None, "host": raw[4:], "port": None, "raw": raw}
    scheme, rest = "http", raw
    low = raw.lower()
    for sch in ("https", "http"):
        if low.startswith(sch + "://"):
            scheme, rest = sch, raw[len(sch) + 3:].rstrip("/")
            break
    if ":" in rest:
        host, _, port_s = rest.rpartition(":")
        try:
            port = int(port_s)
        except ValueError:
            host, port = rest, DEFAULT_PORT
    else:
        host, port = rest, DEFAULT_PORT
    return {"kind": "http", "scheme": scheme, "host": host, "port": port, "raw": raw}


def parse_cluster_hosts(value):
    """`value` is the --cluster CLI argument (may be None/""  for a bare
    --cluster): a comma-separated host list, "@path/to/file" (one entry per
    line, "#" comments, blank lines skipped), or nothing -- in which case
    ~/.config/spark-smi/cluster is tried. Entry forms: "host" (poll
    http://host:8817/sample), "host:port", "https://host[:port]" (TLS,
    certificate verified; "http://" also accepted), "ssh:host" (bootstrap fallback:
    `ssh -o BatchMode=yes host spark-smi --json` per tick -- fine for small
    clusters, not a substitute for --serve at any real scale). Returns
    (entries, cluster_name); cluster_name is the @file stem, or "cluster"
    for an inline list / the config-file fallback. Raises on an explicit
    @file/config path that doesn't exist or can't be read -- caller decides
    how to report that (main() prints and exits)."""
    name = "cluster"
    lines = []
    value = value.strip() if value else value
    if value and value.startswith("@"):
        path = value[1:]
        name = os.path.splitext(os.path.basename(path))[0] or "cluster"
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    elif value:
        lines = value.split(",")
    else:
        path = DEFAULT_CONFIG_PATH
        if not os.path.exists(path):
            raise FileNotFoundError(
                f"--cluster given with no hosts and no config file at {path}")
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    entries = []
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if line:
            entries.append(_parse_entry(line))
    return entries, name


# =========================================================================
# Aggregator: background polling, never blocks the render thread
# =========================================================================

def fabric_nics(nics):
    """The NICs that carry the cluster's traffic: every link-up port of
    FABRIC_MIN_MBIT or more, else (a cluster on plain Ethernet) every
    link-up port. Page 3's dials, columns and history all use this one
    rule, so a management port never dilutes a fabric figure."""
    up = [n for n in nics or [] if n.get("up")]
    fast = [n for n in up if (n.get("speed_mbit") or 0) >= FABRIC_MIN_MBIT]
    return fast or up


def node_power(sample):
    """(watts, source) for a node: the board's dc_input rail when the spbm
    driver reports it ("wall"), else the GPUs' own power draw ("gpu"), else
    (None, None)."""
    for r in (sample or {}).get("power_rails") or []:
        if r.get("label") == "dc_input" and isinstance(r.get("watts"), (int, float)):
            return float(r["watts"]), "wall"
    total, seen = 0.0, False
    for g in (sample or {}).get("gpus") or []:
        try:
            total += float(str(g.get("pwr_str", "")).split()[0])
            seen = True
        except Exception:
            pass
    return (total, "gpu") if seen else (None, None)


def history_point(sample):
    """{series key: value} for one poll of one node: "cpu" and "mem" (%),
    "rx"/"tx" (fabric bits/s), "pwr" (W), "temp" (the hottest of CPU, GPUs
    and NIC ASIC, °C) and "gpu:<id>" (util %) -- each only when the sample
    has it."""
    out = {}
    try:
        clusters = ((sample.get("cpu") or {}).get("clusters")) or []
        n = sum(len(c.get("cores") or []) for c in clusters)
        if n:
            out["cpu"] = sum((c.get("avg") or 0) * len(c.get("cores") or []) for c in clusters) / n
        vm = (sample.get("mem") or {}).get("vm")
        pct = getattr(vm, "percent", None) if vm is not None else None
        if isinstance(pct, (int, float)):
            out["mem"] = float(pct)
        fab = fabric_nics(sample.get("nics"))
        if fab:
            out["rx"] = float(sum(n.get("rx_bps") or 0 for n in fab))
            out["tx"] = float(sum(n.get("tx_bps") or 0 for n in fab))
        watts, _ = node_power(sample)
        if watts is not None:
            out["pwr"] = watts
        temps = [(sample.get("cpu") or {}).get("temp"), sample.get("nic_asic_temp")]
        temps += [g.get("temp") for g in sample.get("gpus") or []]
        temps = [float(t) for t in temps if isinstance(t, (int, float))]
        if temps:
            out["temp"] = max(temps)
        for g in sample.get("gpus") or []:
            if isinstance(g.get("util"), (int, float)):
                out[f"gpu:{g.get('id')}"] = float(g["util"])
    except Exception:
        pass
    return out


class NodeHistory:
    """Page 3's long history for one member, filled by the viewer from its
    own polls (#14 step 3). It never goes on the wire: an agent's sample
    carries 60 points per series, and this is how the viewer keeps the hour
    behind them. A failed poll appends None to every series, so time keeps
    its pace across an outage (the charts draw the gap as empty)."""

    def __init__(self, maxlen=HIST_LONG):
        self.maxlen = maxlen
        self._s = {}
        self._lock = threading.Lock()

    def record(self, sample):
        point = history_point(sample) if sample else {}
        with self._lock:
            for key in set(self._s) | set(point):
                d = self._s.get(key)
                if d is None:
                    d = self._s[key] = deque(maxlen=self.maxlen)
                d.append(point.get(key))

    def series(self, key, n=None):
        """The newest `n` points of one series (all of them when n is None),
        as a list; [] for a series never seen."""
        with self._lock:
            d = self._s.get(key)
            if not d:
                return []
            if n is None or n >= len(d):
                return list(d)
            return list(d)[-n:]

    def __len__(self):
        with self._lock:
            return max((len(d) for d in self._s.values()), default=0)


class ClusterMember:
    def __init__(self, entry, is_local, hist_len=HIST_LONG):
        self.entry = entry
        self.is_local = is_local
        self.name = entry["host"]
        self.sample = None       # freshest known parsed sample dict, or None
        self.last_ok_ts = 0.0
        self.error = None
        self.last_seen_summary = None  # short text kept around after going stale
        self.hist = NodeHistory(hist_len)
        self.scheme = None       # the scheme _poll_http found ("http"/"https")
        self.scheme_checked = False
        self.poll = None         # the running or last poll's Future (ClusterAggregator._submit)
        self.took = 0.0          # seconds the last good poll needed
        self._lock = threading.Lock()

    def snapshot(self):
        with self._lock:
            return self.sample, self.last_ok_ts, self.error, self.last_seen_summary

    def set_ok(self, sample):
        with self._lock:
            self.sample = sample
            self.last_ok_ts = time.time()
            self.error = None
            self.last_seen_summary = _summarize(sample)
        self.hist.record(sample)

    def set_err(self, msg):
        with self._lock:
            self.error = msg
        self.hist.record(None)


def _summarize(sample):
    """One-line "last seen" text for a member that's since gone stale, e.g.
    "gpu 71% · 342 W · asic 66C".
    Best-effort -- any missing field is just dropped, never a crash."""
    try:
        gpus = sample.get("gpus") or []
        bits = []
        if gpus:
            # busiest GPU, not gpus[0]: eGPUs enumerate as index 0 on the DGX
            # Spark, which would make a stale-node summary quote the wrong chip
            g = max(gpus, key=lambda g: g.get("util") or 0)
            util = g.get("util")
            if util is not None:
                bits.append(f"gpu {int(util)}%")
            pwr = g.get("pwr_str")
            if pwr and pwr != "N/A":
                bits.append(pwr)
        asic = sample.get("nic_asic_temp")
        if asic is not None:
            bits.append(f"asic {int(asic)}C")
        return " · ".join(bits) or None
    except Exception:
        return None


_LOCAL_DOMAINS_CACHE = None


def _local_domains():
    """Candidate DNS suffixes for short-name entries, best source first:
    reverse-PTR of our own primary IP (it can be right where getfqdn() says
    'localhost' and the search domain names another zone),
    then getfqdn, then resolv.conf search domains. Cached — three probes
    per process is enough."""
    global _LOCAL_DOMAINS_CACHE
    if _LOCAL_DOMAINS_CACHE is not None:
        return _LOCAL_DOMAINS_CACHE
    domains = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(1.0)
        s.connect(("8.8.8.8", 80))
        own_ip = s.getsockname()[0]
        s.close()
        ptr = socket.gethostbyaddr(own_ip)[0]
        if "." in ptr:
            domains.append(ptr.split(".", 1)[1])
    except Exception:
        pass
    try:
        fqdn = socket.getfqdn()
        if "." in fqdn and fqdn != "localhost.localdomain":
            domains.append(fqdn.split(".", 1)[1])
    except Exception:
        pass
    try:
        with open("/etc/resolv.conf") as f:
            for line in f:
                parts = line.split()
                if parts and parts[0] in ("search", "domain"):
                    domains.extend(p for p in parts[1:] if "." in p or p.isalpha())
    except Exception:
        pass
    seen, out = set(), []
    for d in domains:
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    _LOCAL_DOMAINS_CACHE = out
    return out


def _resolve_host(member):
    """The host to actually connect to. On the first DNS failure of a
    dot-less entry, tries entry+local-domain candidates once and caches
    whichever resolves (member.resolved_host)."""
    cached = getattr(member, "resolved_host", None)
    if cached:
        return cached
    host = member.entry["host"]
    try:
        socket.getaddrinfo(host, None)
        member.resolved_host = host
        return host
    except Exception:
        pass
    if "." not in host:
        for dom in _local_domains():
            cand = f"{host}.{dom}"
            try:
                socket.getaddrinfo(cand, None)
                member.resolved_host = cand
                return cand
            except Exception:
                continue
    return host  # let the poll fail and report DNS


def _short_error(e):
    """Compress an exception into the word a human debugging 'offline'
    actually needs: dns / refused / timeout / http NNN / ..."""
    s = str(e)
    if isinstance(e, OSError) and isinstance(getattr(e, "reason", None), Exception):
        s = str(e.reason)
    low = s.lower()
    if "name resolution" in low or "getaddrinfo" in low or "name or service" in low:
        return "dns"
    if "refused" in low:
        return "refused"
    if "timed out" in low or "timeout" in low:
        return "timeout"
    if "certificate has expired" in low:
        return "tls expired"
    if "certificate verify failed" in low:
        return "tls name" if "hostname" in low or "ip address mismatch" in low else "tls cert"
    if "wrong version number" in low or "record layer failure" in low:
        return "not tls"
    if "remote end closed" in low or "connection reset" in low:
        return "closed"
    m = re.search(r"HTTP Error (\d+)", s)
    if m:
        return f"http {m.group(1)}"
    return s[:40]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """An agent never redirects; following one would carry the token to
    wherever it points (even from https:// to http://). A redirect is an
    error ("http 30x") instead."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _TwoLimits:
    """Connects within CONNECT_TIMEOUT, then waits the request's own timeout
    for the answer: a node that is off is known soon, and a slow sample
    still arrives (#47)."""

    def connect(self):
        answer = self.timeout
        self.timeout = min(answer, CONNECT_TIMEOUT)
        try:
            super().connect()
        finally:
            self.timeout = answer
        self.sock.settimeout(answer)


class _HTTPConnection(_TwoLimits, http.client.HTTPConnection):
    pass


class _HTTPSConnection(_TwoLimits, http.client.HTTPSConnection):
    pass


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTPConnection, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context):
        super().__init__(context=context)
        self._ctx = context

    def https_open(self, req):
        return self.do_open(_HTTPSConnection, req, context=self._ctx)


def _opener(tls_context=None):
    """urllib opener for agent polls: no redirects, and https:// checked
    against `tls_context` (client_tls_context()) when given."""
    handlers = [_NoRedirect(), _HTTPHandler()]
    if tls_context is not None:
        handlers.append(_HTTPSHandler(tls_context))
    return urllib.request.build_opener(*handlers)


def _healthz(opener, scheme, host, port):
    with opener.open(urllib.request.Request(f"{scheme}://{host}:{port}/healthz"),
                     timeout=CONNECT_TIMEOUT) as resp:
        resp.read()


def _check_scheme(opener, host, port):
    """Which scheme a plain-HTTP entry's agent speaks, asked of /healthz
    without the token, so the token never goes out in plain text to an
    agent that serves TLS. "https" when the agent says so (SCHEME_HEADER)
    or, for an agent before 5.13.1 that closes a plain request without a
    word, when a verified TLS /healthz then answers. Raises the poll's
    error when neither speaks."""
    try:
        _healthz(opener, "http", host, port)
        return "http"
    except urllib.error.HTTPError as e:
        if (e.headers.get(SCHEME_HEADER) or "").strip().lower() == "https":
            return "https"
        return "http"   # any other HTTP answer is a plain agent (404 on an old one)
    except Exception as e:
        if _short_error(e) != "closed":
            raise
        try:
            _healthz(opener, "https", host, port)
        except Exception as e2:
            # a TLS agent we cannot trust says more than "closed"
            raise e2 if _short_error(e2).startswith("tls") else e
        return "https"


def fix_hint(err, entry):
    """One plain line on what to do about a member's poll error, or None.
    Page 3 shows it beside "unreachable"."""
    if not err or not entry or entry.get("kind") != "http":
        return None
    port = entry.get("port") or DEFAULT_PORT
    name = (entry.get("host") or "HOST") + ("" if port == DEFAULT_PORT else f":{port}")
    hints = {
        "refused": f"no agent on port {port}: on that node run spark-smi --setup-agent",
        "timeout": f"no answer: check the node is up and port {port} is open",
        "dns": "name not found: use the node's full name or address",
        "http 403": f"token refused: here, run spark-smi --setup-agent --token-from {entry.get('host') or 'HOST'}, or set SPARK_SMI_TOKEN_FILE",
        "tls cert": f"certificate not trusted: here, run spark-smi --trust {name}",
        "tls expired": "certificate expired: run the same spark-smi --setup-agent --tls command on that node again",
        "tls name": "certificate is for another name: use the name on it",
        "not tls": "the agent speaks plain http: drop https:// from the entry",
        "closed": "the agent closed the connection: it may be at its connection limit",
    }
    return hints.get(err)


def _poll_http(member, token, opener=None):
    entry = member.entry
    opener = opener or _opener()
    host = _resolve_host(member)
    scheme = getattr(member, "scheme", None) or entry.get("scheme") or "http"
    if scheme == "http" and not getattr(member, "scheme_checked", False):
        try:
            scheme = _check_scheme(opener, host, entry["port"])
        except Exception as e:
            member.set_err(_short_error(e))
            return
        # sticks for the member's life: never back from https to http
        member.scheme, member.scheme_checked = scheme, True
    url = f"{scheme}://{host}:{entry['port']}/sample"
    req = urllib.request.Request(url)
    if token:
        req.add_header("X-Spark-Token", token)
    try:
        with opener.open(req, timeout=POLL_TIMEOUT) as resp:
            body = resp.read()
        payload = json.loads(body.decode("utf-8"))
        member.set_ok(from_wire(payload))
    except Exception as e:
        member.set_err(_short_error(e))


def _poll_ssh(member):
    entry = dict(member.entry)
    entry["host"] = _resolve_host(member)
    try:
        res = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(SSH_CONNECT_TIMEOUT)}",
             entry["host"], "spark-smi", "--json"],
            capture_output=True, text=True, timeout=SSH_TOTAL_TIMEOUT)
        if res.returncode != 0:
            member.set_err((res.stderr or "ssh failed").strip()[:200] or f"ssh exit {res.returncode}")
            return
        payload = json.loads(res.stdout)
        member.set_ok(from_wire(payload))
    except Exception as e:
        member.set_err(str(e))


def _poll_local(member, local_state):
    try:
        # Tag the local sample with the display name, as a remote node's
        # payload is, so page 3/4 and drilldown show --node-name here too.
        # Unset, it is the short hostname -- the same name the member's
        # cluster-list entry matched on, so nothing changes.
        sample = dict(local_state.sample())
        sample["node"] = node.display_name()
        member.set_ok(sample)
    except Exception as e:
        member.set_err(str(e))


class ClusterAggregator:
    """Owns the member list and a background thread that polls every member
    once per tick (`rate` seconds), each in a thread of its own, unless its
    last poll still runs: a slow member never holds back the others (#47).
    The render thread only
    ever calls get_views() -- it never blocks on the network; it draws
    whatever's freshest and marks a member stale once its last_ok_ts is more
    than STALE_MULTIPLIER * rate seconds old, or that many of its own polls
    when those take longer (or it's never answered)."""

    def __init__(self, entries, local_state, rate=1.0, token=None, tls_context=None, pinned=None):
        # pinned: pinned_contexts(), the members with a certificate of their own
        self.rate = max(0.1, rate)
        self.token = token
        self._opener = _opener(tls_context)
        self._pinned = {mark: _opener(ctx) for mark, ctx in (pinned or {}).items()}
        self.local_state = local_state
        self.members = [ClusterMember(e, is_local=is_this_machine(e["host"])) for e in entries]
        self._stop = threading.Event()
        self._thread = None

    def _poll(self, m):
        if m.is_local:
            _poll_local(m, self.local_state)
        elif m.entry["kind"] == "ssh":
            _poll_ssh(m)
        else:
            _poll_http(m, self.token,
                       self._pinned.get(trust_mark(m.entry["host"], m.entry["port"]), self._opener))

    def _submit(self, m):
        """Starts a poll of `m`, or returns the one still running. Daemon
        threads, so quitting never waits for a node."""
        if m.poll is not None and not m.poll.done():
            return m.poll
        done = m.poll = Future()

        def run():
            t0 = time.monotonic()
            try:
                self._poll(m)
            except Exception as e:
                m.set_err(_short_error(e))
            finally:
                if m.error is None:   # a failed poll says nothing of its pace
                    m.took = time.monotonic() - t0
                done.set_result(None)

        try:
            threading.Thread(target=run, daemon=True, name="spark-smi-poll").start()
        except RuntimeError:   # no thread to be had: the next tick tries again
            done.set_result(None)
        return done

    def poll_once_sync(self, budget=CONNECT_TIMEOUT + POLL_TIMEOUT):
        """One blocking round, every member polled concurrently, capped at
        `budget` seconds total -- used by snapshot mode's `--page 3`."""
        futures = [self._submit(m) for m in self.members]
        deadline = time.time() + budget
        for f in futures:
            try:
                f.result(timeout=max(0.05, deadline - time.time()))
            except Exception:
                pass

    def _run(self):
        while not self._stop.is_set():
            for m in self.members:
                self._submit(m)
            self._stop.wait(self.rate)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="spark-smi-cluster-poll")
            self._thread.start()

    def stop(self):
        self._stop.set()

    def get_views(self):
        """[{name, sample, last_ok_ts, error, stale, is_local,
        last_seen_summary, hist}, ...] in member order (hist: the member's
        NodeHistory, read by page 3's big layout) -- the only thing
        pages.build_page3 (and app.py's drilldown lookup) reads."""
        now = time.time()
        out = []
        for m in self.members:
            sample, last_ok, err, last_seen = m.snapshot()
            stale = (sample is None) or ((now - last_ok) > (STALE_MULTIPLIER * max(self.rate, m.took)))
            # Display name: prefer the node's own short hostname from its
            # payload over the connection string ("node-2", not the
            # "node-2.example.com" the cluster list happened to use)
            name = m.name
            if sample and sample.get("node"):
                name = str(sample["node"]).split(".")[0]
            elif any(c.isalpha() for c in name):
                # No payload node name (the local member's sample isn't wire-
                # wrapped): still shorten an FQDN entry -- but never split a
                # bare IP address on its dots
                name = name.split(".")[0]
            out.append({"name": name, "sample": sample, "last_ok_ts": last_ok, "error": err,
                        "stale": stale, "is_local": m.is_local, "last_seen_summary": last_seen,
                        "hist": m.hist,
                        "fix": None if m.is_local else fix_hint(err, m.entry),
                        "scheme": m.scheme or m.entry.get("scheme")})
        return out

    def get_member_sample(self, name):
        """Accepts either the cluster-list entry name or the payload's short
        hostname (views() displays the latter when a sample has arrived)."""
        for m in self.members:
            sample, _, _, _ = m.snapshot()
            payload_name = str(sample.get("node", "")).split(".")[0] if sample else None
            if name in (m.name, payload_name):
                return sample
        return None


# =========================================================================
# ClusterUI: live-mode key-driven state for page 3 (mirrors knobs.KnobUI's
# "pure state transitions, no curses" convention so it's testable headless)
# =========================================================================

SORT_MODES = ["name", "gpu", "power", "alerts"]


class ClusterUI:
    def __init__(self):
        self.selected = 0
        self.scroll = 0
        self.filter_alerts = False
        self.sort_idx = 0
        self.drilldown = False
        self.drilldown_node = None
        self.drilldown_page = 1
        # Cached by pages.build_page3 every render tick (same convention as
        # knobs.KnobUI.last_registry/n_gpus): main_loop's key handling runs
        # BETWEEN renders and has no view of build_page3's own
        # filter/sort/windowing, so it reads these instead of recomputing
        # them -- last_n is the post-filter/sort node count (what ↑/↓ should
        # clamp against), selected_name is the currently-selected row's node
        # name (what Enter drills into).
        self.last_n = 0
        self.selected_name = None
        # Page 3's TOPOLOGY map remembers links here, so a node that stops
        # answering keeps its (dimmed) lines -- see topomap._merge_cache.
        self.topo_cache = {}

    @property
    def sort_mode(self):
        return SORT_MODES[self.sort_idx]

    def cycle_sort(self):
        self.sort_idx = (self.sort_idx + 1) % len(SORT_MODES)

    def toggle_filter(self):
        self.filter_alerts = not self.filter_alerts
        self.selected = 0
        self.scroll = 0

    def move(self, delta, n):
        if n <= 0:
            return
        self.selected = max(0, min(n - 1, self.selected + delta))

    def clamp_scroll(self, n, visible):
        if visible <= 0:
            return
        if self.selected < self.scroll:
            self.scroll = self.selected
        elif self.selected >= self.scroll + visible:
            self.scroll = self.selected - visible + 1
        self.scroll = max(0, min(max(0, n - visible), self.scroll))

    def enter_drilldown(self, node_name):
        self.drilldown = True
        self.drilldown_node = node_name
        self.drilldown_page = 1

    def exit_drilldown(self):
        self.drilldown = False
        self.drilldown_node = None
