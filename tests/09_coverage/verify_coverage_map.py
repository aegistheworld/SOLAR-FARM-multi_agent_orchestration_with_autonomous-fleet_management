#!/usr/bin/env python3
"""
verify_coverage_map.py — the gate for S2 (the coverage map).

Proves config/coverage_map.yaml is complete, consistent and reproducible:
  - the spec still matches its lock; the map was built from that lock hash
  - shape: 12 cameras, 40 panels, only known ids, fractions in (0, 1]
  - every camera's FOV / range echoes the spec intrinsics
  - every number recomputes exactly from frames.yaml + the spec
  - the reverse index (panel → cameras) agrees with the camera → panel table
  - every panel is visible to at least one thermal and one rgb camera
"""

import sys
from pathlib import Path

import yaml

# --- sibling import: reuse the geometry helpers from the builder ---
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "solar_block" / "scripts" / "09_coverage"))
import build_coverage_map as B


def fail(msg):
    """Print a failed check and stop."""
    print(f"❌ {msg}")
    raise SystemExit(1)


def ok(msg):
    """Print a passed check."""
    print(f"✓ {msg}")


def main():
    spec = yaml.safe_load(B.SPEC_PATH.read_text())
    lock = yaml.safe_load(B.LOCK_PATH.read_text())
    frames_doc = yaml.safe_load(B.FRAMES_PATH.read_text())
    cov = yaml.safe_load(B.OUT_PATH.read_text())

    # 1) the map was built from the locked spec
    if B.canonical_spec_hash(spec) != lock.get("hash"):
        fail("spec/lock mismatch — re-lock the spec first")
    if cov.get("spec_hash") != lock.get("hash"):
        fail("coverage_map spec_hash does not match the lock")
    if cov.get("spec_version") != lock.get("version"):
        fail("coverage_map spec_version does not match the lock")
    if frames_doc.get("spec_hash") != lock.get("hash"):
        fail("frames.yaml was built from a different spec")
    ok(f"map was built from the locked spec ({lock['version']}, {lock['hash'][:12]}…)")

    # 2) shape — expected ids from the spec + frames
    expected_cams = set(spec["sensors"]["thermal"]) | set(spec["sensors"]["rgb"])
    by_name, poses = B.world_poses(frames_doc)
    expected_panels = set(n for n in by_name if n.startswith("P-"))

    if set(cov["cameras"]) != expected_cams:
        fail("camera set in the map does not match the spec sensors")
    if set(cov["panels"]) != expected_panels:
        fail("panel set in the map does not match the frames")
    if cov.get("cameras_total") != len(expected_cams) or cov.get("panels_total") != len(expected_panels):
        fail("cameras_total / panels_total are wrong")
    ok(f"shape ok: {len(expected_cams)} cameras, {len(expected_panels)} panels")

    # 3) intrinsics echo + recompute every number from source
    dims = spec["array"]["panel"]["dims_m"]
    mismatches = 0
    for cid in sorted(expected_cams):
        c = cov["cameras"][cid]
        group = "thermal" if cid.startswith("TH-") else "rgb"
        intr = spec["sensors"]["intrinsics"][group]
        if c["group"] != group:
            fail(f"{cid}: wrong group {c['group']}")
        if float(c["hfov_deg"]) != float(intr["hfov_deg"]) or float(c["vfov_deg"]) != float(intr["vfov_deg"]):
            fail(f"{cid}: fov does not match the spec intrinsics")
        if [float(v) for v in c["range_m"]] != [float(v) for v in intr["range_m"]]:
            fail(f"{cid}: range does not match the spec intrinsics")

        recomputed = {}
        for pid in sorted(expected_panels):
            pts = B.panel_sample_points(poses[pid], dims)
            n_in = sum(1 for p in pts if B.in_frustum(poses[cid], intr, p))
            if n_in > 0:
                recomputed[pid] = round(n_in / B.SAMPLE_COUNT, 4)

        if recomputed != {k: float(v) for k, v in c["coverage"].items()}:
            mismatches += 1
            print(f"  {cid}: coverage differs from recomputed")
        if c["panel_count_any"] != len(c["coverage"]):
            fail(f"{cid}: panel_count_any mismatch")
        if c["panel_count_full"] != sum(1 for v in c["coverage"].values() if float(v) >= 1.0):
            fail(f"{cid}: panel_count_full mismatch")
        for pid, frac in c["coverage"].items():
            if pid not in expected_panels:
                fail(f"{cid}: unknown panel {pid}")
            if not (0.0 < float(frac) <= 1.0):
                fail(f"{cid}/{pid}: fraction out of range")
    if mismatches:
        fail(f"{mismatches} cameras recomputed differently from the stored map")
    ok("all coverage numbers recompute exactly from frames + spec intrinsics")

    # 4) reverse index consistency
    for pid in sorted(expected_panels):
        th = [c for c in sorted(expected_cams) if c.startswith("TH-") and pid in cov["cameras"][c]["coverage"]]
        rgb = [c for c in sorted(expected_cams) if c.startswith("RGB-") and pid in cov["cameras"][c]["coverage"]]
        if cov["panels"][pid]["thermal"] != th or cov["panels"][pid]["rgb"] != rgb:
            fail(f"{pid}: reverse index disagrees with the camera table")
    ok("reverse index (panel → cameras) agrees with the camera → panel table")

    # 5) completeness: every panel is seen by at least one camera of each kind
    for pid in sorted(expected_panels):
        if not cov["panels"][pid]["thermal"]:
            fail(f"{pid}: no thermal camera can see it")
        if not cov["panels"][pid]["rgb"]:
            fail(f"{pid}: no rgb camera can see it")
    min_th = min(len(cov["panels"][p]["thermal"]) for p in expected_panels)
    min_rgb = min(len(cov["panels"][p]["rgb"]) for p in expected_panels)
    ok(f"every panel visible to ≥1 thermal and ≥1 rgb camera (min: {min_th} thermal, {min_rgb} rgb)")

    print()
    print(f"✔ COVERAGE MAP VERIFIED — spec {lock['version']}, {len(expected_cams)} cameras × {len(expected_panels)} panels")


if __name__ == "__main__":
    main()