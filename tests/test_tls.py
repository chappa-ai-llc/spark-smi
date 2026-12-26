"""--serve over TLS and --cluster's https:// polls (issue #25).

Certificates come from the openssl command at test time (a throwaway CA and
a leaf for "localhost"); the tests that need them skip without it.
"""
import http.server
import io
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spark_smi import app, cluster  # noqa: E402

OPENSSL = shutil.which("openssl")
TOKEN = "s3cret-token"


def _openssl(*args, cwd):
    subprocess.run([OPENSSL, *args], cwd=cwd, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def make_pki(d):
    """A CA (ca.crt) and two leaves it signs for DNS:localhost only:
    leaf.crt/leaf.key and leaf2.crt/leaf2.key (a "renewal")."""
    _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
             "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-days", "2",
             "-subj", "/CN=spark-smi test CA",
             "-addext", "basicConstraints=critical,CA:TRUE",
             "-addext", "keyUsage=critical,keyCertSign,cRLSign", cwd=d)
    with open(os.path.join(d, "leaf.ext"), "w") as f:
        f.write("basicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature\n"
                "extendedKeyUsage=serverAuth\n"
                "subjectAltName=DNS:localhost\n"
                "subjectKeyIdentifier=hash\n"
                "authorityKeyIdentifier=keyid\n")
    for name in ("leaf", "leaf2"):
        _openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                 "-keyout", f"{name}.key", "-out", f"{name}.csr", "-subj", "/CN=localhost", cwd=d)
        _openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.crt", "-CAkey", "ca.key",
                 "-set_serial", str(int.from_bytes(os.urandom(8), "big")), "-days", "2",
                 "-extfile", "leaf.ext", "-out", f"{name}.crt", cwd=d)
    return {n: os.path.join(d, n) for n in
            ("ca.crt", "leaf.crt", "leaf.key", "leaf2.crt", "leaf2.key")}


class _Cache:
    def get(self):
        return json.dumps({"node": "node-1", "ok": 1}).encode()

    def metrics(self):
        return b"# nothing\n"


class _Member:
    """The two calls _poll_http makes on a ClusterMember."""

    def __init__(self, entry):
        self.entry = entry
        self.ok = self.err = None

    def set_ok(self, sample):
        self.ok = sample

    def set_err(self, msg):
        self.err = msg


def start_server(tls=None, handler=None):
    httpd = cluster._Server(("127.0.0.1", 0), handler or cluster._make_handler(_Cache(), TOKEN, False))
    httpd.tls = tls
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return httpd


def stop_server(httpd):
    httpd.shutdown()
    httpd.server_close()


class FixHintTest(unittest.TestCase):
    def test_hints(self):
        e = {"kind": "http", "port": 8817}
        self.assertIn("spark-smi --setup-agent", cluster.fix_hint("refused", e))
        self.assertIn("8817", cluster.fix_hint("timeout", e))
        self.assertIn("SPARK_SMI_TOKEN_FILE", cluster.fix_hint("http 403", e))
        self.assertIn("--trust node-1:9000", cluster.fix_hint("tls cert", {**e, "host": "node-1", "port": 9000}))
        self.assertIsNone(cluster.fix_hint(None, e))
        self.assertIsNone(cluster.fix_hint("refused", {"kind": "ssh"}))
        self.assertIsNone(cluster.fix_hint("something odd", e))

    def test_refused_is_checked_again(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        m = _Member({"kind": "http", "scheme": "http", "host": "127.0.0.1", "port": port, "raw": "x"})
        cluster._poll_http(m, TOKEN)
        self.assertEqual(m.err, "refused")
        self.assertFalse(getattr(m, "scheme_checked", False))


class ParseEntryTest(unittest.TestCase):
    def test_forms(self):
        p = cluster._parse_entry
        self.assertEqual(p("node-1"), {"kind": "http", "scheme": "http", "host": "node-1",
                                       "port": 8817, "raw": "node-1"})
        self.assertEqual(p("node-1:9000")["port"], 9000)
        e = p("https://node-1.example.com")
        self.assertEqual((e["scheme"], e["host"], e["port"]), ("https", "node-1.example.com", 8817))
        e = p("HTTPS://node-1:9443/")
        self.assertEqual((e["scheme"], e["host"], e["port"]), ("https", "node-1", 9443))
        e = p("http://node-1:9000")
        self.assertEqual((e["kind"], e["scheme"], e["port"]), ("http", "http", 9000))
        self.assertEqual(p("ssh:node-2")["kind"], "ssh")

    def test_list_mixes_forms(self):
        entries, _ = cluster.parse_cluster_hosts("node-1, https://node-2, ssh:node-3")
        self.assertEqual([e.get("scheme") for e in entries], ["http", "https", None])


class ReadTlsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def test_neither_set_means_plain_http(self):
        self.assertIsNone(cluster.read_tls({}))
        self.assertIsNone(cluster.read_tls({"SPARK_SMI_TLS_CERT_FILE": "", "SPARK_SMI_TLS_KEY_FILE": ""}))

    def test_one_without_the_other_fails_closed(self):
        for env in ({"SPARK_SMI_TLS_CERT_FILE": "/x.crt"}, {"SPARK_SMI_TLS_KEY_FILE": "/x.key"}):
            with self.assertRaisesRegex(cluster.TLSError, "both"):
                cluster.read_tls(env)

    def test_missing_files_fail_closed(self):
        absent = os.path.join(self.dir.name, "absent")
        with self.assertRaisesRegex(cluster.TLSError, "cannot load"):
            cluster.read_tls({"SPARK_SMI_TLS_CERT_FILE": absent, "SPARK_SMI_TLS_KEY_FILE": absent})

    def test_missing_ca_fails_closed(self):
        with self.assertRaisesRegex(cluster.TLSError, "SPARK_SMI_TLS_CA_FILE"):
            cluster.client_tls_context({"SPARK_SMI_TLS_CA_FILE": os.path.join(self.dir.name, "absent")})

    def test_client_always_verifies(self):
        ctx = cluster.client_tls_context({})
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertGreaterEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)


