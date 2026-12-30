"""Links without a speed (#46), slow cluster members (#47), and devices
without a PCIe link (#48)."""
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spark_smi import cluster, collectors, pages, term  # noqa: E402
from spark_smi import panels  # noqa: E402

NC = collectors.NetCollector


def text(panel, width):
    v = term.VirtualCurses(size=(width, panel.total_height + 1))
    panels.render(v, [panel], {i: i for i in term.PALETTE_256})
    return v.render()


class Net(unittest.TestCase):
    def nics(self, up, speed):
        nc = NC.__new__(NC)
        nc.interfaces = ["wlan0"]
        nc.groups = [{"members": ["wlan0"], "port": None}]
        nc.port_readers, nc.prev_port, nc._unit = {}, {}, {"wlan0": "wlan0"}
        nc.prev_bytes, nc.prev_time = {"wlan0": (None, (0, 0))}, time.time() - 1
        with mock.patch.object(nc, "_read_byte_counters", return_value=(None, (1_000_000, 500_000))), \
                mock.patch.object(nc, "_carrier_up", return_value=up), \
                mock.patch.object(nc, "_nic_hw_label", return_value="Wi-Fi"), \
                mock.patch.object(nc, "get_interface_speed", return_value=speed):
            return nc.sample()

    def test_up_without_a_speed_shows_its_traffic(self):
        n = self.nics(True, 0)[0]
        self.assertTrue(n["up"])
        self.assertGreater(n["rx_bps"], 1e6)
        self.assertIsNone(n["rx_pct"])
        for tier, w in (("compact", 80), ("wide", 130)):
            out = text(pages._build_network_panel(0, 0, w, [n], False, tier, has_rdma=False), w)
            self.assertIn("▼", out)
            self.assertNotIn("down", out)
            self.assertNotIn("%", out)

    def test_no_carrier_is_still_down(self):
        self.assertFalse(self.nics(False, 1000)[0]["up"])
        self.assertFalse(self.nics(False, 0)[0]["up"])

    def test_speed_labels(self):
        self.assertEqual([NC._fmt_speed(m) for m in (100, 1000, 2500, 200000)], ["100M", "1G", "2.5G", "200G"])

    def test_a_container_lists_its_virtual_interface(self):
        nc = NC.__new__(NC)
        nc.virtual = False
        with mock.patch.object(collectors.os.path, "isdir", return_value=True), \
                mock.patch.object(collectors.os, "listdir", return_value=["eth0", "lo"]), \
                mock.patch.object(collectors.os.path, "exists", return_value=False), \
                mock.patch.object(collectors.psutil, "net_if_stats", return_value={"lo": 1, "eth0": 1, "docker0": 1}):
            self.assertEqual(nc._detect_interfaces(), ["eth0"])
        self.assertTrue(nc.virtual)


class Pcie(unittest.TestCase):
    def sample(self, files):
        c = collectors.PcieCollector.__new__(collectors.PcieCollector)
        c.devices = [{"addr": "0000:01:00.0", "class_label": "network", "name": "x", "parent_dir": None}]
        with mock.patch.object(collectors, "_read_text", side_effect=lambda p: files.get(os.path.basename(p))):
            return c.sample()

    def test_no_link_no_row(self):
        self.assertEqual(self.sample({}), [])
        self.assertEqual(self.sample({"current_link_speed": "Unknown", "current_link_width": "0"}), [])

    def test_unread_link_is_not_ok(self):
        row = self.sample({"max_link_speed": "16.0 GT/s PCIe", "max_link_width": "4"})[0]
        self.assertEqual(pages._pcie_status_cell(row, {})[0], "not reported")


class Titles(unittest.TestCase):
    def test_no_word_twice(self):
        self.assertEqual(pages.cpu_summary([{"label": "CPU Cores", "cores": [0, 1]}]), "Cores ×2")
        self.assertEqual(pages.cpu_summary([{"label": "X925", "cores": [0]}]), "X925 ×1")
        self.assertEqual(pages._nic_panel_title([], [], {}), "")


class SlowMember(unittest.TestCase):
    def setUp(self):
        self.hits = hits = []

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/sample":
                    hits.append(1)
                    time.sleep(1.0)
                body = json.dumps({"node": "slow"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        with mock.patch.object(cluster, "is_this_machine", return_value=False):
            self.agg = cluster.ClusterAggregator(
                [{"kind": "http", "host": "127.0.0.1", "port": self.srv.server_port}], None, rate=0.1)

    def test_a_slow_sample_arrives_and_is_not_stale(self):
        with mock.patch.object(cluster, "CONNECT_TIMEOUT", 0.5):   # the answer may take longer than this
            self.agg.poll_once_sync()
        v = self.agg.get_views()[0]
        self.assertIsNone(v["error"])
        self.assertEqual(v["name"], "slow")
        time.sleep(0.5)   # past 3 refreshes, within 3 of its own polls
        self.assertFalse(self.agg.get_views()[0]["stale"])

    def test_one_poll_at_a_time(self):
        m = self.agg.members[0]
        first = self.agg._submit(m)
        for _ in range(5):
            self.assertIs(self.agg._submit(m), first)
        first.result(timeout=10)
        self.assertEqual(len(self.hits), 1)
        again = self.agg._submit(m)
        self.assertIsNot(again, first)
        again.result(timeout=10)


if __name__ == "__main__":
    unittest.main()
