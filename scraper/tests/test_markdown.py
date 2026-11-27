"""Bridge the playground markdown renderer into the Python suite.

The renderer is plain JavaScript with no DOM dependency, so its contract tests
run under `node --test`; this wrapper keeps `python3 -m unittest discover -s
scraper/tests` honest about it and skips cleanly on a box with no node.
"""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent.parent


class BrowserScriptsTest(unittest.TestCase):
    """The two DOM-free browser modules are covered by node's own runner."""

    SUITES = ("markdown.test.js", "usage-agg.test.js", "play-layout.test.js", "docs.test.js")

    def test_node_suites_pass(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")

        for suite in self.SUITES:
            with self.subTest(suite=suite):
                result = subprocess.run(
                    [node, "--test", str(TESTS / suite)],
                    cwd=REPO,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_assets_are_served(self):
        from gemini_scraper.server import WEB

        for name in ("markdown.js", "usage-agg.js", "dashboard.js", "play.js", "play.css"):
            with self.subTest(name=name):
                self.assertTrue((WEB / name).is_file())


if __name__ == "__main__":
    unittest.main()
