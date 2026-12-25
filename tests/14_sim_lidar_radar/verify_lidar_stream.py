#!/usr/bin/env python3
"""Verify the LiDAR stream in sim/out/lidar against the locked inputs."""

import json
import sys
from pathlib import Path

import numpy as np

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the project scripts importable ---
for sub in ("10_sim_spec", "09_coverage", "12_sim_thermal", "14_sim_lidar_radar"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_lidar_stream as bl

OUT_ROOT = ROOT / "sim" / "out"
INDEX = OUT_ROOT / "lidar" / "index.jsonl"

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
    # --- load index + locked inputs ---
    if not INDEX.exists():
        fail("missing sim/out/lidar/index.jsonl — run build_lidar_stream.py first")
    objs = [json.loads(l) for l in INDEX.read_text().splitlines() if l.strip()]
    header, frames = objs[0], objs[1:]
    ctx = bl.load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    clock = ctx["clock"]

    # --- 1) header matches the locks ---
    if header.get("kind") != "header":
        fail("first index line is not a header")
    if header["sim_spec_hash"] != sim_lock["hash"]:
        fail("header sim_spec_hash != sim lock")
    if header["spec_hash"] != site_lock["hash"]:
        fail("header spec_hash != site lock")
    if header["seed"] != int(sim_spec["seed"]):
        fail("header seed mismatch")
    if header["sensor"] != "LIDAR-01":
        fail("header sensor is not LIDAR-01")
    ok("header matches the sim lock and the site lock")

    # --- 2) grid: one sensor × 60 ticks ---
    interval = int(sim_spec["sampling_interval_s"]["lidar"])
    ticks = [int(t) for t in clock.sample_ticks(interval)]
    if header["frame_count"] != len(ticks):
        fail("header frame_count is wrong")
    if len(frames) != header["frame_count"]:
        fail("index line count != frame_count")
    if [int(r["tick"]) for r in frames] != ticks:
        fail("scan ticks do not match the sampling grid")
    ok(f"{len(frames)} scans = one sensor × {len(ticks)} ticks")

    # --- 3) every scan file exists — float32 (N, 3), N ≥ 100 ---
    intr = site_spec["sensors"]["intrinsics"]["lidar"]
    rmin, rmax = [float(v) for v in intr["range_m"]]
    for rec in frames:
        p = OUT_ROOT / rec["file"]
        if not p.exists():
            fail(f"missing scan file {rec['file']}")
        arr = np.load(p)
        if arr.ndim != 2 or arr.shape[1] != 3:
            fail(f"{rec['file']}: shape {arr.shape} is not (N, 3)")
        if arr.dtype != np.float32:
            fail(f"{rec['file']}: dtype {arr.dtype} != float32")
        if int(arr.shape[0]) != int(rec["points"]):
            fail(f"{rec['file']}: point count {arr.shape[0]} != index {rec['points']}")
        if arr.shape[0] < 100:
            fail(f"{rec['file']}: only {arr.shape[0]} points")
    ok("all scans exist — float32 (N, 3), N ≥ 100")

    # --- 4) every return is inside the lidar range around LIDAR-01 ---
    lidar_pos = np.array(ctx["poses"]["LIDAR-01"][0], dtype=np.float64)
    for rec in frames:
        arr = np.load(OUT_ROOT / rec["file"]).astype(np.float64)
        d = np.linalg.norm(arr - lidar_pos[None, :], axis=1)
        if d.min() < rmin - 0.5 or d.max() > rmax + 0.5:
            fail(f"{rec['file']}: distances [{d.min():.2f}, {d.max():.2f}] outside [{rmin}, {rmax}]")
    ok(f"every point is within the lidar range [{rmin}, {rmax}] m")

    # --- 5) content: ground returns and panel returns are both present ---
    sample = np.load(OUT_ROOT / "lidar" / "LIDAR-01" / "tick_0000.npy")
    z = sample[:, 2]
    n_ground = int((np.abs(z) < 0.1).sum())
    n_panel = int(((z > 0.6) & (z < 1.5)).sum())
    if n_ground == 0:
        fail("no ground returns in tick 0")
    if n_panel == 0:
        fail("no panel returns in tick 0")
    ok(f"tick 0: {n_ground} ground returns, {n_panel} panel returns")

    # --- 6) deterministic: re-render tick 300 and compare to the saved scan ---
    renderer = bl.LidarRenderer(sim_spec, site_spec, ctx["poses"], clock)
    again = renderer.render(300)
    saved = np.load(OUT_ROOT / "lidar" / "LIDAR-01" / "tick_0300.npy")
    if not np.array_equal(again, saved):
        fail("re-render of tick 300 differs from the saved scan")
    ok("re-render byte-identical (seed deterministic)")

    # --- final line ---
    print(f"\n✔ LIDAR STREAM VERIFIED — {sim_spec['sim_id']} {sim_spec['version']} · "
          f"{len(frames)} scans · {CHECKS} checks")


if __name__ == "__main__":
    main()