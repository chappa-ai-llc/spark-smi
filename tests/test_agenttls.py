"""--setup-agent --tls (#31): the CA, the certificates it signs here and for
another node, and what root and the viewer are given. Uses the real openssl
command; no test runs sudo or ssh, or touches /etc."""
import os
import re
import shlex
import shutil
import ssl
import subprocess
import tempfile
import unittest
from unittest import mock

import test_agentsetup as base
import test_tls
from spark_smi import agentsetup as a, agenttls as t, cluster  # noqa: E402

TOKEN = base.TOKEN


@unittest.skipUnless(shutil.which("openssl"), "needs the openssl command")
class TlsFlow(base.FlowCase):
    """setup --tls on two nodes: node-1 holds the CA, this one asks it."""

    def setUp(self):
        super().setUp()
        self.far = tempfile.TemporaryDirectory()
        self.addCleanup(self.far.cleanup)
        self.conf = os.path.dirname(self.mine)
        self.ssh_input = []
        p = mock.patch.object(cluster, "_local_domains", lambda: ["example.com"])
        p.start()
        self.addCleanup(p.stop)

    def home_of(self, folder):
        return mock.patch.dict(os.environ, {"HOME": folder})

    def make_far(self, token=TOKEN):
        """node-1 as --setup-agent --tls leaves it."""
        with self.home_of(self.far.name):
            self.assertTrue(t.ensure_ca())
            if token:
                t.write_private(cluster.default_token_file(), (token + "\n").encode())

    def far_ssh(self, real, cmd, kw):
        """ssh node-1, as a login shell in that node's home."""
        self.assertEqual(cmd[-2], "node-1")
        self.ssh_input.append(kw["input"])
        env = {**os.environ, "HOME": self.far.name}
        return real(["sh", "-c", cmd[-1]], **{**kw, "env": env, "cwd": self.far.name})

    def serve_and_poll(self, pem, host="localhost"):
        """The PEM root was given, served by a real agent and polled by a
        viewer with this user's default CA. Returns the poll's error."""
        path = os.path.join(self.home.name, "agent.pem")
        with open(path, "wb") as f:
            f.write(pem)
        tls = cluster.read_tls({"SPARK_SMI_TLS_CERT_FILE": path, "SPARK_SMI_TLS_KEY_FILE": path})
        httpd = test_tls.start_server(tls)
        self.addCleanup(test_tls.stop_server, httpd)
        m = test_tls._Member(cluster._parse_entry(f"{host}:{httpd.server_address[1]}"))
        ctx = cluster.client_tls_context({}, default=cluster.default_ca_file())
        cluster._poll_http(m, test_tls.TOKEN, cluster._opener(ctx))
        return m

    def cert_text(self, pem):
        return subprocess.run(["openssl", "x509", "-noout", "-text"], input=pem,
                              capture_output=True, check=True).stdout.decode()

    def test_first_node_makes_a_ca_and_serves_what_its_viewer_trusts(self):
        with mock.patch.object(t.node, "hostname", lambda: "localhost"):
            code, out, err = self.go(["--setup-agent", "--tls", "-y"])
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(self.waited_tls)
        self.assertIn("over HTTPS", out)
        self.assertNotIn("clear text", out)
        self.assertIn("--setup-agent --tls --token-from", out)
        self.assertEqual(self.step(a.WRITE_DROPIN), [a.TLS_DROPIN.encode()])
        pem, = self.step(a.WRITE_PEM)
        for name in ("ca.key", "ca.crt"):
            self.assertEqual(os.stat(os.path.join(self.conf, name)).st_mode & 0o777, 0o600)
        # neither key is an argument or on the screen
        shown = out + " ".join(" ".join(argv) for argv, _ in self.calls)
        self.assertNotIn("PRIVATE KEY", shown)
        m = self.serve_and_poll(pem)
        self.assertIsNone(m.err)
        self.assertEqual(m.ok["node"], "node-1")

    def test_certificate_names_and_uses(self):
        with mock.patch.object(t.node, "hostname", lambda: "node-1"):
            t.ensure_ca()
            text = self.cert_text(t.request()[2])
        for want in ("DNS:node-1,", "DNS:node-1.example.com", "DNS:node-1.local", "CA:FALSE",
                     "TLS Web Server Authentication"):
            self.assertIn(want, text)
        with open(os.path.join(self.conf, "ca.crt"), "rb") as f:
            self.assertIn("CA:TRUE, pathlen:0", self.cert_text(f.read()))

    def test_other_node_gets_token_ca_and_certificate_but_sends_no_key(self):
        self.make_far()
        with mock.patch.object(t.node, "hostname", lambda: "localhost"):
            code, out, err = self.go(["--setup-agent", "--tls", "-y", "--token-from", "node-1"], ssh=self.far_ssh)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.step(a.WRITE_TOKEN), [(TOKEN + "\n").encode()])
        self.assertEqual(self.read_mine(), TOKEN + "\n")
        self.assertNotIn(TOKEN, out)
        self.assertEqual(len(self.ssh_input), 1)          # one ssh, one password
        self.assertIn(b"BEGIN CERTIFICATE REQUEST", self.ssh_input[0])
        self.assertNotIn(b"PRIVATE", self.ssh_input[0])
        self.assertFalse(os.path.exists(os.path.join(self.conf, "ca.key")))
        pem, = self.step(a.WRITE_PEM)
        self.assertIsNone(self.serve_and_poll(pem).err)

    def test_wrong_name_and_unknown_ca_are_refused(self):
        with mock.patch.object(t.node, "hostname", lambda: "node-9"), \
                mock.patch.object(t.psutil, "net_if_addrs", dict):
            t.ensure_ca()
            pem = t.request()[2]
        self.assertEqual(self.serve_and_poll(pem).err, "tls name")
        for name in ("ca.key", "ca.crt"):
            os.unlink(os.path.join(self.conf, name))
        t.ensure_ca()
        self.assertEqual(self.serve_and_poll(pem).err, "tls cert")

    def test_refusals_change_nothing_as_root(self):
        far = {"ssh": self.far_ssh}
        code, _, err = self.go(["--setup-agent", "--tls", "-y", "--token-from", "node-1"], **far)
        self.assertEqual(code, 1)
        self.assertIn("does not hold the CA's key", err)
        self.make_far(token=None)
        code, _, err = self.go(["--setup-agent", "--tls", "-y", "--token-from", "node-1"], **far)
        self.assertEqual(code, 1)
        self.assertIn("holds no token", err)
        t.write_private(os.path.join(self.conf, "ca.crt"), b"someone's\n")
        code, _, err = self.go(["--setup-agent", "--tls", "-y"])
        self.assertEqual(code, 1)
        self.assertIn("add --token-from", err)
        with mock.patch.object(a, "_hand_tls", lambda: "/etc/x/tls.conf"):
            code, _, err = self.go(["--setup-agent", "--tls", "-y"])
        self.assertEqual(code, 1)
        self.assertIn("set up by hand in /etc/x/tls.conf", err)
        self.assertEqual(self.calls, [])

    def test_rerun_keeps_the_ca_and_renews(self):
        self.assertEqual(self.go(["--setup-agent", "--tls", "-y"])[0], 0)
        with open(os.path.join(self.conf, "ca.crt")) as f:
            first = f.read()
        os.makedirs(self.dropins)
        with open(os.path.join(self.dropins, a.TLS_DROPIN_NAME), "w") as f:
            f.write(a.TLS_DROPIN)
        self.assertEqual(self.go(["--setup-agent", "-y"])[0], 0)     # no --tls: an upgrade
        pems = self.step(a.WRITE_PEM)
        self.assertEqual(len(pems), 2)
        self.assertNotEqual(*pems)
        with open(os.path.join(self.conf, "ca.crt")) as f:
            self.assertEqual(f.read(), first)
        # without the CA's key here, a plain re-run leaves the certificate be
        os.unlink(os.path.join(self.conf, "ca.key"))
        code, out, _ = self.go(["--setup-agent", "-y"])
        self.assertEqual((code, len(self.step(a.WRITE_PEM))), (0, 2))
        self.assertNotIn("clear text", out)
        self.assertIn("not renewed", out)
        self.assertIn("--setup-agent --tls --token-from <the first node>\n", out)
        # copying only the token from a node without the CA still works
        code, out, err = self.go(["--setup-agent", "-y", "--token-from", "node-2"], ssh=TOKEN + "\n")
        self.assertEqual((code, err, len(self.step(a.WRITE_PEM))), (0, "", 2))

    def test_a_python_without_memfd_is_told_so(self):
        with mock.patch.object(t.os, "memfd_create", create=True):
            del t.os.memfd_create
            code, _, err = self.go(["--setup-agent", "--tls", "-y"])
        self.assertEqual(code, 1)
        self.assertIn("/usr/bin/python3", err)
        self.assertEqual((self.calls, os.path.exists(self.conf)), ([], False))

    def test_another_nodes_ca_never_destroys_this_ones(self):
        t.ensure_ca()
        with open(os.path.join(self.conf, "ca.key")) as f:
            key = f.read()
        self.make_far()
        code, out, _ = self.go(["--setup-agent", "--tls", "-y", "--token-from", "node-1"], ssh=self.far_ssh)
        self.assertEqual(code, 0)
        self.assertIn("own CA is set aside", out)
        with open(os.path.join(self.conf, "ca.key.old")) as f:
            self.assertEqual(f.read(), key)
        self.assertFalse(t.has_ca())

    def old_viewer_file(self, san="DNS:localhost,DNS:node-9,IP:192.0.2.9"):
        """ca.crt as hand setup left it before --trust: node-9's own
        self-signed certificate. Returns key + certificate."""
        key, crt = (os.path.join(self.home.name, n) for n in ("n9.key", "n9.crt"))
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                        "-days", "30", "-subj", "/CN=node-9", "-keyout", key, "-out", crt]
                       + (["-addext", "subjectAltName=" + san] if san else []), check=True, capture_output=True)
        with open(crt, "rb") as c, open(key, "rb") as k:
            cert, private = c.read(), k.read()
        t.write_private(cluster.default_ca_file(), cert)
        return private + cert

    def test_a_node_certificate_in_ca_crt_moves_and_stays_trusted(self):
        for far in (False, True):       # as the first node, and with --token-from
            with self.subTest(token_from=far):
                pem = self.old_viewer_file().decode()
                args = ["--setup-agent", "--tls", "-y"]
                if far:
                    os.unlink(cluster.default_trusted_file())
                    os.unlink(os.path.join(self.conf, "ca.key"))
                    self.make_far()
                    args += ["--token-from", "node-1"]
                code, out, err = self.go(args, ssh=self.far_ssh)
                self.assertEqual(code, 0, err)
                self.assertIn("still trusted", out)
                kept = dict(cluster.read_trusted())
                self.assertEqual(sorted(kept), ["192.0.2.9:8817", "localhost:8817", "node-9:8817"])
                self.assertIn(kept["node-9:8817"], pem)
                self.assertTrue(os.path.exists(cluster.default_ca_file() + ".old"))
                self.assertEqual(t.has_ca(), not far)
                with open(cluster.default_ca_file()) as f:
                    self.assertNotIn(kept["node-9:8817"], f.read())

    def test_a_trust_already_kept_is_not_replaced(self):
        self.old_viewer_file()
        t.write_private(cluster.default_trusted_file(),
                        b"# node-9:8817\n-----BEGIN CERTIFICATE-----\nnewer\n-----END CERTIFICATE-----\n")
        self.assertIn("node", t.move_node_certs())
        self.assertIn("newer", dict(cluster.read_trusted())["node-9:8817"])
        self.assertIsNone(t.move_node_certs())

    def test_a_hand_made_ca_is_left_alone(self):
        self.old_viewer_file(san=None)
        self.assertEqual(t.node_certs(), [])
        code, _, err = self.go(["--setup-agent", "--tls", "-y"])
        self.assertNotEqual(code, 0)
        self.assertIn("move it away", err)
        self.assertFalse(os.path.exists(cluster.default_trusted_file()))
        self.assertTrue(os.path.exists(cluster.default_ca_file()))

    def test_remove_takes_the_key_and_dropin(self):
        os.makedirs(self.dropins)
        open(os.path.join(self.dropins, a.TLS_DROPIN_NAME), "w").close()
        self.assertEqual(self.go(["--remove-agent", "-y"], kind="package")[0], 0)
        self.assertIn((["rm", "-rf", f"{self.dropins}/{a.TLS_DROPIN_NAME}", a.AGENT_PEM], None), self.calls)
        self.assertEqual(self.systemctl(), ["disable", "daemon-reload"])


