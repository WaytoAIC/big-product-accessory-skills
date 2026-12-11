from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from scripts import run_tests


class TestRunnerTests(unittest.TestCase):
    def test_empty_discovery_returns_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as temp, redirect_stderr(io.StringIO()) as stderr:
            code = run_tests.run_tests(Path(temp), pattern="test_*.py")
        self.assertEqual(code, 2)
        self.assertIn("No tests discovered", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
