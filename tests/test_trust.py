"""--trust (#32): what is shown, asked and saved, against a real TLS agent
with a self-signed certificate. Uses the openssl command."""
import io
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import test_agentsetup as base
import test_tls
from spark_smi import agentsetup, agenttls, app, cluster, trust  # noqa: E402


class Tty(io.StringIO):
    def isatty(self):
        return True


@unittest.skipUnless(shutil.which("openssl"), "needs the openssl command")
class TrustTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.dir.cleanup)
        cls.good = cls.cert("good", "DNS:localhost,IP:127.0.0.1")
        cls.renewed = cls.cert("renewed", "DNS:localhost,IP:127.0.0.1")
        cls.other_name = cls.cert("other", "DNS:node-9")
        cls.leaf = cls.signed_leaf()

    @classmethod
    def cert(cls, name, san):
        """A self-signed certificate and key in one file."""
        path = os.path.join(cls.dir.name, name)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                        "-days", "30", "-subj", f"/CN={name}", "-addext", "subjectAltName=" + san,
                        "-keyout", path + ".key", "-out", path + ".crt"], check=True, capture_output=True)
        return cls.join(path)

    @classmethod
    def join(cls, path):
        with open(path + ".pem", "w") as out:
            for ext in (".key", ".crt"):
                with open(path + ext) as f:
                    out.write(f.read())
        return path + ".pem"

    @classmethod
    def signed_leaf(cls):
        """A certificate from a CA the viewer never sees."""
        d = os.path.join(cls.dir.name, "pki")
        os.mkdir(d)
        pki = test_tls.make_pki(d)
        path = os.path.join(d, "both")
        shutil.copy(pki["leaf.key"], path + ".key")
        shutil.copy(pki["leaf.crt"], path + ".crt")
        return cls.join(path)

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        p = mock.patch.dict(os.environ, {"HOME": self.home.name, "PATH": os.environ["PATH"]}, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.kept = cluster.default_trusted_file()

    def agent(self, pem, port=0):
        tls = cluster.read_tls({"SPARK_SMI_TLS_CERT_FILE": pem, "SPARK_SMI_TLS_KEY_FILE": pem}) if pem else None
        httpd = test_tls.start_server(tls)
        self.addCleanup(test_tls.stop_server, httpd)
        return httpd.server_address[1]

    def go(self, *argv, answer=None):
        """spark-smi ARGV; `answer` is typed at a terminal, None: no terminal."""
        out, err = io.StringIO(), io.StringIO()
        stdin = io.StringIO("") if answer is None else Tty(answer + "\n")
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "argv", ["spark-smi", *argv]), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                app.main()
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def poll(self, port, host="localhost", env=None):
        """One round of the real aggregator, as main() builds it."""
        entry = cluster._parse_entry(f"{host}:{port}")
        ca = cluster.default_ca_file()
        with mock.patch.dict(os.environ, env or {}), mock.patch.object(cluster, "local_hostname", lambda: "viewer"):
            agg = cluster.ClusterAggregator([entry], None, token=test_tls.TOKEN,
                                            tls_context=cluster.client_tls_context(default=ca),
                                            pinned=cluster.pinned_contexts([entry], default=ca))
        self.addCleanup(agg.stop)
        agg.poll_once_sync(budget=10)
        return agg.get_views()[0]["error"]

    def der(self, pem):
        with open(pem) as f:
            text = f.read()
        return ssl.PEM_cert_to_DER_cert(text[text.index("-----BEGIN CERT"):])

    def test_yes_saves_it_and_the_poll_works(self):
        port = self.agent(self.good)
        self.assertEqual(self.poll(port), "tls cert")
        code, out, err = self.go("--trust", f"localhost:{port}", answer="y")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(trust.fingerprint(self.der(self.good)), out)
        self.assertIn("localhost, 127.0.0.1", out)
        self.assertIn("now trusts", out)
        self.assertIsNone(self.poll(port))
        self.assertEqual(os.stat(self.kept).st_mode & 0o777, 0o600)
        self.assertIn("already trusts", self.go("--trust", f"https://localhost:{port}")[1])

    def test_nothing_is_saved_without_a_yes(self):
        port = self.agent(self.good)
        for answer in ("", "n", None):
            code, _, err = self.go("--trust", f"localhost:{port}", answer=answer)
            self.assertEqual(code, 1)
            self.assertTrue(err.startswith("--trust: "), err)
        self.assertFalse(os.path.exists(self.kept))

    def test_fingerprint_stands_in_for_the_question(self):
        port = self.agent(self.good)
        fp = trust.fingerprint(self.der(self.good))
        for bad in ("", "zz", fp[:-3], trust.fingerprint(b"x")):
            self.assertEqual(self.go("--trust", f"localhost:{port}", "--fingerprint", bad)[0], 1)
        self.assertFalse(os.path.exists(self.kept))
        code, _, err = self.go("--trust", f"localhost:{port}", "--fingerprint", "sha256 Fingerprint=" + fp.lower())
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(self.poll(port))

    def test_a_changed_certificate_is_said_and_replaces_the_old(self):
        port = self.agent(self.good)
        self.assertEqual(self.go("--trust", f"localhost:{port}", answer="y")[0], 0)
        trust.keep("node-2", 8817, self.der(self.other_name))
        old = [m for m, _ in cluster.read_trusted()]
        with mock.patch.object(trust, "fetch", lambda *_: self.der(self.renewed)), \
                mock.patch.object(trust, "facts", lambda *_: {}), \
                mock.patch.object(trust, "_viewer_error", mock.Mock(side_effect=["tls cert", None])):
            code, out, _ = self.go("--trust", f"localhost:{port}", answer="y")
        self.assertEqual(code, 0)
        self.assertIn("NOT the one you trusted", out)
        kept = cluster.read_trusted()
        self.assertEqual(sorted(m for m, _ in kept), sorted(old))
        self.assertEqual(self.poll(port), "tls cert")       # the old one is no longer trusted

    def test_a_certificate_from_an_unknown_ca_works_too(self):
        port = self.agent(self.leaf)
        self.assertEqual(self.poll(port), "tls cert")
        code, _, err = self.go("--trust", f"localhost:{port}", answer="y")
        self.assertEqual((code, err), (0, ""))
        self.assertIsNone(self.poll(port))

    def test_the_name_must_still_match(self):
        port = self.agent(self.other_name)
        code, _, err = self.go("--trust", f"localhost:{port}", answer="y")
        self.assertEqual(code, 1)
        self.assertIn("node-9", err)
        self.assertFalse(os.path.exists(self.kept))

    def test_a_trusted_certificate_vouches_for_its_own_node_only(self):
        """openssl marks a self-signed certificate as a CA; its key signs
        one for another node here, with every extension a CA needs."""
        path = os.path.join(self.dir.name, "evil")
        ca = os.path.join(self.dir.name, "anchor")
        run = lambda *a: subprocess.run(["openssl", *a], check=True, capture_output=True)  # noqa: E731
        new = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes"]
        run("req", "-x509", *new, "-days", "30", "-subj", "/CN=anchor", "-addext", "subjectAltName=DNS:node-1",
            "-addext", "keyUsage=critical,keyCertSign,digitalSignature", "-keyout", ca + ".key", "-out", ca + ".crt")
        run("req", *new, "-subj", "/CN=localhost", "-keyout", path + ".key", "-out", path + ".csr")
        with open(path + ".ext", "w") as f:
            f.write("subjectAltName=DNS:localhost\nauthorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n"
                    "basicConstraints=critical,CA:FALSE\n")
        run("x509", "-req", "-in", path + ".csr", "-CA", ca + ".crt", "-CAkey", ca + ".key", "-set_serial", "2",
            "-days", "30", "-extfile", path + ".ext", "-out", path + ".crt")
        port = self.agent(self.join(path))
        anchor = self.der(ca + ".crt")
        trust.keep("node-1", port, anchor)
        self.assertEqual(self.poll(port), "tls cert")
        # the forged one is a real threat: kept for localhost, it would pass
        trust.keep("localhost", port, anchor)
        self.assertIsNone(self.poll(port))

    def test_the_ca_variable_does_not_hide_it(self):
        port = self.agent(self.good)
        self.assertEqual(self.go("--trust", f"localhost:{port}", answer="y")[0], 0)
        self.assertIsNone(self.poll(port, env={"SPARK_SMI_TLS_CA_FILE": self.renewed}))

    def test_plain_agent_dead_port_and_bad_names(self):
        port = self.agent(None)
        self.assertIn("does not speak HTTPS", self.go("--trust", f"localhost:{port}", answer="y")[2])
        with test_tls.socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            dead = s.getsockname()[1]
        self.assertIn("no agent on port", self.go("--trust", f"localhost:{dead}", answer="y")[2])
        for bad in ("", "-x", "ssh:node-1", "a b", "node-1:99999"):
            self.assertIn("give the node's name", self.go("--trust", bad)[2])
        self.assertEqual(self.go("--fingerprint", "AA")[0], 1)

    def test_empty_files_count_as_none_and_garbage_stops(self):
        os.makedirs(os.path.dirname(self.kept))
        ca = cluster.default_ca_file()
        for path in (ca, self.kept):
            open(path, "w").close()
        cluster.client_tls_context({}, default=ca)
        self.assertEqual(cluster.pinned_contexts([cluster._parse_entry("node-1")]), {})
        self.assertTrue(agenttls.ensure_ca())               # an empty ca.crt is no CA
        with open(self.kept, "w") as f:
            f.write("junk\n")
        with self.assertRaisesRegex(cluster.TLSError, "Delete that file"):
            cluster.pinned_contexts([])
        with self.assertRaises(cluster.TLSError):
            trust.keep("node-1", 8817, self.der(self.good))

    def test_needed_only_for_an_untrusted_certificate(self):
        self.assertTrue(trust.needed(f"localhost:{self.agent(self.good)}"))
        self.assertFalse(trust.needed(f"localhost:{self.agent(None)}"))
        self.assertFalse(trust.needed("-x"))


class SetupOffer(base.FlowCase):
    def test_setup_names_the_command_when_the_other_node_needs_it(self):
        with mock.patch.object(trust, "needed", lambda host: host == "node-1"):
            code, out, _ = self.go(["--setup-agent", "--token-from", "me@node-1", "-y"], ssh=base.TOKEN)
        self.assertEqual(code, 0)
        self.assertIn("spark-smi --trust node-1\n", out)

    def test_setup_offers_it_at_a_terminal(self):
        with mock.patch.object(trust, "needed", lambda host: True), \
                mock.patch.object(trust, "run", return_value=0) as run, \
                mock.patch.object(sys, "stdin", Tty("")), redirect_stdout(io.StringIO()):
            agentsetup.offer_trust("node-1", False)
        run.assert_called_once_with("node-1")


if __name__ == "__main__":
    unittest.main()
