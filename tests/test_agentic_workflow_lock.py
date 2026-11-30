import re
import unittest
from pathlib import Path


class AgenticWorkflowLockTests(unittest.TestCase):
    def test_setup_action_is_remote_and_sha_pinned(self):
        lock = Path('.github/workflows/agy-maintenance.lock.yml').read_text()
        self.assertNotIn('uses: ./actions/setup', lock)
        refs = re.findall(r'^\s+uses: (github/gh-aw/actions/setup@([0-9a-f]{40}))\s+# v', lock, re.M)
        self.assertGreaterEqual(len(refs), 1)
        self.assertGreaterEqual(len(set(refs)), 1)
        self.assertIn('"compiler_version":"v', lock)


if __name__ == '__main__':
    unittest.main()
