"""Prometheus metrics: --metrics and --serve's GET /metrics."""
import http.server
import json
import os
import re
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spark_smi import cluster, metrics  # noqa: E402

G = 1024 ** 3

LINE = re.compile(r'^(spark_smi_[a-z_]+)(\{([a-z_]+="(?:[^"\\]|\\.)*")(,[a-z_]+="(?:[^"\\]|\\.)*")*\})? (\S+)$')


def payload():
    return {
        "node": "node-1", "model": "NVIDIA DGX Spark", "version": "9.9.9",
        "cpu": {"clusters": [{"label": "Cortex-X925", "avg": 20.0, "ghz": 3.9},
                             {"label": "Cortex-A725", "avg": 5.0, "ghz": 2.8}],
                "percpu": [10.0, 30.0], "temp": 50.0, "loadavg": [1.0, 0.5, 0.25]},
        "mem": {"vm": {"total": 128 * G, "available": 68 * G, "cached": 10 * G},
                "swap": {"total": 64 * G, "used": G}, "gpu_alloc": 40 * G},
        "caps": {"gpu": [{"fan": True, "power_draw": True, "power_limit": True, "mem_local": True},
                         {"fan": False, "power_draw": True, "power_limit": False, "mem_local": False}]},
        "gpus": [{"id": "0", "name": "NVIDIA GeForce RTX 3090", "util": 90.0, "temp": 63, "pwr_str": "330 W",
                  "power_limit_mw": 350000, "mem_used": 20 * G, "mem_total": 24 * G, "clk_sm": 1600,
                  "clk_mem": 9501, "fan": "60%", "pcie_rx_kbs": 341, "pcie_tx_kbs": 537,
                  "throttle": {"any": True, "flags": {"power": True, "thermal": False}},
                  "procs": [{"pid": 7, "name": "secret-job", "mem": G}]},
                 {"id": "1", "name": "NVIDIA GB10 (Unified)", "util": 15.0, "temp": None, "pwr_str": "N/A",
                  "mem_used": 78 * G, "mem_total": 128 * G, "clk_sm": 2400, "fan": "None"}],
        "nics": [{"name": "enp1s0f0np0", "hw_label": "Mellanox ConnectX-7", "up": True, "speed_mbit": 200000,
                  "rx_bps": 4e10, "tx_bps": 1e9},
                 {"name": "enP7s7", "hw_label": "Realtek RTL8127", "up": False, "speed_mbit": 0,
                  "rx_bps": 0.0, "tx_bps": 0.0}],
        "disks": [{"name": "nvme0n1", "model": 'Odd "Model" \\ x', "read_bps": 1e6, "write_bps": 0.0,
                   "temp": 41, "used_pct": 40}],
        "thermal": [{"label": "tj_max", "temp_c": 31.4, "kind": "hwmon", "hwname": "spbm"},
                    {"label": "temp1", "temp_c": 44.0, "kind": "hwmon", "hwname": "mlx5"},
                    {"label": "temp1", "temp_c": 45.0, "kind": "hwmon", "hwname": "mlx5"},
                    {"label": "acpitz", "temp_c": None, "kind": "thermal"}],
        "power_rails": [{"label": "dc_input", "watts": 48.5, "cap_w": None},
                        {"label": "pl1", "watts": 26.2, "cap_w": 140.0}],
        "tasks": {"shared": True, "roots": [{"cmd": "python secret.py --token abc"}]},
    }


