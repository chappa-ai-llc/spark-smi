"""The machine's own fans (#40): the hwmon reader and its wording."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spark_smi import cluster, collectors, pages, panels, term  # noqa: E402
from tests import test_clusterpage  # noqa: E402


class Reader(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.c = collectors.ThermalCollector()

    def chip(self, hwmon, name, device, **files):
        d = self.root / "class" / hwmon
        d.mkdir(parents=True)
        dev = self.root / "devices" / device
        dev.mkdir(parents=True, exist_ok=True)
        os.symlink(dev, d / "device")
        (d / "name").write_text(name + "\n")
        for k, v in files.items():
            (d / k).write_text(f"{v}\n")
        return d

    def fans(self):
        return [(f["label"], f["rpm"]) for f in self.c.sample_fans(str(self.root / "class"))]

    def test_spark_fans_keep_their_order(self):
        # hwmon numbers swap between boots; the ACPI device does not
        self.chip("hwmon0", "acpi_fan", "PNP0C0B:01", fan1_input=1943)
        self.chip("hwmon1", "acpi_fan", "PNP0C0B:00", fan1_input=1884)
        self.chip("hwmon2", "nvme", "nvme0", temp1_input=40000)
        self.assertEqual(self.fans(), [("fan 1", 1884), ("fan 2", 1943)])

    def test_a_stopped_spark_fan_shows(self):
        self.chip("hwmon0", "acpi_fan", "PNP0C0B:00", fan1_input=0)
        self.assertEqual(self.fans(), [("fan 1", 0)])

    def test_empty_headers_hide_until_they_turn(self):
        d = self.chip("hwmon0", "nct6798", "chip", fan1_input=900, fan2_input=0, fan2_label="CPU Fan")
        self.assertEqual(self.fans(), [("nct6798 fan 1", 900)])
        (d / "fan2_input").write_text("700\n")
        self.fans()
        (d / "fan2_input").write_text("0\n")
        self.assertEqual(self.fans(), [("nct6798 fan 1", 900), ("CPU Fan", 0)])

    def test_unreadable_and_absent(self):
        self.chip("hwmon0", "acpi_fan", "PNP0C0B:00", fan1_input="")
        self.assertEqual(self.fans(), [])
        self.assertEqual(self.c.sample_fans(str(self.root / "none")), [])


class Wording(unittest.TestCase):
    def test_text(self):
        t = lambda *rpm: pages.fan_text([{"rpm": r} for r in rpm])  # noqa: E731
        self.assertEqual(t(), "")
        self.assertEqual(pages.fan_text(None), "")
        self.assertEqual(t(1884), "fan 1884 rpm")
        self.assertEqual(t(1884, 1943), "fans 1884 · 1943 rpm")
        self.assertEqual(t(900, 1500, 700), "3 fans 700-1500 rpm")

    def test_gb10_row_names_the_fans_or_says_none(self):
        row = lambda fans: pages._row_memory_unified(100, {}, {"fan": False}, 0, "", fans)[1][0][0]  # noqa: E731
        self.assertIn("1884", row([{"rpm": 1884}]))
        self.assertIn("no sensor", row([]))

    def test_cpu_title_drops_the_fans_when_narrow(self):
        cpu = {"clusters": [{"label": "Cortex-A725", "cores": list(range(10)), "avg": 1, "percpu": []}],
               "temp": 40, "loadavg": (1, 1, 1)}
        text = lambda w: str(pages._build_cpu_panel(  # noqa: E731
            0, 0, w, cpu, "compact", False, fans=[{"rpm": 1884}, {"rpm": 1943}]).title_right)
        self.assertIn("1884", text(120))
        self.assertNotIn("1884", text(50))
        self.assertIn("load", text(50))


class Page3(unittest.TestCase):
    """The fan speeds beside each node's temperature."""

    def views(self, fans=(1884, 1943)):
        vs = test_clusterpage._views(3)
        vs[1]["sample"]["fans"] = [{"label": f"fan {i + 1}", "rpm": r} for i, r in enumerate(fans)]
        for v in vs:        # as a viewer gets it: over the wire
            v["sample"] = cluster.from_wire(json.loads(json.dumps(cluster.to_wire(v["sample"]))))
        return vs

    def cpu_rows(self, w, views):
        ps = pages.build_page3({"name": "lab", "views": views, "rate": 1.0, "ui": cluster.ClusterUI()},
                               pages.tier_for_width(w), w, height=40)
        vc = term.VirtualCurses(size=(w, 40))
        panels.render(vc, ps, {i: i for i in range(16)})
        rows = ["".join(c[0] if isinstance(c, tuple) else c for c in r) for r in vc.grid]
        return [r for r in rows if "GHz" in r]

    def test_wording_follows_the_width(self):
        for w, want in ((160, "fans 1884 · 1943 rpm"), (120, "fans 1884 · 1943 rpm"), (106, "fans 1943 rpm"), (80, None)):
            row = self.cpu_rows(w, self.views())[1]
            if want:
                self.assertIn(want, row)
            else:
                self.assertNotIn("rpm", row)

    def test_graphs_stay_in_one_column(self):
        _, a, b = self.cpu_rows(160, self.views())
        self.assertEqual(len(a), len(b))
        self.assertNotIn("rpm", b)
        self.assertEqual(a.index("peak"), b.index("peak"))

    def test_no_fans_changes_nothing(self):
        m = [{"percpu": [1] * 10}]
        self.assertEqual(pages._cluster_layout(160, m, 8)["fan_w"], 0)

    def test_big_screen_title(self):
        ps = test_clusterpage._build(self.views(), 240, 60)
        titles = [str(p.title_right) for p in ps if any("node-" in t for t, *_ in p.title or [])]
        self.assertEqual(["1884 · 1943" in t for t in titles], [False, True, False])


if __name__ == "__main__":
    unittest.main()