@unittest.skipUnless(OPENSSL, "needs the openssl command to make test certificates")
class TlsServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.pki = make_pki(cls.dir.name)
        cls.env = {"SPARK_SMI_TLS_CERT_FILE": cls.pki["leaf.crt"],
                   "SPARK_SMI_TLS_KEY_FILE": cls.pki["leaf.key"]}

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def setUp(self):
        self.tls = cluster.read_tls(self.env)
        self.httpd = start_server(self.tls)
        self.port = self.httpd.server_address[1]
        self.ca_ctx = cluster.client_tls_context({"SPARK_SMI_TLS_CA_FILE": self.pki["ca.crt"]})

    def tearDown(self):
        stop_server(self.httpd)

    def poll(self, host="localhost", scheme="https", token=TOKEN, ctx="ca"):
        m = _Member({"kind": "http", "scheme": scheme, "host": host, "port": self.port, "raw": host})
        ctx = self.ca_ctx if ctx == "ca" else ctx
        cluster._poll_http(m, token, cluster._opener(ctx))
        return m

    def test_https_poll_with_the_private_ca(self):
        m = self.poll()
        self.assertIsNone(m.err)
        self.assertEqual(m.ok["node"], "node-1")

    def test_server_context_floor(self):
        self.assertGreaterEqual(self.tls.context.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_token_still_required_over_tls(self):
        self.assertEqual(self.poll(token=None).err, "http 403")

    def test_unknown_ca_is_refused(self):
        self.assertEqual(self.poll(ctx=cluster.client_tls_context({})).err, "tls cert")

    def test_name_not_on_the_certificate_is_refused(self):
        self.assertEqual(self.poll(host="127.0.0.1").err, "tls name")

    def test_plain_entry_to_a_tls_agent_moves_to_https(self):
        m = self.poll(scheme="http")
        self.assertIsNone(m.err)
        self.assertEqual(m.ok["node"], "node-1")
        self.assertEqual(m.scheme, "https")

    def test_plain_request_to_a_tls_agent_is_told_https(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(b"GET /sample HTTP/1.1\r\nHost: x\r\n\r\n")
            got = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                got += chunk
        head = got.split(b"\r\n\r\n", 1)[0].decode()
        self.assertTrue(head.startswith("HTTP/1.1 400"), head)
        self.assertIn("X-Spark-Scheme: https", head)
        self.assertNotIn(b"node-1", got)   # no sample over plain text

    def test_token_never_goes_out_in_plain_text(self):
        sent = []
        real = cluster._opener(self.ca_ctx)

        class Recorder:
            def open(self, req, timeout=None):
                sent.append((req.full_url, req.get_header("X-spark-token")))
                return real.open(req, timeout=timeout)

        m = _Member({"kind": "http", "scheme": "http", "host": "localhost", "port": self.port, "raw": "x"})
        cluster._poll_http(m, TOKEN, Recorder())
        cluster._poll_http(m, TOKEN, Recorder())
        self.assertIsNone(m.err)
        plain = [t for u, t in sent if u.startswith("http://")]
        self.assertEqual(plain, [None])                 # one probe, no token
        self.assertEqual([u.split("/")[-1] for u, _ in sent], ["healthz", "sample", "sample"])

    def test_older_tls_agent_that_closes_is_found_too(self):
        # agents before 5.13.1 close a plain request without a word
        with mock.patch.object(cluster, "_plain_http_first", return_value=False):
            m = self.poll(scheme="http")
            self.assertIsNone(m.err)
            self.assertEqual(m.scheme, "https")
            m = self.poll(scheme="http", ctx=cluster.client_tls_context({}))
            self.assertEqual(m.err, "tls cert")         # TLS, but not trusted
            self.assertFalse(getattr(m, "scheme_checked", False))

    def test_plain_entry_to_a_plain_agent_stays_http(self):
        plain = start_server(None)
        self.addCleanup(stop_server, plain)
        m = _Member({"kind": "http", "scheme": "http", "host": "localhost",
                     "port": plain.server_address[1], "raw": "x"})
        cluster._poll_http(m, TOKEN, cluster._opener(self.ca_ctx))
        self.assertIsNone(m.err)
        self.assertEqual(m.scheme, "http")

    def test_https_to_a_plain_agent_says_not_tls(self):
        plain = start_server(None)
        self.addCleanup(stop_server, plain)
        m = _Member({"kind": "http", "scheme": "https", "host": "localhost",
                     "port": plain.server_address[1], "raw": "x"})
        cluster._poll_http(m, TOKEN, cluster._opener(self.ca_ctx))
        self.assertEqual(m.err, "not tls")

    def test_a_silent_client_does_not_block_others(self):
        # A connection that never starts its handshake holds only its own
        # thread: the accept loop must not wait on it.
        idle = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(idle.close)
        time.sleep(0.1)
        t0 = time.time()
        m = self.poll()
        self.assertIsNone(m.err)
        self.assertLess(time.time() - t0, 2)

    def test_connection_over_the_cap_is_closed_before_the_handshake(self):
        # #26: the cap applies to TLS connections too, and a refused one
        # costs no handshake; the slot frees when the holder goes away.
        self.httpd.max_per_client = 1
        idle = socket.create_connection(("127.0.0.1", self.port))
        deadline = time.time() + 3
        while self.httpd.open_connections() < 1 and time.time() < deadline:
            time.sleep(0.01)
        self.assertIsNotNone(self.poll().err)
        idle.close()
        deadline = time.time() + 3
        while self.httpd.open_connections() and time.time() < deadline:
            time.sleep(0.01)
        self.assertIsNone(self.poll().err)

    def test_handler_has_a_timeout(self):
        self.assertEqual(cluster._make_handler(_Cache(), None, False).timeout, cluster.REQUEST_TIMEOUT)

    @unittest.skipUnless(ssl.OPENSSL_VERSION_INFO >= (3, 5), "needs OpenSSL 3.5+ in Python's ssl")
    def test_tls13_negotiates_the_post_quantum_hybrid(self):
        # The README says X25519MLKEM768 is negotiated where OpenSSL has it.
        out = subprocess.run(
            [OPENSSL, "s_client", "-connect", f"127.0.0.1:{self.port}", "-servername", "localhost",
             "-CAfile", self.pki["ca.crt"], "-tls1_3", "-brief"],
            input="", capture_output=True, text=True, timeout=10)
        text = out.stdout + out.stderr
        if "group" not in text.lower():
            self.skipTest("this openssl command does not report the group")
        self.assertRegex(text, r"(?i)group:\s*X25519MLKEM768", text)


@unittest.skipUnless(OPENSSL, "needs the openssl command to make test certificates")
class ReloadTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.pki = make_pki(self.dir.name)
        self.cert = os.path.join(self.dir.name, "live.crt")
        self.key = os.path.join(self.dir.name, "live.key")
        shutil.copy(self.pki["leaf.crt"], self.cert)
        shutil.copy(self.pki["leaf.key"], self.key)
        self.logs = []
        self.tls = cluster.ServerTLS(self.cert, self.key, log=self.logs.append)
        self.t = time.monotonic()

    def bump(self, src_crt, src_key):
        shutil.copy(src_crt, self.cert)
        shutil.copy(src_key, self.key)
        later = time.time() + 5
        os.utime(self.cert, (later, later))
        os.utime(self.key, (later, later))

    def test_unchanged_files_keep_the_context(self):
        ctx = self.tls.context
        self.assertFalse(self.tls.maybe_reload(self.t + cluster.TLS_RELOAD_CHECK + 1))
        self.assertIs(self.tls.context, ctx)

    def test_renewal_loads_after_the_check_interval(self):
        ctx = self.tls.context
        self.bump(self.pki["leaf2.crt"], self.pki["leaf2.key"])
        self.assertFalse(self.tls.maybe_reload(self.t + 1))       # too soon to look
        self.assertTrue(self.tls.maybe_reload(self.t + cluster.TLS_RELOAD_CHECK + 1))
        self.assertIsNot(self.tls.context, ctx)
        self.assertIn("renewed", self.logs[-1])

    def test_mismatched_pair_keeps_the_old_context(self):
        ctx = self.tls.context
        self.bump(self.pki["leaf2.crt"], self.pki["leaf.key"])    # half-written renewal
        self.assertFalse(self.tls.maybe_reload(self.t + cluster.TLS_RELOAD_CHECK + 1))
        self.assertIs(self.tls.context, ctx)
        self.assertIn("kept", self.logs[-1])
        # The finished renewal still loads on the next look.
        self.bump(self.pki["leaf2.crt"], self.pki["leaf2.key"])
        self.assertTrue(self.tls.maybe_reload(self.t + 2 * cluster.TLS_RELOAD_CHECK + 2))

    def test_new_connections_get_the_renewed_certificate(self):
        httpd = start_server(self.tls)
        self.addCleanup(stop_server, httpd)
        port = httpd.server_address[1]

        def serial():
            ctx = cluster.client_tls_context({"SPARK_SMI_TLS_CA_FILE": self.pki["ca.crt"]})
            with socket.create_connection(("127.0.0.1", port)) as raw:
                with ctx.wrap_socket(raw, server_hostname="localhost") as s:
                    return s.getpeercert()["serialNumber"]

        first = serial()
        self.bump(self.pki["leaf2.crt"], self.pki["leaf2.key"])
        self.tls.maybe_reload(self.t + cluster.TLS_RELOAD_CHECK + 1)
        self.assertNotEqual(serial(), first)


class NoRedirectTest(unittest.TestCase):
    def test_redirect_is_an_error_and_the_token_stays_home(self):
        seen = []

        class Target(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("X-Spark-Token"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

        target = start_server(handler=Target)
        self.addCleanup(stop_server, target)
        where = f"http://127.0.0.1:{target.server_address[1]}/sample"

        class Redirect(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", where)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        hop = start_server(handler=Redirect)
        self.addCleanup(stop_server, hop)
        m = _Member({"kind": "http", "scheme": "http", "host": "127.0.0.1",
                     "port": hop.server_address[1], "raw": "x"})
        cluster._poll_http(m, TOKEN, cluster._opener())
        self.assertEqual(m.err, "http 302")
        self.assertEqual(seen, [])


def run_main(argv, env):
    err = io.StringIO()
    code = None
    with mock.patch.object(sys, "argv", ["spark-smi", *argv]), mock.patch.dict(os.environ, env, clear=True), \
            redirect_stderr(err):
        try:
            app.main()
        except SystemExit as e:
            code = e.code
    return code, err.getvalue()


class MainTest(unittest.TestCase):
    BASE = {k: v for k, v in os.environ.items() if not k.startswith("SPARK_SMI_")}

    def test_serve_refuses_half_a_pair(self):
        with mock.patch.object(cluster, "run_server") as srv:
            code, err = run_main(["--serve"], {**self.BASE, "SPARK_SMI_TLS_CERT_FILE": "/x.crt"})
        self.assertEqual(code, 1)
        self.assertIn("SPARK_SMI_TLS_KEY_FILE", err)
        srv.assert_not_called()

    def test_serve_without_tls_still_serves(self):
        with mock.patch.object(cluster, "run_server") as srv:
            code, _ = run_main(["--serve"], self.BASE)
        self.assertIn(code, (0, None))
        self.assertIsNone(srv.call_args.kwargs["tls"])

    def test_cluster_refuses_an_unreadable_ca(self):
        with mock.patch.object(cluster, "ClusterAggregator") as agg:
            code, err = run_main(["--cluster", "https://node-1"],
                                 {**self.BASE, "SPARK_SMI_TLS_CA_FILE": "/nonexistent/ca.crt"})
        self.assertEqual(code, 1)
        self.assertIn("SPARK_SMI_TLS_CA_FILE", err)
        agg.assert_not_called()

    def test_clear_text_warning_with_a_token(self):
        httpd = mock.MagicMock()
        httpd.serve_forever.side_effect = KeyboardInterrupt
        state = mock.MagicMock()
        err = io.StringIO()
        with mock.patch.object(cluster, "_Server", return_value=httpd), redirect_stderr(err):
            cluster.run_server(state, port=0, token="t")
        self.assertIn("clear text", err.getvalue())
        err = io.StringIO()
        with mock.patch.object(cluster, "_Server", return_value=httpd), redirect_stderr(err):
            cluster.run_server(state, port=0, token="t", tls=object())
        self.assertNotIn("clear text", err.getvalue())
        self.assertIn("[https]", err.getvalue())


if __name__ == "__main__":
    unittest.main()
