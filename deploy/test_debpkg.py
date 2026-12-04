"""Tests for deploy/debpkg.py: python3 -m unittest discover -s deploy"""
import re
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

import debpkg


def wheel(d, version="1.2.0", init=None):
    p = Path(d) / f"spark_smi-{version}-py3-none-any.whl"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("spark_smi/__init__.py", init or f'VERSION = "{version}"\n')
        z.writestr("spark_smi/app.py", "def main():\n    return 0\n")
        z.writestr("spark_smi/__pycache__/app.cpython-312.pyc", b"x")
        z.writestr(f"spark_smi-{version}.dist-info/METADATA", "Name: spark-smi\n")
    return p


def nvml(d):
    p = Path(d) / "nvidia_ml_py-13.615.71-py3-none-any.whl"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("pynvml.py", "# Copyright (c) NVIDIA, BSD\n")
        z.writestr("example.py", "print()\n")
        z.writestr("nvidia_ml_py-13.615.71.dist-info/METADATA",
                   "Name: nvidia-ml-py\nVersion: 13.615.71\n")
    return p


LICENSE = "MIT License\n\nCopyright (c) 2025 chappa-ai-llc\n\nPermission is hereby granted.\n"


class BuildDeb(unittest.TestCase):
    def build(self, **kw):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        return debpkg.build_deb(wheel(d, **kw), nvml(d), "1.2.0", LICENSE, d, mtime=1700000000)

    def test_name_and_control(self):
        deb = self.build()
        self.assertEqual(deb.name, "spark-smi_1.2.0_all.deb")
        info = debpkg.check_deb(deb, "1.2.0")
        ctl = info["control"]
        self.assertIn("Package: spark-smi\n", ctl)
        self.assertIn("Version: 1.2.0\n", ctl)
        self.assertIn("Architecture: all\n", ctl)
        self.assertIn("Depends: python3 (>= 3.8), python3-psutil (>= 5.9.0)\n", ctl)
        self.assertTrue(ctl.endswith("\n"))

    def test_files_modes_and_owner(self):
        files = debpkg.read_deb(self.build())["files"]
        self.assertEqual(files["usr/bin/spark-smi"][0], 0o755)
        self.assertEqual(files["usr/lib/spark-smi/spark_smi/app.py"][0], 0o644)
        self.assertIn("usr/lib/spark-smi/pynvml.py", files)
        # only the binding, not its example script or a stray bytecode file
        self.assertFalse([f for f in files if "example" in f or "__pycache__" in f])
        self.assertTrue(all(uid == 0 and gid == 0 for _, _, uid, gid in files.values()))

    def test_launcher_runs_the_installed_code_isolated(self):
        launcher = debpkg.read_deb(self.build())["files"]["usr/bin/spark-smi"][1].decode()
        self.assertTrue(launcher.startswith("#!/usr/bin/python3 -I\n"))
        self.assertIn('sys.path.insert(0, "/usr/lib/spark-smi")', launcher)

    def test_copyright_names_both_licenses(self):
        text = debpkg.read_deb(self.build())["files"]["usr/share/doc/spark-smi/copyright"][1].decode()
        self.assertIn("License: MIT", text)
        self.assertIn(" Permission is hereby granted.", text)
        self.assertIn(" .\n", text)          # blank lines become " ."
        self.assertIn("nvidia-ml-py 13.615.71", text)

    def test_scripts_clean_up_bytecode(self):
        scripts = debpkg.read_deb(self.build())["scripts"]
        self.assertEqual(scripts["postinst"][0], 0o755)
        self.assertIn("compileall", scripts["postinst"][1].decode())
        self.assertIn("__pycache__", scripts["prerm"][1].decode())

    def test_ships_the_agent_unit_disabled(self):
        # #27: the unit is in the package; nothing enables or starts it.
        deb = debpkg.read_deb(self.build())
        mode, unit = deb["files"][debpkg.UNIT][:2]
        self.assertEqual(mode, 0o644)
        self.assertEqual(unit, debpkg.UNIT_SOURCE.read_bytes())
        for name, (_, body, *_) in deb["scripts"].items():
            text = body.decode()
            self.assertNotIn("enable", text, name)
            self.assertNotIn("systemctl start", text, name)
        self.assertNotIn("multi-user.target.wants", "".join(deb["files"]))

    def test_scripts_restart_on_upgrade_stop_on_remove(self):
        scripts = {k: v[1].decode() for k, v in debpkg.read_deb(self.build())["scripts"].items()}
        self.assertIn("try-restart spark-smi.service", scripts["postinst"])
        self.assertIn('if [ -n "$2" ]', scripts["postinst"])   # upgrades only
        self.assertIn('"$1" = "remove"', scripts["prerm"])
        self.assertIn("systemctl stop spark-smi.service", scripts["prerm"])
        self.assertIn('"$1" = "purge"', scripts["postrm"])
        self.assertNotIn("/etc/spark-smi", scripts["postrm"])  # the owner's token stays
        for name, text in scripts.items():
            self.assertIn("[ -d /run/systemd/system ]", text, name)

    def test_unit_runs_the_agent_with_its_token_sandboxed(self):
        unit = debpkg.UNIT_SOURCE.read_text()
        for line in ("ExecStart=/usr/bin/spark-smi --serve",
                     "LoadCredential=token:/etc/spark-smi/token",
                     "Environment=SPARK_SMI_TOKEN_FILE=%d/token",
                     "DynamicUser=yes", "NoNewPrivileges=yes", "ProtectSystem=strict",
                     "ProtectHome=yes", "CapabilityBoundingSet=",
                     "WantedBy=multi-user.target"):
            self.assertIn(f"\n{line}\n", unit, line)
        # ethtool netlink feeds the per-port counters; /proc must stay whole
        self.assertRegex(unit, r"RestrictAddressFamilies=.*AF_NETLINK")
        for line in ("PrivateDevices=yes", "ProtectProc=", "ProcSubset="):
            self.assertNotIn(line, unit)

    def test_check_catches_a_unit_without_the_token(self):
        deb = self.build()
        orig = debpkg.UNIT_SOURCE
        alt = Path(self.tmp.name) / "spark-smi.service"
        alt.write_text("[Service]\nExecStart=/usr/bin/spark-smi --serve\n")
        debpkg.UNIT_SOURCE = alt
        try:
            bad = debpkg.build_deb(wheel(self.tmp.name), nvml(self.tmp.name), "1.2.0",
                                   LICENSE, Path(self.tmp.name), mtime=1)
        finally:
            debpkg.UNIT_SOURCE = orig
        self.assertTrue(deb.exists())
        with self.assertRaises(debpkg.DebError):
            debpkg.check_deb(bad, "1.2.0")

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze not installed")
    def test_unit_verifies_and_scores_ok(self):
        # systemd's own reading of the unit: no syntax warnings (other than
        # the absent /usr/bin/spark-smi here), exposure 3.x "OK" or better.
        with tempfile.TemporaryDirectory() as d:
            unit = Path(d) / "spark-smi.service"
            unit.write_bytes(debpkg.UNIT_SOURCE.read_bytes())
            v = subprocess.run(["systemd-analyze", "verify", str(unit)],
                               capture_output=True, text=True)
            noise = [l for l in (v.stdout + v.stderr).splitlines()
                     if l.strip() and "/usr/bin/spark-smi" not in l]
            self.assertEqual(noise, [])
            sec = subprocess.run(["systemd-analyze", "security", "--offline=yes", str(unit)],
                                 capture_output=True, text=True).stdout
        m = re.search(r"Overall exposure level for spark-smi.service: ([0-9.]+)", sec)
        self.assertIsNotNone(m, sec[-500:])
        self.assertLess(float(m.group(1)), 4.0)

    def test_same_input_same_bytes(self):
        a = self.build().read_bytes()
        b = self.build().read_bytes()
        self.assertEqual(a, b)

    def test_wrong_version_in_wheel_stops(self):
        with self.assertRaises(debpkg.DebError):
            self.build(init='VERSION = "1.1.0"\n')

    def test_check_catches_another_version(self):
        with self.assertRaises(debpkg.DebError):
            debpkg.check_deb(self.build(), "1.3.0")

    @unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb not installed")
    def test_dpkg_reads_it(self):
        deb = self.build()
        out = subprocess.run(["dpkg-deb", "--field", str(deb), "Package", "Version"],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, "Package: spark-smi\nVersion: 1.2.0\n")
        listing = subprocess.run(["dpkg-deb", "--contents", str(deb)],
                                 capture_output=True, text=True, check=True).stdout
        self.assertIn("./usr/bin/spark-smi", listing)
        self.assertIn("./" + debpkg.UNIT, listing)


if __name__ == "__main__":
    unittest.main()
