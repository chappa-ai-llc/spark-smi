"""Machines that are not the developer's (#42, #43): one case per assumption
that once failed elsewhere."""
import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spark_smi import collectors, fabtest  # noqa: E402

G = 1024 ** 3


def temps(**kw):
    return {k: [SimpleNamespace(current=v) for v in vs] for k, vs in kw.items()}


class CpuTemp(unittest.TestCase):
    def pick(self, **kw):
        return collectors._pick_cpu_temp(temps(**kw))

    def test_spark_is_its_hottest_zone_not_the_network_card(self):
        self.assertEqual(self.pick(mlx5=[62.0, 62.0], spbm=[34.6], acpitz_0=[73.0], acpitz_1=[62.5],
                                   nvme=[48.9]), 73.0)

    def test_intel_and_amd(self):
        self.assertEqual(self.pick(nvme=[40.0], acpitz=[16.8], coretemp=[55.0, 51.0]), 55.0)
        self.assertEqual(self.pick(nvme=[40.0], k10temp=[61.0]), 61.0)

    def test_sensor_named_for_the_cpu(self):
        self.assertEqual(self.pick(iwlwifi=[40.0], cpu_big_thermal=[58.0]), 58.0)

    def test_unknown_sensors_give_no_cpu_temperature(self):
        self.assertEqual(self.pick(nvme=[40.0], mlx5=[62.0]), "N/A")
        self.assertEqual(self.pick(), "N/A")


class GpuMemory(unittest.TestCase):
    def settle(self, name, used, total, last):
        ram = SimpleNamespace(used=50 * G, total=128 * G)
        with mock.patch.object(collectors.psutil, "virtual_memory", return_value=ram):
            return collectors._with_memory({"name": name, "mem_used": used, "mem_total": total, "fan": "30%"}, 0, last)

    def test_an_idle_card_is_not_unified(self):
        g = self.settle("NVIDIA A100", 0, 40 * G, {})
        self.assertEqual((g["name"], g["mem_used"], g["mem_total"]), ("NVIDIA A100", 0, 40 * G))

    def test_a_missed_reading_keeps_the_last(self):
        last = {}
        self.settle("NVIDIA A100", 5 * G, 40 * G, last)
        g = self.settle("NVIDIA A100", "N/A", "N/A", last)
        self.assertEqual((g["name"], g["mem_used"]), ("NVIDIA A100", 5 * G))

    def test_gb200_has_its_own_memory(self):
        self.assertFalse(collectors._is_unified_soc("NVIDIA GB200"))
        self.assertEqual(self.settle("NVIDIA GB200", G, 186 * G, {})["mem_total"], 186 * G)

    def test_gb10_and_unnamed_unified_chips_share_the_system_memory(self):
        for name in ("NVIDIA GB10", "NVIDIA Next SoC"):
            g = self.settle(name, "N/A", "N/A", {})
            self.assertEqual((g["name"], g["mem_total"]), (name + " (Unified)", 128 * G))


class SlowSmi(unittest.TestCase):
    def test_gpus_are_counted_without_nvidia_smi(self):
        with mock.patch.object(collectors, "_nvml_count", return_value=0), \
                mock.patch.object(collectors.subprocess, "run", side_effect=AssertionError("ran a command")):
            self.assertEqual(collectors._collect_gpus(), [])

    def test_no_library_and_no_command(self):
        with mock.patch.object(collectors, "_nvml_count", return_value=None), \
                mock.patch.object(collectors.shutil, "which", return_value=None):
            self.assertEqual(collectors._collect_gpus(), [])


class Fabric(unittest.TestCase):
    @staticmethod
    def rail(name, ip, prefix):
        return {"netdev": name, "rdma_dev": name, "ip": ip, "prefix": prefix, "port": name}

    def pairs(self, src, dst):
        return [(a["netdev"], b and b["netdev"]) for a, b in fabtest.pair_rails(src, dst)]

    def test_networks_wider_and_narrower_than_24(self):
        r = self.rail
        # /31 links inside one /24, listed in opposite orders
        self.assertEqual(self.pairs([r("a", "10.9.0.0", 31), r("b", "10.9.0.2", 31)],
                                    [r("a", "10.9.0.3", 31), r("b", "10.9.0.1", 31)]), [("a", "b"), ("b", "a")])
        # /16 networks whose third number differs
        self.assertEqual(self.pairs([r("a", "10.1.4.1", 16), r("b", "10.2.4.1", 16)],
                                    [r("a", "10.2.9.2", 16), r("b", "10.1.9.2", 16)]), [("a", "b"), ("b", "a")])

    def test_clean_up_matches_only_our_own_commands(self):
        def hit(cmd):
            return any(re.search(p, cmd) for p in fabtest._KILL_PATTERNS)
        for cmd in ("ib_write_bw -d mlx5_0 -p 18515 --report_gbits -D 35", "ib_write_lat -p 18525",
                    "iperf3 -s -1 -p 18516", "ib_write_lat -d mlx5_0 -p 18525 10.0.0.2"):
            self.assertTrue(hit(cmd), cmd)
        for cmd in ("iperf3 -s", "iperf3 -s -p 5201", "ib_write_bw -d mlx5_0", "iperf3 -c h -p 185150",
                    "vim iperf3-notes.txt"):
            self.assertFalse(hit(cmd), cmd)

    def test_pkill_reads_the_pattern_the_same_way(self):
        def grep(cmd):
            pat = fabtest._KILL_PATTERNS[2]
            return subprocess.run(["grep", "-qE", f"[{pat[0]}]{pat[1:]}"], input=cmd.encode()).returncode == 0
        self.assertTrue(grep("iperf3 -s -1 -p 18516"))
        self.assertFalse(grep("iperf3 -s -p 5201"))


if __name__ == "__main__":
    unittest.main()
