#!/usr/bin/env python3
"""Run the repository's unittest suite and reject an empty discovery result."""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_START_DIR = REPO_ROOT / "tests"


def run_tests(start_dir: Path = DEFAULT_START_DIR, pattern: str = "test_*.py") -> int:
    start_dir = start_dir.expanduser().resolve()
    if not start_dir.is_dir():
        print(f"Test directory does not exist: {start_dir}", file=sys.stderr)
        return 2

    repo_root = str(REPO_ROOT)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    try:
        suite = unittest.defaultTestLoader.discover(
            start_dir=str(start_dir),
            pattern=pattern,
        )
    except ImportError as exc:
        print(
            f"No tests discovered in {start_dir} with pattern {pattern!r}: {exc}",
            file=sys.stderr,
        )
        return 2
    test_count = suite.countTestCases()
    if test_count == 0:
        print(
            f"No tests discovered in {start_dir} with pattern {pattern!r}",
            file=sys.stderr,
        )
        return 2

    print(f"Discovered {test_count} tests.", file=sys.stderr)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-dir", type=Path, default=DEFAULT_START_DIR)
    parser.add_argument("--pattern", default="test_*.py")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_tests(args.start_dir, args.pattern)


if __name__ == "__main__":
    raise SystemExit(main())
