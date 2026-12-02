#!/usr/bin/env python3
"""Lanceur unique des tests cad-engine (unitaires/API dans cad-web + E2E live)."""

import argparse
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="Run cad-engine automated test suite")
    parser.add_argument("--live", action="store_true", help="Also run E2E tests against live Docker containers")
    args = parser.parse_args()

    print("=== [1] Tests unitaires & integration API (dans cad-web) ===")
    unit_cmd = [
        "docker",
        "exec",
        "-e",
        "PYTHONPATH=/app",
        "cad-web",
        "python3",
        "-m",
        "unittest",
        "discover",
        "-s",
        "/app/tests",
        "-p",
        "test_unit_*.py",
        "-v",
    ]
    r1 = subprocess.run(unit_cmd)
    if r1.returncode != 0:
        return r1.returncode

    print("\n=== [2] Tests unitaires Slicer config ===")
    slicer_cmd = [
        "python3",
        "/data/github/cad-engine/tests/test_slicer_unit.py",
    ]
    r_sl = subprocess.run(slicer_cmd)
    if r_sl.returncode != 0:
        return r_sl.returncode

    if args.live:
        print("\n=== [3] Tests E2E sur la stack Docker live ===")
        r2 = subprocess.run(["python3", "/data/github/cad-engine/tests/test_live_stack.py"])
        if r2.returncode != 0:
            return r2.returncode

    return 0


if __name__ == "__main__":
    sys.exit(main())
