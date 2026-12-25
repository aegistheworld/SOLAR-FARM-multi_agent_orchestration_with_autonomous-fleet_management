#!/usr/bin/env python3
"""
rebuild_twin.py

One command to rebuild the entire twin after the spec has been relocked.

What it does, in dependency order:
  1. verify the spec lock (stop if the spec and lock disagree)
  2. run every build script, and its verify script right after it
     (registry → frames → ontology → USD scene → MuJoCo scene → tf2 → twin manifest)
  3. run the final query gate

It stops at the first failure. It never edits the spec or the lock.

Run:
  pixi run python3 scripts/rebuild_twin.py
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

# Project root = the folder that holds config/site_spec.yaml (found by walking up,
# so the script works no matter where it is run from or moved to).
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SCRIPTS = ROOT / "scripts"

# Every build is followed by its verifier, in the order the artifacts depend on each other.
STEPS = [
    ("01_spec/build_panel_registry.py", "../../tests/01_spec/verify_artifacts.py"),
    ("02_frames/build_frames.py", "../../tests/02_frames/verify_frames.py"),
    ("03_ontology/build_ontology.py", "../../tests/03_ontology/verify_ontology.py"),
    ("04_scenes/build_usd_scene.py", "../../tests/04_scenes/verify_usd_scene.py"),
    ("04_scenes/build_mujoco_scene.py", "../../tests/04_scenes/verify_mujoco_scene.py"),
    ("06_tf2/build_tf2_tree.py", "../../tests/06_tf2/verify_tf2_tree.py"),
    ("07_versioning/build_twin_manifest.py", "../../tests/07_versioning/verify_twin_manifest.py"),
]

# Gates that bracket the rebuild: first the lock, last the query check.
FIRST = "../../tests/01_spec/verify_lock.py"
LAST = "../../tests/08_query/verify_twin_query.py"


def run(rel: str) -> None:
    """Run one script with this same Python; stop the whole rebuild if it fails."""
    path = SCRIPTS / rel
    print(f"\n$ python3 scripts/{rel}", flush=True)
    t0 = time.time()
    result = subprocess.run([sys.executable, str(path)], cwd=ROOT)
    if result.returncode != 0:
        print(f"\n❌ FAILED: scripts/{rel} (exit {result.returncode}) — stopping rebuild")
        raise SystemExit(result.returncode)
    print(f"   ({time.time() - t0:.1f}s)")


def main() -> None:
    print("=" * 60)
    print("REBUILD TWIN — build + verify everything in dependency order")
    print("=" * 60)

    # Gate 1: the spec must match the lock, or nothing else is allowed to run.
    run(FIRST)

    # Build + verify each artifact in order.
    for build_rel, verify_rel in STEPS:
        run(build_rel)
        run(verify_rel)

    # Final gate: the query layer must still answer correctly.
    run(LAST)

    print("\n" + "=" * 60)
    print("✔ TWIN REBUILT — all build + verify steps green")
    print("=" * 60)


if __name__ == "__main__":
    main()