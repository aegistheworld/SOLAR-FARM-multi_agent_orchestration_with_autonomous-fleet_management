#!/usr/bin/env python3
"""Verify the RGB stream in sim/out/rgb against the locked inputs."""

import json
import sys
from pathlib import Path

import numpy as np

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the project scripts importable ---
for sub in ("10_sim_spec", "09_coverage", "12_sim_thermal", "13_sim_rgb"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_rgb_stream as rgb

OUT_ROOT = ROOT / "sim" / "out"
INDEX = OUT_ROOT / "rgb" / "index.jsonl"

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


def count_near(img_u8, target, tol: int = 12) -> int:
    """How many pixels are within tol (per channel) of the target colour."""
    t = np.rint(np.asarray(target, dtype=np.float32)).astype(np.int16)
    d = np.abs(img_u8.astype(np.int16) - t[None, None, :])
    return int(np.all(d <= tol, axis=2).sum())


def main() -> None:
    # --- load the index and the locked inputs ---
    if not INDEX.exists():
        fail("missing sim/out/rgb/index.jsonl — run build_rgb_stream.py first")
    objs = [json.loads(l) for l in INDEX.read_text().splitlines() if l.strip()]
    header, frames = objs[0], objs[1:]
    ctx = rgb.load_inputs()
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

    # --- 2) grid: 6 RGB cameras × 30 ticks ---
    interval = int(sim_spec["sampling_interval_s"]["rgb"])
    ticks = clock.sample_ticks(interval)
    cams = list(site_spec["sensors"]["rgb"])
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
    intr = site_spec["sensors"]["intrinsics"]["rgb"]
    W, H = [int(v) for v in intr["resolution_px"]]
    for rec in frames:
        p = OUT_ROOT / rec["file"]
        if not p.exists():
            fail(f"missing frame file {rec['file']}")
        arr = np.load(p)
        if arr.shape != (H, W, 3):
            fail(f"{rec['file']}: shape {arr.shape} != {(H, W, 3)}")
        if arr.dtype != np.uint8:
            fail(f"{rec['file']}: dtype {arr.dtype} != uint8")
        if rec["shape"] != [H, W, 3] or rec["dtype"] != "uint8":
            fail(f"{rec['file']}: index metadata mismatch")
    ok(f"all {len(frames)} files exist — shape {H}x{W}x3, uint8")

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

    # --- 5) clean frame (tick 0, RGB-01): panel colour and ground colour both present ---
    app = sim_spec["rgb_appearance"]
    panel_rgb = np.array(app["panel_rgb"], dtype=np.float32)
    ground_rgb = np.array(app["ground_rgb"], dtype=np.float32)
    img0 = np.load(OUT_ROOT / "rgb" / "RGB-01" / "tick_0000.npy")
    n_panel = count_near(img0, panel_rgb)
    n_ground = count_near(img0, ground_rgb)
    if n_panel < 1000:
        fail(f"clean frame: only {n_panel} panel-coloured pixels")
    if n_ground < 1000:
        fail(f"clean frame: only {n_ground} ground-coloured pixels")
    ok(f"clean frame: {n_panel} panel px, {n_ground} ground px")

    # --- 6) fault tints present at their ticks (RGB-06 sees all 40 panels) ---
    truth = {e["event_id"]: e for e in ctx["truth"][1:]}
    for ev_id, tick, cls in (("EV-002", 600, "dust"),
                             ("EV-003", 900, "shadow"),
                             ("EV-004", 1200, "defect")):
        ev = truth[ev_id]
        tint = np.array(app["fault_tint"][cls], dtype=np.float32)
        sev = float(ev["severity"])
        target = panel_rgb * (1.0 - sev) + tint * sev
        img = np.load(OUT_ROOT / "rgb" / "RGB-06" / f"tick_{tick:04d}.npy")
        n = count_near(img, target)
        if n < 5:
            fail(f"{cls} tint not found at tick {tick} (only {n} px)")
        ok(f"{cls} tint at tick {tick}: {n} px near {np.rint(target).astype(int).tolist()}")

    # --- 7) deterministic: re-render RGB-01 tick 600 and compare to the saved file ---
    renderer = rgb.RgbRenderer(sim_spec, site_spec, ctx["poses"], ctx["coverage"],
                               ctx["events_by_panel"], clock)
    again = renderer.render(0, 600)   # camera index 0 = RGB-01, tick 600
    saved = np.load(OUT_ROOT / "rgb" / "RGB-01" / "tick_0600.npy")
    if not np.array_equal(again, saved):
        fail("re-render of RGB-01 tick 600 differs from the saved frame")
    ok("re-render byte-identical (seed deterministic)")

    # --- final line ---
    print(f"\n✔ RGB STREAM VERIFIED — {sim_spec['sim_id']} {sim_spec['version']} · "
          f"{len(frames)} frames · {CHECKS} checks")


if __name__ == "__main__":
    main()