def parse(text):
    """{(name, labels-string): value}; fails on any line outside the format."""
    out, helps, types = {}, [], []
    for line in text.splitlines():
        if line.startswith("# HELP "):
            helps.append(line.split()[2])
            continue
        if line.startswith("# TYPE "):
            _, _, name, kind = line.split()
            assert kind == "gauge", line
            types.append(name)
            continue
        m = LINE.match(line)
        assert m, f"not exposition format: {line!r}"
        key = (m.group(1), m.group(2) or "")
        assert key not in out, f"duplicate series {key}"
        out[key] = float(m.group(m.lastindex))
    assert len(helps) == len(set(helps)) and helps == types, "one HELP and TYPE per family"
    return out


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.text = metrics.render(payload())
        self.series = parse(self.text)

    def value(self, name, **labels):
        hits = [v for (n, lab), v in self.series.items() if n == "spark_smi_" + name
                and all(f'{k}="{metrics.escape(val)}"' in lab for k, val in labels.items())]
        self.assertEqual(len(hits), 1, (name, labels, hits))
        return hits[0]

    def names(self):
        return {n for n, _ in self.series}

    def test_base_units(self):
        self.assertEqual(self.value("cpu_cluster_utilization_ratio", cluster="Cortex-X925"), 0.2)
        self.assertEqual(self.value("cpu_cluster_frequency_hertz", cluster="Cortex-A725"), 2.8e9)
        self.assertEqual(self.value("memory_used_bytes"), 60 * G)
        self.assertEqual(self.value("gpu_power_watts", gpu="0"), 330)
        self.assertEqual(self.value("gpu_power_limit_watts", gpu="0"), 350)
        self.assertEqual(self.value("gpu_clock_hertz", gpu="0", clock="sm"), 1.6e9)
        self.assertEqual(self.value("gpu_fan_ratio", gpu="0"), 0.6)
        self.assertEqual(self.value("gpu_pcie_bytes_per_second", gpu="0", direction="receive"), 341000)
        self.assertEqual(self.value("network_speed_bits_per_second", interface="enp1s0f0np0"), 2e11)
        self.assertEqual(self.value("disk_used_ratio", device="nvme0n1"), 0.4)
        self.assertEqual(self.value("load_average", period="5m"), 0.5)
        self.assertEqual(self.value("info", node="node-1", version="9.9.9"), 1)

    def test_no_sensor_no_series(self):
        # GB10: no temperature, no power reading, no fan, no own memory
        for name in ("gpu_temperature_celsius", "gpu_power_watts", "gpu_fan_ratio", "gpu_memory_used_bytes",
                     "gpu_power_limit_watts"):
            self.assertFalse([k for k in self.series if k[0] == "spark_smi_" + name and 'gpu="1"' in k[1]], name)
        self.assertNotIn("acpitz", self.text)
        # a down link reports up=0 and no speed
        self.assertEqual(self.value("network_up", interface="enP7s7"), 0)
        self.assertFalse([k for k in self.series if k[0].endswith("speed_bits_per_second") and "enP7s7" in k[1]])

    def test_throttle_reasons(self):
        self.assertEqual(self.value("gpu_throttled", gpu="0", reason="power"), 1)
        self.assertEqual(self.value("gpu_throttled", gpu="0", reason="thermal"), 0)

    def test_repeated_sensor_names_stay_distinct(self):
        self.assertEqual(self.value("sensor_temperature_celsius", source="mlx5", sensor="temp1"), 44)
        self.assertEqual(self.value("sensor_temperature_celsius", source="mlx5", sensor="temp1#2"), 45)

    def test_label_escaping(self):
        self.assertIn('model="Odd \\"Model\\" \\\\ x"', self.text)
        self.assertEqual(metrics.escape('a"b\\c\nd'), 'a\\"b\\\\c\\nd')

    def test_never_exports_processes(self):
        for secret in ("secret-job", "secret.py", "abc"):
            self.assertNotIn(secret, self.text)

    def test_tidy_numbers(self):
        p = payload()
        p["cpu"]["percpu"] = [20.2]
        self.assertIn('spark_smi_cpu_core_utilization_ratio{core="0"} 0.202\n', metrics.render(p))

    def test_malformed_sections_are_left_out(self):
        p = payload()
        p["gpus"] = "garbage"
        p["cpu"] = {"clusters": [{"avg": "n/a", "ghz": float("nan")}], "loadavg": None}
        series = parse(metrics.render(p))
        self.assertTrue(any(n == "spark_smi_memory_total_bytes" for n, _ in series))
        self.assertFalse(any(n.startswith("spark_smi_gpu_") for n, _ in series))
        self.assertFalse(any(n.startswith("spark_smi_cpu_cluster") for n, _ in series))
        parse(metrics.render({}))


class _Cache:
    def get(self):
        return json.dumps({"ok": 1}).encode()

    def metrics(self):
        return metrics.render(payload()).encode()


class HttpTest(unittest.TestCase):
    TOKEN = "s3cret-token"

    def setUp(self):
        handler = cluster._make_handler(_Cache(), self.TOKEN, False)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def get(self, path, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.headers, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    def test_metrics_need_the_token(self):
        self.assertEqual(self.get("/metrics")[0], 403)
        self.assertEqual(self.get("/metrics", {"Authorization": "Bearer wrong"})[0], 403)
        self.assertEqual(self.get("/metrics", {"Authorization": "Bearer ünicode"})[0], 403)

    def test_bearer_as_prometheus_sends_it(self):
        code, headers, body = self.get("/metrics", {"Authorization": f"Bearer {self.TOKEN}"})
        self.assertEqual(code, 200)
        self.assertEqual(headers["Content-Type"], metrics.CONTENT_TYPE)
        self.assertEqual(headers["Cache-Control"], "no-store")
        parse(body)

    def test_cluster_header_too(self):
        self.assertEqual(self.get("/metrics", {"X-Spark-Token": self.TOKEN})[0], 200)
        self.assertEqual(self.get("/sample", {"Authorization": f"Bearer {self.TOKEN}"})[0], 200)

    def test_healthz_stays_open(self):
        self.assertEqual(self.get("/healthz")[0], 200)


if __name__ == "__main__":
    unittest.main()
