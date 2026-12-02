"""Page 2's big-screen layout (#14) and the history State keeps for it."""
import os
import sys
import unittest
from collections import deque
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spark_smi import advpage, app, panels, term  # noqa: E402

G = 1024 ** 3
N = 300


def _sample(n_gpus=2, n_pf=4, n_temp=27, spbm=True, long=True, polls=N):
    gpus = [{"id": "0", "name": "NVIDIA GeForce RTX 3090", "util": 98, "temp": 63, "pwr_str": "348 W",
             "power_limit_mw": 350000, "clk_sm": 1650, "clk_sm_max": 2100, "clk_mem": 9501, "fan": "68%",
             "pcie_gen_cur": 4, "pcie_width_cur": 4, "pcie_gen_max": 4, "pcie_width_max": 4,
             "pcie_rx_kbs": 70000, "pcie_tx_kbs": 3000, "temp_slowdown": 95, "temp_shutdown": 98,
             "throttle": {}, "persistence": "on", "compute_mode": "default", "ecc": "n/a", "vbios": "x",
             "procs": [{"pid": 1, "name": "llama-server", "mem": 23 * G}]},
            {"id": "1", "name": "NVIDIA GB10 (Unified)", "util": 96, "temp": 48, "pwr_str": "13 W",
             "clk_sm": 2400, "clk_sm_max": 3003, "persistence": "on", "procs": []}][:n_gpus]
    caps = [{"fan": True, "power_draw": True, "power_limit": True, "mem_local": True, "pcie": True, "clocks": True},
            {"fan": False, "power_draw": True, "power_limit": False, "mem_local": False, "pcie": False,
             "clocks": True}][:n_gpus]
    pfs = [{"port": f"p{i // 2}", "rdma_dev": f"rocep{i}", "netdev": f"enp{i}np0", "up": True, "speed_str": "200G",
            "speed_mbit": 200000, "rx_bps": 5e9 * i, "tx_bps": 3e9 * i, "cnp_sent": 0, "cnp_handled": 0,
            "ecn_marked": i, "discard": 0} for i in range(n_pf)]
    thermal = [{"label": f"sensor_{i}", "temp_c": 30.0 + i, "kind": "hwmon", "hwname": "spbm"} for i in range(n_temp)]
    rails = ([{"label": "dc_input", "watts": 60.0}, {"label": "soc_pkg", "watts": 33.0},
              {"label": "pl1", "watts": 33.0, "cap_w": 140}, {"label": "syspl1", "watts": 56.0, "cap_w": 231}]
             if spbm else [])
    s = {"gpus": gpus, "caps": {"gpu": caps, "thermal": {"spbm": spbm}, "has_nvml": True},
         "mem": {"vm": SimpleNamespace(total=128 * G, used=60 * G, percent=47.0), "gpu_alloc": 30 * G,
                 "swap": SimpleNamespace(total=64 * G, used=1 * G)},
         "nics": [{"name": "p0", "hw_label": "ConnectX-7", "pf_count": 2}, {"name": "p1", "hw_label": "ConnectX-7",
                                                                            "pf_count": 2}][:max(1, n_pf // 2)],
         "nic_pf": pfs, "nic_fw": {}, "thermal": thermal, "power_rails": rails, "smart": None,
         "pcie_links": [], "driver": "580", "cuda": "13.0", "rate": 1.0, "long": None}
    if long:
        ramp = [float(i % 60) for i in range(polls)]
        s["long"] = {
            "gpu_pwr": {"0": [300.0 + r for r in ramp], "1": [10.0 + r / 10 for r in ramp]},
            "rail": {"dc_input": [50.0 + r for r in ramp]},
            "temp": {f"spbm:sensor_{i}": [30.0 + i + r / 10 for r in ramp] for i in range(n_temp)},
            "adv": {"gpu": {"0": {"clk": [1600.0 + r for r in ramp], "temp": [60.0 + r / 20 for r in ramp],
                                  "pcie_rx": [7e7 + r * 1e6 for r in ramp], "pcie_tx": [3e6] * polls},
                            "1": {"clk": [2400.0] * polls, "temp": [48.0] * polls}},
                    "pf": {p["netdev"]: {"rx": [p["rx_bps"]] * polls, "tx": [p["tx_bps"]] * polls,
                                         "cong": [float(i)] * polls} for i, p in enumerate(pfs)}},
        }
    return s


def _text(built, w, h):
    vc = term.VirtualCurses(size=(w, h))
    panels.render(vc, built, {i: i for i in range(16)})
    return ["".join(c for c, _ in row) for row in vc.grid]


def _row_end(segs):
    """The content column a row's segments reach (col None flows on)."""
    x = 0
    for col, text, _ in segs:
        x = (col if col is not None else x) + len(text)
    return x


class AdvPageTest(unittest.TestCase):
    def setUp(self):
        self._style = term.BAR_STYLE
        term.BAR_STYLE = "eighths"

    def tearDown(self):
        term.BAR_STYLE = self._style

    def _assert_fills(self, built, w, h):
        self.assertIsNotNone(built)
        footer = built[-1]
        self.assertEqual(footer.y, h - 1)
        for p in built[1:-1]:
            self.assertLessEqual(p.y + p.total_height, h - 2, p.title)      # bottom border above the footer
            self.assertLessEqual(p.x + p.w, w)
        bottoms = [p.y + p.total_height for p in built[1:-1]]
        self.assertEqual(max(bottoms), h - 2)       # nothing left blank under the last panels

    def test_fills_the_terminal(self):
        for w, h, layout in ((240, 67, "large"), (380, 75, "xl"), (420, 110, "xl"), (300, 60, "xl")):
            built = advpage.build_page2_large(_sample(), w, h, 0, layout)
            self._assert_fills(built, w, h)

    def test_columns_end_together(self):
        built = advpage.build_page2_large(_sample(), 380, 75, 0, "xl")
        gpu_cols = [p for p in built if any("GPU " in t for t, _ in p.title)]
        self.assertEqual(len(gpu_cols), 2)
        self.assertEqual(len({p.total_height for p in gpu_cols}), 1)

    def test_rows_never_overflow_their_panel(self):
        for w, h in ((380, 75), (240, 67), (300, 60)):
            built = advpage.build_page2_large(_sample(), w, h, 0, "xl" if w >= 300 else "large")
            for p in built[1:-1]:
                for segs, right in p.rows:
                    end = _row_end(segs) + sum(len(t) for t, _ in right)
                    self.assertLessEqual(end, p.w - 2, (p.title, segs[:2]))

    def test_charts(self):
        text = "\n".join(_text(advpage.build_page2_large(_sample(), 380, 75, 0, "xl"), 380, 75))
        for word in ("SM CLOCK", "POWER", "TEMP", "PCIE", "PORTS", "CONGESTION", "THERMALS", "DC_INPUT"):
            self.assertIn(word, text)

    def test_falls_back_to_normal_page(self):
        self.assertIsNone(advpage.build_page2_large(_sample(long=False), 380, 75, 0, "xl"))   # remote drilldown
        self.assertIsNone(advpage.build_page2_large(_sample(n_gpus=0, n_pf=0, n_temp=0), 380, 75))
        self.assertIsNone(advpage.build_page2_large(_sample(), 200, 30))                       # nothing fits
        term.BAR_STYLE = "ascii"
        self.assertIsNone(advpage.build_page2_large(_sample(), 380, 75, 0, "xl"))

    def test_without_spbm_or_nics(self):
        built = advpage.build_page2_large(_sample(spbm=False, n_pf=0), 380, 75, 0, "xl")
        self._assert_fills(built, 380, 75)
        self.assertFalse(any((p.title or [("", 0)])[0][0] == "PORTS" for p in built))

    def test_knob_selection_shows(self):
        ctx = {"registry": [], "selected_gpu": 1, "focus_id": None, "pending": None, "confirming": False}
        built = advpage.build_page2_large(_sample(), 380, 75, 0, "xl", knob_ui=ctx)
        titles = ["".join(t for t, _ in p.title) for p in built]
        self.assertTrue(any(t.startswith("> GPU 1") for t in titles))

    def test_cells_are_exact_width(self):
        for w in (44, 72, 101):
            cell = advpage.area_cell([("A ", 6)], [("peak 9", 3)], list(range(100)), 100, {0: "100%", 3: "0"}, w, 4, 300)
            self.assertEqual({sum(len(t) for t, _ in row) for row in cell}, {w})
            self.assertEqual(len(cell), advpage.cell_rows(4))
            m = advpage.mirror_cell([("B", 6)], [], [1e9] * 50, [2e9] * 50, 1e8, w, 4, 300)
            self.assertEqual({sum(len(t) for t, _ in row) for row in m}, {w})
            self.assertEqual(len(m), advpage.cell_rows(4, True))

    def test_axis_labels_fit(self):
        for v in (0, 5e3, 7.5e7, 1.2e9, 24e9, 512e6):
            self.assertLessEqual(len(advpage._axis_bytes(v)), 4)

    def test_heat_columns(self):
        self.assertEqual(advpage.heat_cols(27, 200, 30), 1)
        self.assertEqual(advpage.heat_cols(27, 200, 14), 2)
        self.assertEqual(advpage.heat_cols(27, 60, 14), 0)      # one column only, too tall


class AdvHistoryTest(unittest.TestCase):
    def _state(self):
        st = SimpleNamespace(adv_hist={})
        st._push = lambda store, key, value: app.State._push(st, store, key, value)
        return st

    def test_series(self):
        st = self._state()
        gpus = [{"id": "0", "clk_sm": 1500, "temp": 60, "pcie_rx_kbs": 100, "pcie_tx_kbs": 50},
                {"id": "1", "clk_sm": "N/A", "temp": "N/A"}]
        pfs = [{"netdev": "enp1", "rx_bps": 1e9, "tx_bps": 2e9, "cnp_sent": 1, "cnp_handled": 2, "ecn_marked": 3},
               {"netdev": "enp2", "rx_bps": 0, "tx_bps": 0, "cnp_sent": None, "cnp_handled": None,
                "ecn_marked": None}]
        out = app.State._adv_history(st, gpus, pfs)
        out = app.State._adv_history(st, gpus, pfs)
        self.assertEqual(out["gpu"]["0"]["clk"], [1500.0, 1500.0])
        self.assertEqual(out["gpu"]["0"]["pcie_rx"], [102400.0] * 2)
        self.assertEqual(out["gpu"]["1"], {})                    # N/A starts no series
        self.assertEqual(out["pf"]["enp1"]["cong"], [6.0, 6.0])
        self.assertNotIn("cong", out["pf"]["enp2"])
        self.assertEqual(len(st.adv_hist[("gpu", "0", "clk")]), 2)
        self.assertIsInstance(st.adv_hist[("gpu", "0", "clk")], deque)


if __name__ == "__main__":
    unittest.main()


class NormalPage2FitTest(unittest.TestCase):
    """The normal page 2 fits the height it is given (#17)."""

    def setUp(self):
        self._style = term.BAR_STYLE
        term.BAR_STYLE = "eighths"

    def tearDown(self):
        term.BAR_STYLE = self._style

    def _page(self, w, h, sample=None):
        from spark_smi import pages
        tier = pages.tier_for_width(w)
        cw = pages.content_width(tier, w)
        built = pages.build_page2(sample or _sample(long=False), tier, cw, 0, height=h)
        return built, "\n".join(_text(built, cw, h + 40))

    def _assert_fits(self, built, h):
        footer = built[-1]
        self.assertLessEqual(footer.y + len(footer.rows), h)
        for p in built:
            self.assertLess(p.y, footer.y + 1)

    def test_issue_case_fits_with_every_sensor(self):
        built, text = self._page(200, 45)
        self._assert_fits(built, 45)
        self.assertEqual(sum(f"sensor_{i} " in text for i in range(27)), 27)
        self.assertNotIn("more sensors", text)

    def test_short_terminal_says_what_is_hidden(self):
        built, text = self._page(100, 36)
        self._assert_fits(built, 36)
        shown = sum(f"sensor_{i} " in text for i in range(27))
        self.assertIn(f"+{27 - shown} more sensors", text)

    def test_tall_terminal_keeps_one_sensor_per_row(self):
        built, text = self._page(200, 70)
        th = next(p for p in built if p.title and p.title[0][0] == "THERMALS")
        self.assertEqual(len(th.rows), 27)

    def test_no_height_keeps_default(self):
        from spark_smi import pages
        built = pages.build_page2(_sample(long=False), "wide", 160, 0)
        th = next(p for p in built if p.title and p.title[0][0] == "THERMALS")
        self.assertEqual(len(th.rows), 27)

    def test_zone_duplicates_go_before_bars(self):
        s = _sample(long=False)
        s["thermal"] = s["thermal"] + [{"label": f"Zone-{c}", "temp_c": 40.0, "kind": "thermal"} for c in "ABCDEFG"]
        built, text = self._page(200, 45, s)
        self._assert_fits(built, 45)
        self.assertNotIn("Zone-A", text)
        self.assertIn("▕", text.split("THERMALS")[1].split("POWER RAILS")[0])
        built, text = self._page(200, 60, s)
        self.assertIn("Zone-A", text)

    def test_every_height_fits_once_the_fixed_panels_do(self):
        for w in (80, 100, 120, 200):
            for h in range(36, 61):
                built, _ = self._page(w, h)
                self._assert_fits(built, h)

    def _links(self, s):
        s["pcie_links"] = [{"name": "GeForce RTX 3090", "addr": "0004:01:00.0", "class_label": "gpu",
                            "gen_cur": 1, "width_cur": 4, "gen_max_eff": 4, "width_max_eff": 4, "degraded": True}]
        s["pcie_links"] += [{"name": "ConnectX-7", "addr": f"000{i}:01:00.0", "class_label": "network",
                             "gen_cur": 5, "width_cur": 4, "gen_max_eff": 5, "width_max_eff": 4,
                             "degraded": False} for i in range(5)]
        return s

    def test_footer_on_screen_at_every_height(self):
        # #20: below ~38 rows the GPU and NIC panels alone used to overflow
        s = self._links(_sample(long=False))
        for w in (80, 100, 120, 160):
            for h in range(12, 61):
                built, _ = self._page(w, h, s)
                self._assert_fits(built, h)
                footer = built[-1]
                for p in built[1:-1]:
                    self.assertLess(p.y + p.total_height, footer.y + 1, (w, h, p.title))

    def test_short_terminal_steps(self):
        s = self._links(_sample(long=False))
        built, text = self._page(160, 60, s)
        self.assertIn("persistence", text)
        self.assertIn("llama-server", text)
        self.assertNotIn("terminal too short", text)
        # compact GPU panels first: knob rows stay, STATE / PROCS / idle THROTTLE go
        built, text = self._page(160, 34, s)
        self.assertNotIn("persistence", text)
        self.assertNotIn("llama-server", text)
        self.assertIn("POWER", text)
        self.assertIn("CLOCKS", text)
        self.assertIn("PCIE LINKS", text)
        self.assertNotIn("terminal too short", text)
        # then PCIE LINKS, named
        built, text = self._page(160, 30, s)
        self.assertIn("terminal too short for PCIE LINKS", text)
        self.assertIn("THERMALS", text)
        # then THERMALS and NVME SMART, keeping POWER RAILS' knobs
        built, text = self._page(160, 24, s)
        self.assertIn("terminal too short for PCIE LINKS, THERMALS, NVME SMART", text)
        self.assertIn("POWER RAILS", text)
        # last, whole panels from the bottom
        built, text = self._page(160, 16, s)
        self.assertIn("POWER RAILS", text.split("terminal too short for")[1])
        self.assertIn("GPU 0", text)

    def test_compact_keeps_an_active_throttle(self):
        from spark_smi import pages
        s = _sample(long=False)
        g, c = s["gpus"][0], s["caps"]["gpu"][0]
        p = pages._build_gpu_detail_panel(1, 0, 160, g, c, s["mem"], True, "580", "13.0", compact=True)
        idle = len(p.rows)
        g = dict(g, throttle={"any": True, "flags": {"thermal": True}})
        p = pages._build_gpu_detail_panel(1, 0, 160, g, c, s["mem"], True, "580", "13.0", compact=True)
        self.assertEqual(len(p.rows), idle + 1)
        full = pages._build_gpu_detail_panel(1, 0, 160, g, c, s["mem"], True, "580", "13.0")
        self.assertEqual(len(full.rows), idle + 3)

    def test_pcie_links_shrink_to_their_problems_before_sensors_hide(self):
        s = _sample(long=False)
        s["pcie_links"] = [{"name": "GeForce RTX 3090", "addr": "0004:01:00.0", "class_label": "gpu",
                            "gen_cur": 1, "width_cur": 4, "gen_max_eff": 4, "width_max_eff": 4, "degraded": True}]
        s["pcie_links"] += [{"name": "ConnectX-7", "addr": f"000{i}:01:00.0", "class_label": "network",
                             "gen_cur": 5, "width_cur": 4, "gen_max_eff": 5, "width_max_eff": 4,
                             "degraded": False} for i in range(5)]
        built, text = self._page(200, 70, s)
        self.assertNotIn("at full speed", text)
        built, text = self._page(100, 42, s)
        self._assert_fits(built, 42)
        self.assertIn("RTX 3090", text)
        self.assertIn("5 more links at full speed", text)
        self.assertNotIn("0001:01:00.0", text)


class Page2KnobsOnScreenTest(unittest.TestCase):
    """Page 2's knob keys reach only the knobs the page draws (#23)."""

    REG = [
        {"id": "gpu:0:power", "kind": "gpu_power", "gpu_id": "0", "gpu_idx": 0, "current": 350.0, "label": "GPU 0 power limit", "unit": "W"},
        {"id": "gpu:0:clk_sm", "kind": "clk_sm", "gpu_id": "0", "gpu_idx": 0, "current": 1650.0},
        {"id": "gpu:1:persist", "kind": "persist", "gpu_id": "1", "gpu_idx": 1, "current": 1.0},
        {"id": "rail:pl1", "kind": "rail_power", "gpu_id": None, "gpu_idx": None, "current": 140.0, "label": "pl1", "unit": "W"},
        {"id": "rail:pl2", "kind": "rail_power", "gpu_id": None, "gpu_idx": None, "current": 160.0},
        {"id": "rail:syspl1", "kind": "rail_power", "gpu_id": None, "gpu_idx": None, "current": 231.0},
    ]

    def setUp(self):
        self._style = term.BAR_STYLE
        term.BAR_STYLE = "eighths"

    def tearDown(self):
        term.BAR_STYLE = self._style

    def _sample(self):
        s = _sample(long=False)
        s["power_rails"] = s["power_rails"] + [{"label": "pl2", "watts": 40.0, "cap_w": 160}]
        return s

    def _shown(self, w, h):
        from spark_smi import pages
        tier = pages.tier_for_width(w)
        cw = pages.content_width(tier, w)
        ctx = {"registry": self.REG, "selected_gpu": 0, "focus_id": None, "pending": None,
               "confirming": False, "confirm_text": None, "toast": None}
        built = pages.build_page2(self._sample(), tier, cw, 0, height=h, knob_ui=ctx)
        reg, n = pages.knobs_shown(built, self.REG)
        return built, [k["id"] for k in reg], n

    def test_full_page_shows_every_knob(self):
        _, ids, n = self._shown(160, None)
        self.assertEqual(ids, [k["id"] for k in self.REG])
        self.assertEqual(n, 2)

    def test_essential_rails_leave_out_the_other_caps(self):
        from spark_smi import pages
        p = pages._build_power_rails_panel(0, 0, 120, self._sample()["power_rails"], essentials_only=True)
        self.assertEqual(set(p.knobs), {"rail:pl1", "rail:syspl1"})
        p = pages._build_power_rails_panel(0, 0, 120, self._sample()["power_rails"])
        self.assertEqual(set(p.knobs), {"rail:pl1", "rail:pl2", "rail:syspl1"})

    def test_a_short_page_offers_only_what_it_draws(self):
        from spark_smi import pages
        for h in range(16, 61):
            built, ids, n = self._shown(100, h)
            names = {pages._panel_name(p) for p in built}
            if "POWER RAILS" not in names:
                self.assertFalse([i for i in ids if i.startswith("rail:")], h)
            if "GPU 1" not in names:
                self.assertNotIn("gpu:1:persist", ids)
                self.assertEqual(n, 1)
            footer = repr(built[-1].rows)
            if not ids:
                self.assertNotIn("P pwr limit", footer)
        _, ids, n = self._shown(100, 36)     # POWER RAILS essentials: no pl2
        self.assertIn("rail:pl1", ids)
        self.assertNotIn("rail:pl2", ids)
        _, ids, n = self._shown(100, 24)     # no POWER RAILS at all
        self.assertFalse([i for i in ids if i.startswith("rail:")])
        self.assertEqual(n, 2)

    def test_limit_to_cancels_a_hidden_focus(self):
        from spark_smi import knobs
        ui = knobs.KnobUI()
        ui.last_registry = self.REG
        ui.focus_power_cycle(self.REG)
        ui.focus_power_cycle(self.REG)
        self.assertEqual(ui.focus_id, "rail:pl1")
        ui.enter(self.REG)
        self.assertTrue(ui.confirming)
        shown = [k for k in self.REG if not k["id"].startswith("rail:")]
        ui.limit_to(shown, 2)
        self.assertIsNone(ui.focus_id)
        self.assertFalse(ui.confirming)
        ui.focus_power_cycle(ui.last_registry)
        ui.focus_power_cycle(ui.last_registry)
        self.assertEqual(ui.focus_id, "gpu:0:power")    # no rail to cycle on to

    def test_limit_to_moves_a_hidden_gpu_back(self):
        from spark_smi import knobs
        ui = knobs.KnobUI()
        ui.select_next_gpu(2)
        self.assertEqual(ui.selected_gpu, 1)
        ui.limit_to(self.REG, 1)
        self.assertEqual(ui.selected_gpu, 0)
        ui.select_next_gpu(ui.n_gpus)
        self.assertEqual(ui.selected_gpu, 0)
