"""The Grafana dashboard (#24): deploy/grafana/spark-smi-grafana.json."""
import importlib.util
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from spark_smi import metrics  # noqa: E402
from test_metrics import payload  # noqa: E402

_spec = importlib.util.spec_from_file_location("build_dashboard", ROOT / "deploy" / "grafana" / "build_dashboard.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)

METRIC = re.compile(r"\bspark_smi_[a-z_]+")
SAMPLE = re.compile(r"^(spark_smi_[a-z_]+)(?:\{(.*)\})? ")
JOINED = {"node", "instance", "job"}   # labels the join and Prometheus add


def exported():
    """{family: set of label names} that render() emits for the test sample."""
    fams = {}
    for line in metrics.render(payload()).splitlines():
        m = SAMPLE.match(line)
        if m:
            labels = set(re.findall(r'([a-z_]+)="', m.group(2) or ""))
            fams.setdefault(m.group(1), set()).update(labels)
    return fams


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.text = build.OUT.read_text(encoding="utf-8")
        self.dash = json.loads(self.text)
        self.panels = [p for p in self.dash["panels"] if p["type"] != "row"]
        self.targets = [t for p in self.panels for t in p["targets"]]
        self.queries = [t["expr"] for t in self.targets] + [
            v["query"]["query"] for v in self.dash["templating"]["list"] if v["type"] == "query"]

    def test_json_is_what_the_script_writes(self):
        self.assertEqual(self.text, build.text(),
                         "run: python3 deploy/grafana/build_dashboard.py")

    def test_every_queried_metric_is_exported(self):
        fams = exported()
        for q in self.queries:
            for name in METRIC.findall(q):
                with self.subTest(q=q):
                    self.assertIn(name, fams)

    def test_every_exported_family_has_a_panel(self):
        used = {n for q in self.queries for n in METRIC.findall(q)}
        self.assertEqual(sorted(set(exported()) - used), [])

    def test_legends_name_labels_the_series_carry(self):
        fams = exported()
        for t in self.targets:
            first = METRIC.findall(t["expr"])[0]
            for label in re.findall(r"\{\{(\w+)\}\}", t["legendFormat"]):
                with self.subTest(expr=t["expr"], label=label):
                    self.assertIn(label, fams[first] | JOINED)

    def test_queries_are_balanced_and_use_known_variables(self):
        for q in self.queries:
            with self.subTest(q=q):
                for o, c in ("()", "{}", "[]"):
                    self.assertEqual(q.count(o), q.count(c))
                self.assertEqual(q.count('"') % 2, 0)
                self.assertLessEqual(set(re.findall(r"\$(\w+)", q)), {"node", "instance", "gpu"})

    def test_every_query_follows_the_node_picker(self):
        for t in self.targets:
            with self.subTest(expr=t["expr"]):
                for sel in re.findall(r"spark_smi_[a-z_]+(\{[^}]*\})?", t["expr"]):
                    self.assertIn('instance=~"$instance"', sel)

    def test_data_source_is_a_variable(self):
        names = [v["name"] for v in self.dash["templating"]["list"]]
        self.assertIn("datasource", names)
        for p in self.panels:
            with self.subTest(panel=p["title"]):
                self.assertEqual(p["datasource"]["uid"], "${datasource}")
                for t in p["targets"]:
                    self.assertEqual(t["datasource"]["uid"], "${datasource}")

    def test_data_source_starts_on_the_default(self):
        # an empty "current" left the picker blank after an import
        ds = next(v for v in self.dash["templating"]["list"] if v["name"] == "datasource")
        self.assertEqual(ds["current"].get("value"), "default")

    def test_every_panel_has_a_unit(self):
        for p in self.panels:
            with self.subTest(panel=p["title"]):
                self.assertTrue(p["fieldConfig"]["defaults"].get("unit"))

    def test_grid_has_no_overlap(self):
        seen, ids = set(), set()
        for p in self.dash["panels"]:
            g = p["gridPos"]
            self.assertLessEqual(g["x"] + g["w"], 24, p["title"])
            self.assertNotIn(p["id"], ids)
            ids.add(p["id"])
            for x in range(g["x"], g["x"] + g["w"]):
                for y in range(g["y"], g["y"] + g["h"]):
                    self.assertNotIn((x, y), seen, p["title"])
                    seen.add((x, y))

    def test_importable_anywhere(self):
        self.assertIsNone(self.dash["id"])
        self.assertEqual(self.dash["uid"], "spark-smi")   # a re-import replaces, not duplicates
        self.assertNotIn("__inputs", self.dash)
        self.assertFalse(re.search(r"\$\{DS_", self.text))


if __name__ == "__main__":
    unittest.main()
