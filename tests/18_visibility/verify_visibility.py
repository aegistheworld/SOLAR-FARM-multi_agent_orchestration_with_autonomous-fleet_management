#!/usr/bin/env python3
"""Verify sim/sensor_visibility.yaml — LiDAR + radar panel visibility from the twin."""

import math
import sys
from pathlib import Path

import numpy as np
import yaml

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the project scripts importable ---
for sub in ("09_coverage", "10_sim_spec", "12_sim_thermal"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_thermal_stream as th

VIS = ROOT / "sim" / "sensor_visibility.yaml"

CHECKS = 0


def ok(msg: str) -> None:
    """Record one passed check."""
    global CHECKS
    CHECKS += 1
    print("✓", msg)


def fail(msg: str) -> None:
    """Print the failing check and exit non-zero."""
    print("❌", msg)
    sys.exit(1)


def main() -> None:
    # --- load the artifact + locked context ---
    if not VIS.exists():
        fail("missing sim/sensor_visibility.yaml — run build_visibility.py first")
    doc = yaml.safe_load(VIS.read_text())
    ctx = th.load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    poses = ctx["poses"]
    panels = sorted(p for p in poses if p.startswith("P-"))

    # --- 1) bound to the locks ---
    if doc.get("kind") != "sensor_visibility":
        fail("kind is not sensor_visibility")
    if doc["spec_hash"] != site_lock["hash"]:
        fail("spec_hash != site lock")
    if doc["sim_spec_hash"] != sim_lock["hash"]:
        fail("sim_spec_hash != sim lock")
    ok("visibility bound to the site lock and the sim lock")

    # --- 2) LiDAR: same ray grid as the stream, every panel accounted ---
    lidar_id = site_spec["sensors"]["lidar"][0]
    lo = doc["lidar"][lidar_id]
    intr = site_spec["sensors"]["intrinsics"]["lidar"]
    step_az = float(sim_spec["lidar_sim"]["azimuth_step_deg"])
    step_el = float(sim_spec["lidar_sim"]["elevation_step_deg"])
    n_az = len(np.arange(0.0, float(intr["hfov_deg"]), step_az))
    n_el = len(np.arange(-float(intr["vfov_deg"]) / 2.0,
                         float(intr["vfov_deg"]) / 2.0 + 1e-9, step_el))
    if int(lo["rays"]) != n_az * n_el:
        fail(f"lidar rays {lo['rays']} != {n_az}×{n_el}")
    if sorted(lo["panels"]) != panels:
        fail("lidar panels do not cover the 40 panels")
    total_hit = 0
    for pid in panels:
        rec = lo["panels"][pid]
        if bool(rec["visible"]) != (int(rec["rays"]) > 0):
            fail(f"lidar {pid}: visible flag inconsistent with rays")
        total_hit += int(rec["rays"])
    if total_hit > int(lo["rays"]):
        fail("panel hit rays exceed the total rays")
    if lo["visible_count"] != sum(1 for p in lo["panels"].values() if p["visible"]):
        fail("lidar visible_count mismatch")
    ok(f"LiDAR {lidar_id}: {lo['rays']} rays, {lo['visible_count']} / {len(panels)} panels visible")

    # --- 3) radar: 3x3 grid fractions, every panel accounted ---
    radar_id = site_spec["sensors"]["radar"][0]
    ro = doc["radar"][radar_id]
    if ro.get("grid") != "3x3":
        fail("radar grid is not 3x3")
    if sorted(ro["panels"]) != panels:
        fail("radar panels do not cover the 40 panels")
    for pid in panels:
        rec = ro["panels"][pid]
        f = float(rec["fraction"])
        if not (0.0 <= f <= 1.0):
            fail(f"radar {pid}: fraction {f} out of range")
        if bool(rec["visible"]) != (f > 0.0):
            fail(f"radar {pid}: visible flag inconsistent with fraction")
    if ro["visible_count"] != sum(1 for p in ro["panels"].values() if p["visible"]):
        fail("radar visible_count mismatch")
    ok(f"radar {radar_id}: {ro['visible_count']} / {len(panels)} panels visible")

    # --- 4) both sensors actually see something ---
    if lo["visible_count"] == 0 or ro["visible_count"] == 0:
        fail("a spatial sensor sees zero panels out of coverage")
    ok("both non-camera spatial sensors have coverage")

    # --- final line ---
    print(f"\n✔ SENSOR VISIBILITY VERIFIED — sim {sim_spec['version']} · "
          f"lidar {lo['visible_count']} · radar {ro['visible_count']} of {len(panels)} panels · {CHECKS} checks")


if __name__ == "__main__":
    main()