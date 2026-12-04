"""--serve caps its open connections, in all and per client address (issue #26)."""
import http.client
import io
import json
import os
import socket
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spark_smi import cluster  # noqa: E402


class _Cache:
    def get(self):
        return json.dumps({"node": "node-1", "ok": 1}).encode()

    def metrics(self):
        return b"# nothing\n"


def _wait(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


class ServeLimitTest(unittest.TestCase):
    def setUp(self):
        self.httpd = cluster._Server(("127.0.0.1", 0), cluster._make_handler(_Cache(), None, False))
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def idle(self, n, source="127.0.0.1"):
        """n connections that never send a request; waits until the server holds them."""
        before = self.httpd.open_connections()
        socks = []
        for _ in range(n):
            s = socket.create_connection(("127.0.0.1", self.port), source_address=(source, 0))
            self.addCleanup(s.close)
            socks.append(s)
        self.assertTrue(_wait(lambda: self.httpd.open_connections() == before + n))
        return socks

    def closed_at_once(self, source="127.0.0.1"):
        s = socket.create_connection(("127.0.0.1", self.port), source_address=(source, 0))
        self.addCleanup(s.close)
        s.settimeout(2)
        try:
            return s.recv(1) == b""
        except ConnectionResetError:
            return True
        except socket.timeout:
            return False

    def get_sample(self, source="127.0.0.1"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2,
                                       source_address=(source, 0))
        try:
            c.request("GET", "/sample")
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def test_defaults(self):
        self.assertEqual(self.httpd.max_connections, cluster.MAX_CONNECTIONS)
        self.assertEqual(self.httpd.max_per_client, cluster.MAX_PER_CLIENT)
        # room for a 16-node cluster's viewers plus Prometheus
        self.assertGreaterEqual(cluster.MAX_CONNECTIONS, 32)
        self.assertLess(cluster.MAX_PER_CLIENT, cluster.MAX_CONNECTIONS)

    def test_per_client_cap_closes_the_extra_connection(self):
        self.httpd.max_per_client = 2
        self.idle(2)
        self.assertTrue(self.closed_at_once())
        self.assertEqual(self.httpd.open_connections(), 2)

    def test_per_client_cap_leaves_other_addresses_served(self):
        try:
            socket.create_connection(("127.0.0.1", self.port), source_address=("127.0.0.2", 0)).close()
        except OSError:
            self.skipTest("cannot send from 127.0.0.2 on this system")
        self.assertTrue(_wait(lambda: self.httpd.open_connections() == 0))
        self.httpd.max_per_client = 2
        self.idle(2)
        status, body = self.get_sample(source="127.0.0.2")
        self.assertEqual((status, body["node"]), (200, "node-1"))

    def test_total_cap_closes_the_extra_connection(self):
        self.httpd.max_connections = 3
        self.idle(3)
        self.assertTrue(self.closed_at_once())

    def test_closed_connections_free_their_slots(self):
        self.httpd.max_per_client = 2
        for s in self.idle(2):
            s.close()
        self.assertTrue(_wait(lambda: self.httpd.open_connections() == 0))
        status, _ = self.get_sample()
        self.assertEqual(status, 200)
        self.assertTrue(_wait(lambda: self.httpd.open_connections() == 0))

    def test_verbose_logs_the_refusal(self):
        self.httpd.verbose = True
        self.httpd.max_per_client = 1
        self.idle(1)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertTrue(self.closed_at_once())
        self.assertIn("127.0.0.1 - refused: too many connections from this address", err.getvalue())

    def test_failed_thread_start_frees_the_slot(self):
        orig = threading.Thread.start

        def boom(self_):
            raise RuntimeError("can't start new thread")
        threading.Thread.start = boom
        try:
            with socket.socket() as s, self.assertRaises(RuntimeError):
                self.httpd.process_request(s, ("192.0.2.1", 1))
        finally:
            threading.Thread.start = orig
        self.assertEqual(self.httpd.open_connections(), 0)


if __name__ == "__main__":
    unittest.main()
