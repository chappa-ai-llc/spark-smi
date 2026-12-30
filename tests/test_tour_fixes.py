"""Faults found by looking at every page on real machines (#37)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from spark_smi import app, pages, panels, taskpage, term  # noqa: E402

GB = 1000 ** 3


class UnitsTest(unittest.TestCase):
    def test_short_sizes_follow_the_unit_key(self):
        cases = ((pages._short_mem, "121.7G", "130.7G"), (pages._cluster_fmt_capacity, "121.7 GiB", "130.7 GB"),
                 (taskpage._task_mem, "121.7G", "130.7G"), (taskpage._axis_mem, "122G", "131G"))
        for fn, binary, decimal in cases:
            self.assertEqual(fn(130661003264), binary)
            with mock.patch.object(term, "USE_DECIMAL_UNITS", True):
                self.assertEqual(fn(130661003264), decimal)
        with mock.patch.object(term, "USE_DECIMAL_UNITS", True):
            self.assertEqual(pages._cluster_fmt_capacity(8000 * GB), "8.0 TB")
            self.assertEqual(taskpage._task_mem(512e6), "512M")

    def test_memory_row_uses_one_unit(self):
        vm = mock.Mock(total=130661003264, used=18e9, percent=14, cached=0, buffers=0)
        with mock.patch.object(term, "USE_DECIMAL_UNITS", True):
            p = pages._build_memory_panel(0, 0, 80, {"vm": vm}, [], "compact", False)
        self.assertIn("130.7 GB", p.title[1][0])
        self.assertIn("18.0G/130.7G", "".join(s[1] for s in p.rows[0][0]))


class FabricTotalTest(unittest.TestCase):
    def test_management_port_is_left_out(self):
        nics = [{"name": "fab0", "up": True, "speed_mbit": 200000, "rx_bps": 5e9, "tx_bps": 1e9, "hw_label": "X"},
                {"name": "mgmt", "up": True, "speed_mbit": 10000, "rx_bps": 9e8, "tx_bps": 9e8, "hw_label": "Y"}]
        m = pages._cluster_metrics({"cpu": {}, "gpus": [], "nics": nics})
        self.assertEqual((m["fab_rx"], m["fab_tx"]), (5e9, 1e9))
        self.assertEqual(m["rx_sum"], 5.9e9)    # the topology box's NET line: everything
        p = pages._build_cluster_fabric_section(0, 0, 120, [{"name": "a"}], [m], 0, 8, "mid")
        self.assertIn("Σ ▼ 5.0 Gb/s · Σ ▲ 1.0 Gb/s", p.title[1][0])


class FooterTest(unittest.TestCase):
    def test_cluster_pages_are_offered_when_they_open(self):
        for has_cluster, has_perf, want in ((False, False, "1 2 5 page"), (True, False, "1 2 3 5 page"),
                                            (True, True, "1-5 page")):
            p = panels.Panel(0, 0, 80, kind="plain")
            p.rows.append(([(" q quit · 1 2 5 page · ? help", 6)], [("v5", 6)]))
            pages.name_open_pages([p], has_cluster, has_perf)
            self.assertEqual(p.rows[0][0][0], (f" q quit · {want} · ? help", 6))
            self.assertEqual(p.rows[0][1], [("v5", 6)])


class TinyTerminalTest(unittest.TestCase):
    def test_says_why_it_is_empty(self):
        for w, h in ((20, 5), (39, 30), (100, 7)):
            scr = mock.Mock()
            scr.getmaxyx.return_value = (h, w)
            app.render_dashboard(scr, {6: 0}, mock.Mock())
            y, x, text = scr.addstr.call_args[0][:3]
            self.assertTrue(text.startswith("needs 40x8"))
            self.assertLess(len(text), w)


if __name__ == "__main__":
    unittest.main()
