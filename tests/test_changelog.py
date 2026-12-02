"""The changelog's newest numbered entry is the running version (owner's
rule: skipping [Unreleased], the first numbered heading names this build)."""
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from spark_smi import VERSION  # noqa: E402


class ChangelogTest(unittest.TestCase):
    def test_first_numbered_entry_is_running_version(self):
        with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
            heads = re.findall(r"^## \[([^\]]+)\]", f.read(), re.M)
        self.assertEqual(heads[0], "Unreleased")
        self.assertEqual(heads[1], VERSION)


if __name__ == "__main__":
    unittest.main()
