#!/usr/bin/env python3
"""Verify the thermal stream in sim/out/thermal against the locked inputs."""

import json
import sys
from pathlib import Path

import numpy as np

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the project scripts importable ---
for sub in ("10_sim_spec", "09_coverage", "12_sim_thermal"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_thermal_stream as bts
from sim_clock import parse_hour

OUT_ROOT = ROOT / "sim" / "out"
INDEX = OUT_ROOT / "thermal" / "index.jsonl"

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


def interp(curve, key, hour):
    """Piecewise-linear interpolation of a baseline field at an hour-of-day."""
    pts = sorted((parse_hour(p["hour"]), float(p[key])) for p in curve)
    if hour <= pts[0][0]:
        return pts[0][1]
    if hour >= pts[-1][0]:
        return pts[-1][1]
    for (h0, v0), (h1, v1) in zip(pts, pts[1:]):
        if h0 <= hour <= h1:
            return v0 + (v1 - v0) * (hour - h0) / (h1 - h0)
    return pts[-1][1]


def main() -> None:
    # --- load the index and the locked inputs ---
    if not INDEX.exists():
        fail("missing sim/out/thermal/index.jsonl — run build_thermal_stream.py first")
    objs = [json.loads(l) for l in INDEX.read_text().splitlines() if l.strip()]
    header, frames = objs[0], objs[1:]
    ctx = bts.load_inputs()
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
    ok("header matches the sim lock and the site lock")

    # --- 2) frame count and alignment: 6 cameras × 30 ticks ---
    interval = int(sim_spec["sampling_interval_s"]["thermal"])
    ticks = clock.sample_ticks(interval)
    cams = list(site_spec["sensors"]["thermal"])
    if header["frame_count"] != len(cams) * len(ticks):
        fail("header frame_count is wrong")
    if len(frames) != header["frame_count"]:
        fail("index line count != frame_count")
    want = sorted((c, int(t)) for c in cams for t in ticks)
    got = sorted((r["camera"], int(r["tick"])) for r in frames)
    if got != want:
        fail("frame grid is not cameras × ticks")
    ok(f"{len(frames)} frames = {len(cams)} cameras × {len(ticks)} ticks")

    # --- 3) every file exists with the right shape and dtype ---
    intr = site_spec["sensors"]["intrinsics"]["thermal"]
    W, H = [int(v) for v in intr["resolution_px"]]
    for rec in frames:
        p = OUT_ROOT / rec["file"]
        if not p.exists():
            fail(f"missing frame file {rec['file']}")
        arr = np.load(p)
        if arr.shape != (H, W):
            fail(f"{rec['file']}: shape {arr.shape} != {(H, W)}")
        if arr.dtype != np.float16:
            fail(f"{rec['file']}: dtype {arr.dtype} != float16")
        if rec["shape"] != [H, W] or rec["dtype"] != "float16":
            fail(f"{rec['file']}: index metadata mismatch")
    ok(f"all {len(frames)} files exist — shape {H}x{W}, float16")

    # --- 4) the events listed in the index match the truth windows ---
    coverage = ctx["coverage"]
    for rec in frames:
        vis = coverage["cameras"][rec["camera"]]["coverage"]
        exp = sorted({ev["event_id"] for pid in vis
                      for ev in ctx["events_by_panel"].get(pid, [])
                      if ev["start_tick"] <= rec["tick"] < ev["end_tick"]})
        if rec["events"] != exp:
            fail(f"{rec['camera']} tick {rec['tick']}: events {rec['events']} != {exp}")
    ok("index events match the truth windows")

    # --- 5) clean frame (tick 0, TH-01): panel max ≈ baseline, background min ≈ ambient ---
    curve = ctx["baselines"]["baselines"]["P-0021"]["curve"]
    img0 = np.load(OUT_ROOT / "thermal" / "TH-01" / "tick_0000.npy").astype(np.float32)
    base0 = interp(curve, "expected_panel_c", clock.hour_of_day(0))
    amb0 = interp(curve, "ambient_c", clock.hour_of_day(0))
    if abs(float(img0.max()) - base0) > 4.0:
        fail(f"clean frame max {float(img0.max()):.2f} vs baseline {base0:.2f}")
    if abs(float(img0.min()) - amb0) > 4.0:
        fail(f"clean frame min {float(img0.min()):.2f} vs ambient {amb0:.2f}")
    ok(f"clean frame: max {float(img0.max()):.2f} °C ≈ baseline {base0:.2f}, "
       f"min {float(img0.min()):.2f} ≈ ambient {amb0:.2f}")

    # --- 6) hotspot frame (tick 300, EV-001 on P-0021, seen by TH-01): max = base + 16 ---
    img300 = np.load(OUT_ROOT / "thermal" / "TH-01" / "tick_0300.npy").astype(np.float32)
    base300 = interp(curve, "expected_panel_c", clock.hour_of_day(300))
    want300 = base300 + 16.0
    if not (want300 - 4.0 < float(img300.max()) < want300 + 4.0):
        fail(f"hotspot frame max {float(img300.max()):.2f} not near {want300:.2f}")
    ok(f"hotspot frame: max {float(img300.max()):.2f} °C ≈ expected {want300:.2f}")

    # --- 7) deterministic: re-render TH-01 tick 300 and compare with the saved file ---
    renderer = bts.ThermalRenderer(sim_spec, site_spec, ctx["poses"], ctx["coverage"],
                                   ctx["baselines"], ctx["events_by_panel"], clock)
    again = renderer.render(0, 300)   # camera index 0 = TH-01, tick 300
    saved = np.load(OUT_ROOT / "thermal" / "TH-01" / "tick_0300.npy")
    if not np.array_equal(again, saved):
        fail("re-render of TH-01 tick 300 differs from the saved frame")
    ok("re-render byte-identical (seed deterministic)")

    # --- final line ---
    print(f"\n✔ THERMAL STREAM VERIFIED — {sim_spec['sim_id']} {sim_spec['version']} · "
          f"{len(frames)} frames · {CHECKS} checks")


if __name__ == "__main__":
    main()