class Pieces(unittest.TestCase):
    def test_root_steps_on_a_scratch_folder(self):
        with tempfile.TemporaryDirectory() as d:
            sh = base.ShellSteps().sh
            os.makedirs(d + "/etc/systemd/system")
            sh(a.WRITE_PEM, d, b"pem\n")
            sh(a.WRITE_DROPIN, d, a.TLS_DROPIN.encode())
            self.assertEqual(os.stat(d + a.AGENT_PEM).st_mode & 0o777, 0o600)
            self.assertEqual(os.listdir(d + a.DROPIN_DIR), [a.TLS_DROPIN_NAME])
            folder = d + a.DROPIN_DIR
            with mock.patch.object(a, "DROPIN_DIR", folder):
                self.assertTrue(a._tls_on())
                self.assertEqual((a._dropins(), a._hand_tls()), ([], None))
                hand = folder + "/tls.conf"
                with open(hand, "w") as f:
                    f.write("[Service]\nEnvironment=SPARK_SMI_TLS_CERT_FILE=%d/tls.crt\n")
                self.assertEqual(a._hand_tls(), hand)

    def test_remote_command_is_one_quoted_line(self):
        self.assertNotIn("\n", t.REMOTE_SIGN)
        self.assertEqual(shlex.split(t.REMOTE_SIGN)[:2], ["sh", "-c"])

    def test_expired_is_named(self):
        e = ssl.SSLCertVerificationError(1, "certificate verify failed: certificate has expired")
        self.assertEqual(cluster._short_error(e), "tls expired")
        self.assertIn("expired", cluster.fix_hint("tls expired", {"kind": "http", "port": 8817}))

    def test_unreadable_default_ca_fails_closed(self):
        with tempfile.NamedTemporaryFile() as f:
            f.write(b"not a certificate\n")
            f.flush()
            with self.assertRaisesRegex(cluster.TLSError, re.escape(f.name)):
                cluster.client_tls_context({}, default=f.name)

    def test_setup_checks_https_as_a_viewer_would(self):
        with mock.patch.object(a, "_active", lambda: True), mock.patch.object(a.time, "sleep"), \
                mock.patch.object(a, "_port_open", lambda: True), \
                mock.patch.object(a, "_tls_answers", lambda: False):
            self.assertTrue(a.wait_answer(1))
            self.assertFalse(a.wait_answer(0.05, tls=True))


if __name__ == "__main__":
    unittest.main()
