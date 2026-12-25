#!/usr/bin/env python3
"""Verify the radar stream in sim/out/radar against the locked inputs."""

import json
import math
import sys
from pathlib import Path

import numpy as np

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the project scripts importable ---
for sub in ("10_sim_spec", "09_coverage", "12_sim_thermal", "14_sim_lidar_radar"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_radar_stream as br

OUT_ROOT = ROOT / "sim" / "out"
PATH = OUT_ROOT / "radar" / "detections.jsonl"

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
    # --- load the detection file + the locked inputs ---
    if not PATH.exists():
        fail("missing sim/out/radar/detections.jsonl — run build_radar_stream.py first")
    objs = [json.loads(l) for l in PATH.read_text().splitlines() if l.strip()]
    header, rows = objs[0], objs[1:]
    ctx = br.load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    clock = ctx["clock"]

    # --- 1) header matches the locks ---
    if header.get("kind") != "header":
        fail("first line is not a header")
    if header["sim_spec_hash"] != sim_lock["hash"]:
        fail("header sim_spec_hash != sim lock")
    if header["spec_hash"] != site_lock["hash"]:
        fail("header spec_hash != site lock")
    if header["seed"] != int(sim_spec["seed"]):
        fail("header seed mismatch")
    if header["sensor"] != "RADAR-01":
        fail("header sensor is not RADAR-01")
    ok("header matches the sim lock and the site lock")

    # --- 2) tick grid: 1800 ticks ---
    interval = int(sim_spec["sampling_interval_s"]["radar"])
    ticks = [int(t) for t in clock.sample_ticks(interval)]
    if header["tick_count"] != len(ticks) or len(rows) != len(ticks):
        fail("tick count mismatch")
    if [int(r["tick"]) for r in rows] != ticks:
        fail("tick sequence is not 0..1799")
    ok(f"{len(rows)} radar ticks = the sim grid")

    # --- 3) timestamps match the shared clock ---
    for rec in rows:
        if rec["t"] != clock.seconds(rec["tick"]):
            fail(f"tick {rec['tick']}: t mismatch")
        if abs(rec["hour"] - clock.hour_of_day(rec["tick"])) > 1e-5:
            fail(f"tick {rec['tick']}: hour mismatch")
    ok("timestamps match the sim clock")

    # --- 4) detections: clutter every tick + intruder when geometry says visible ---
    intr = site_spec["sensors"]["intrinsics"]["radar"]
    rmin, rmax = [float(v) for v in intr["range_m"]]
    hfov = float(intr["hfov_deg"])
    sigma_r = float(intr["noise"]["sigma_range_m"])
    sigma_az = float(intr["noise"]["sigma_azimuth_deg"])
    clutter = sim_spec["radar_sim"]["static_clutter"]

    poses = ctx["poses"]
    t_r, r_r = poses["RADAR-01"]
    pos = np.array(t_r[:2], dtype=np.float64)
    rot = np.array(r_r, dtype=np.float64)
    forward = rot[:2, 0]
    left = rot[:2, 1]
    gate = site_spec["block"]["gate"]
    gate_pos = np.array(poses[gate["id"]][0][:2], dtype=np.float64)
    outward = {"south": np.array([0.0, -1.0]), "north": np.array([0.0, 1.0]),
               "east": np.array([1.0, 0.0]), "west": np.array([-1.0, 0.0])}[gate["side"]]
    start_dir = -outward if sim_spec["intruder"]["approach_side"] == "inside" else outward

    intr_ev = [e for e in ctx["truth"][1:] if e["class"] == "intruder"][0]
    sig = intr_ev["signature"]
    speed = float(sig["approach_speed_mps"])

    def expected_intruder(tick):
        """Expected (range, azimuth) of the intruder, or None if not visible."""
        if not (intr_ev["start_tick"] <= tick < intr_ev["end_tick"]):
            return None
        d = max(0.0, float(sig["approach_from_m"]) - speed * (tick - intr_ev["start_tick"]) * clock.tick_s)
        p = gate_pos + start_dir * d
        dv = p - pos
        rng = float(np.hypot(dv[0], dv[1]))
        az = math.degrees(math.atan2(float(dv @ left), float(dv @ forward)))
        if not (rmin <= rng <= rmax and abs(az) <= hfov / 2.0):
            return None
        return rng, az

    n_intruder = 0
    for rec in rows:
        dets = rec["detections"]
        exp = expected_intruder(rec["tick"])
        want_n = len(clutter) + (1 if exp is not None else 0)
        if len(dets) != want_n:
            fail(f"tick {rec['tick']}: {len(dets)} detections, expected {want_n}")
        for i, c in enumerate(clutter):
            d = dets[i]
            if abs(d["range_m"] - c["range_m"]) > 4.0 * sigma_r:
                fail(f"tick {rec['tick']}: clutter range off")
            if abs(d["azimuth_deg"] - c["azimuth_deg"]) > 4.0 * sigma_az:
                fail(f"tick {rec['tick']}: clutter azimuth off")
            if abs(d["range_rate_mps"] - c["range_rate_mps"]) > 1e-9:
                fail(f"tick {rec['tick']}: clutter range-rate off")
        if exp is not None:
            d = dets[-1]
            if abs(d["range_m"] - exp[0]) > 4.0 * sigma_r:
                fail(f"tick {rec['tick']}: intruder range off")
            if abs(d["azimuth_deg"] - exp[1]) > 4.0 * sigma_az:
                fail(f"tick {rec['tick']}: intruder azimuth off")
            n_intruder += 1
    ok(f"detections match geometry — {len(clutter)} clutter every tick + intruder on {n_intruder} ticks")

    # --- 5) noise statistics: clutter spread equals the spec sigma ---
    rs = np.array([r["detections"][0]["range_m"] for r in rows])
    azs = np.array([r["detections"][0]["azimuth_deg"] for r in rows])
    sr, sa = float(np.std(rs)), float(np.std(azs))
    if not (0.5 * sigma_r <= sr <= 1.5 * sigma_r):
        fail(f"range noise std {sr:.3f} not near {sigma_r}")
    if not (0.5 * sigma_az <= sa <= 1.5 * sigma_az):
        fail(f"azimuth noise std {sa:.3f} not near {sigma_az}")
    ok(f"noise stats: range σ {sr:.3f} m, azimuth σ {sa:.3f}°")

    # --- 6) the intruder is a moving target: range closes over the event ---
    tr = [(r["tick"], r["detections"][-1]) for r in rows if expected_intruder(r["tick"]) is not None]
    if not tr:
        fail("no intruder detections found")
    if not (tr[0][1]["range_m"] > tr[-1][1]["range_m"] + 20.0):
        fail("intruder range does not close")
    ok(f"moving target: range {tr[0][1]['range_m']:.1f} → {tr[-1][1]['range_m']:.1f} m, "
       f"range-rate {tr[0][1]['range_rate_mps']} m/s")

    # --- 7) deterministic: re-render tick 1510 and compare with the saved line ---
    renderer = br.RadarRenderer(sim_spec, site_spec, ctx["poses"], ctx["truth"], clock)
    again = renderer.render(1510)
    if json.dumps(again) != json.dumps(rows[1510]["detections"]):
        fail("re-render of tick 1510 differs from the saved detections")
    ok("re-render byte-identical (seed deterministic)")

    # --- final line ---
    print(f"\n✔ RADAR STREAM VERIFIED — {sim_spec['sim_id']} {sim_spec['version']} · "
          f"{len(rows)} ticks · {checks_n()} checks")


def checks_n() -> int:
    """Current check counter, for the final line."""
    return CHECKS


if __name__ == "__main__":
    main()