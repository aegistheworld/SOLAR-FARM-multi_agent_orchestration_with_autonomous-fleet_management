#!/usr/bin/env python3
"""
run_all.py — the single entry point for every test in the repo.

Walks tests/*/verify_*.py in a fixed order and runs each one as its own
process with the same Python interpreter. The first failure stops the run.
This is what GitHub Actions calls — and what you run locally.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

# The tests/ folder this file lives in — works no matter where you run it from
TESTS_ROOT = Path(__file__).resolve().parent


def main() -> int:
    # Discover every verify_*.py under tests/, sorted so the order is always the same
    files = sorted(TESTS_ROOT.glob("*/verify_*.py"))
    if not files:
        print("✗ no verify_*.py found under tests/")
        return 1

    for test in files:
        # Show which test is running, relative to tests/
        print(f"\n── {test.relative_to(TESTS_ROOT)}")

        # Run the test as its own process, using the same Python that runs this file
        result = subprocess.run([sys.executable, str(test)])

        # Stop the whole run at the first failing test
        if result.returncode != 0:
            print(f"\n✗ FAILED: {test.relative_to(TESTS_ROOT)}")
            return result.returncode or 1

    # Everything passed
    print(f"\n✔ ALL {len(files)} TESTS PASSED")
    return 0


if __name__ == "__main__":
    # Exit code 0 = all green, non-zero = failure (CI reads this)
    sys.exit(main())