#!/usr/bin/env python3
"""Verify the stream publisher's static contracts — files, hashes, topics, /clock."""

import sys
from pathlib import Path
import re

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the project scripts importable ---
for sub in ("10_sim_spec", "09_coverage", "12_sim_thermal", "16_sim_publish"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import publish_streams as ps
import build_thermal_stream as th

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
    # --- 1) check mode: every stream exists and every header matches the locks ---
    summary = ps.verify_streams()
    expected = {"thermal": 180, "rgb": 180, "lidar": 60,
                "radar": 1800, "weather": 1800, "inverter_telemetry": 1800}
    if summary != expected:
        fail(f"stream record counts {summary} != {expected}")
    ok(f"all six streams verified — {summary}")

    # --- 2) topic contract: one unique topic per sensor, derived from the spec ids ---
    ctx = th.load_inputs()
    site_spec, clock = ctx["site_spec"], ctx["clock"]
    topics = ps.topic_names(site_spec, ctx["sim_spec"])
    s = site_spec["sensors"]
    n_sensors = sum(len(s[k]) for k in ("thermal", "rgb", "lidar", "radar",
                                        "weather", "inverter_telemetry"))
    if len(topics) != n_sensors:
        fail(f"{len(topics)} topics for {n_sensors} sensors")
    if len(set(topics)) != len(topics):
        fail("duplicate topic names")
    if not all(t.startswith("/solar/sensors/") for t in topics):
        fail("a topic sits outside /solar/sensors/")

    if not all(t.startswith("/solar/sensors/") for t in topics):
        fail("a topic sits outside /solar/sensors/")
    if not all(re.fullmatch(r"[A-Za-z0-9_]+(/[A-Za-z0-9_]+)*", t.lstrip("/")) for t in topics):
        fail("a topic name is not ROS-legal (only alphanumerics, '_', '/')")
    ok(f"{len(topics)} sensor topics — unique, spec-derived, /solar/sensors/…")

    # --- 2b) the LiDAR cloud is labelled in the world frame (from the stream contract) ---
    sc = ctx["sim_spec"]["stream_contract"]
    if sc["streams"]["lidar"]["frame"] != "world":
        fail("stream_contract.streams.lidar.frame must be 'world' (points are world coords)")
    if sc["world_frame"] not in ctx["poses"]:
        fail(f"world_frame {sc['world_frame']} is missing from frames")
    ok(f"PointCloud2 is labelled in the world frame ({sc['world_frame']}) via the stream contract")

    # --- 3) /clock mapping: seconds since midnight = start_hour×3600 + tick × tick_s ---
    if ps.stamp_seconds(clock, 0) != clock.start_hour * 3600.0:
        fail("stamp(0) != start_hour × 3600")
    if ps.stamp_seconds(clock, 600) - ps.stamp_seconds(clock, 0) != 600 * clock.tick_s:
        fail("stamp(tick) step != tick × tick_s")
    ok(f"/clock mapping: {ps.stamp_seconds(clock, 0):.0f} s + tick × {clock.tick_s} s")

    # --- 4) check mode is ROS-free (CI has no rclpy) ---
    if "rclpy" in sys.modules:
        fail("rclpy was imported — --check must stay ROS-free")
    ok("rclpy stays lazily imported — --check works without ROS (CI-safe)")

    # --- final line ---
    print(f"\n✔ STREAM PUBLISH VERIFIED — {len(topics)} topics · 6 streams · {CHECKS} checks")


if __name__ == "__main__":
    main()