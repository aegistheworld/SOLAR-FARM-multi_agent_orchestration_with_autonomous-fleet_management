#!/usr/bin/env python3
"""build_radar_stream.py — micro-step 2.5b: the simulated radar stream.

RADAR-01 (gate watch, faces +x = north into the block) emits a detection list
every `sampling_interval_s.radar` seconds:

  - static clutter: fixed reflectors from sim_spec.radar_sim.static_clutter
  - moving target: the intruder event from truth.jsonl — position from the gate
    centre along the approach side at d(t) = max(0, from_m − speed × (t − start));
    reported only when it falls inside the radar FOV and range
  - range noise σ and azimuth noise σ from the spec noise model
  - detections are relative to the radar frame: range_m, azimuth_deg
    (0 = forward, + = left), range_rate_mps
  - seed = sim seed + tick → same bytes every run

Output:
  solar_block/sim/out/radar/detections.jsonl   header + one line per tick
"""

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the shared modules importable ---
for sub in ("10_sim_spec", "09_coverage", "12_sim_thermal"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_thermal_stream as th

OUT_DIR = ROOT / "sim" / "out" / "radar"
OUT_FILE = OUT_DIR / "detections.jsonl"
SENSOR = "RADAR-01"

# outward unit vector (world XY) for each gate side — a compass convention, not data
SIDE_OUTWARD = {
    "south": (0.0, -1.0),
    "north": (0.0, 1.0),
    "east": (1.0, 0.0),
    "west": (-1.0, 0.0),
}


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


class RadarRenderer:
    """Renders radar detection lists from the locked inputs — deterministic per seed."""

    def __init__(self, sim_spec, site_spec, poses, truth, clock):
        self.clock = clock
        intr = site_spec["sensors"]["intrinsics"]["radar"]
        self.hfov = float(intr["hfov_deg"])
        self.rmin, self.rmax = [float(v) for v in intr["range_m"]]
        self.sigma_r = float(intr["noise"]["sigma_range_m"])
        self.sigma_az = float(intr["noise"]["sigma_azimuth_deg"])
        self.seed = int(sim_spec["seed"])
        self.clutter = list(sim_spec["radar_sim"]["static_clutter"])

        # --- radar pose: world XY position + forward/left axes ---
        t, r = poses[SENSOR]
        self.pos = np.array(t[:2], dtype=np.float64)
        rot = np.array(r, dtype=np.float64)
        self.forward = rot[:2, 0]
        self.left = rot[:2, 1]

        # --- the gate + the approach direction (from sim spec) ---
        gate = site_spec["block"]["gate"]
        self.gate = np.array(poses[gate["id"]][0][:2], dtype=np.float64)
        outward = np.array(SIDE_OUTWARD[gate["side"]], dtype=np.float64)
        self.start_dir = -outward if sim_spec["intruder"]["approach_side"] == "inside" else outward

        # --- the intruder truth record (one intruder event) ---
        intr_evs = [e for e in truth[1:] if e["class"] == "intruder"]
        self.intruder = intr_evs[0] if intr_evs else None

    def _intruder_at(self, tick: int):
        """Expected (range, azimuth, range_rate) or None if outside FOV/range."""
        ev = self.intruder
        if ev is None or not (ev["start_tick"] <= tick < ev["end_tick"]):
            return None
        sig = ev["signature"]
        speed = float(sig["approach_speed_mps"])
        d = max(0.0, float(sig["approach_from_m"]) - speed * (tick - ev["start_tick"]) * self.clock.tick_s)
        pos = self.gate + self.start_dir * d
        dv = pos - self.pos
        rng = float(np.hypot(dv[0], dv[1]))
        az = math.degrees(math.atan2(float(dv @ self.left), float(dv @ self.forward)))
        if not (self.rmin <= rng <= self.rmax and abs(az) <= self.hfov / 2.0):
            return None
        u = dv / rng
        vel = (-self.start_dir) * (speed if d > 0.0 else 0.0)
        return rng, az, float(vel @ u)

    def render(self, tick: int) -> list:
        """Detection list for one tick: clutter + (when visible) the intruder."""
        rng = np.random.default_rng([self.seed, 1, int(tick)])
        dets = []
        # static clutter: fixed reflectors + range/azimuth noise
        for c in self.clutter:
            dets.append({
                "range_m": round(float(c["range_m"]) + float(rng.normal(0.0, self.sigma_r)), 3),
                "azimuth_deg": round(float(c["azimuth_deg"]) + float(rng.normal(0.0, self.sigma_az)), 3),
                "range_rate_mps": float(c["range_rate_mps"]),
            })
        # moving target
        exp = self._intruder_at(tick)
        if exp is not None:
            r_range, r_az, r_rr = exp
            dets.append({
                "range_m": round(r_range + float(rng.normal(0.0, self.sigma_r)), 3),
                "azimuth_deg": round(r_az + float(rng.normal(0.0, self.sigma_az)), 3),
                "range_rate_mps": round(r_rr, 3),
            })
        return dets


def load_inputs() -> dict:
    """Load + verify every locked input, including the radar data blocks."""
    ctx = th.load_inputs()
    if "radar_sim" not in ctx["sim_spec"]:
        abort("sim_spec has no radar_sim block (needs sim spec v0.4+)")
    if "approach_side" not in ctx["sim_spec"]["intruder"]:
        abort("sim_spec intruder has no approach_side (needs sim spec v0.5)")
    return ctx


def main() -> None:
    ctx = load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    clock = ctx["clock"]
    print(f"✔ locks verified — sim {sim_spec['version']} · site {site_lock['version']} {site_lock['hash'][:12]}…")

    renderer = RadarRenderer(sim_spec, site_spec, ctx["poses"], ctx["truth"], clock)
    interval = int(sim_spec["sampling_interval_s"]["radar"])
    ticks = clock.sample_ticks(interval)

    rows = []
    intr_visible = 0
    for tick in ticks:
        dets = renderer.render(tick)
        if len(dets) > len(renderer.clutter):
            intr_visible += 1
        rows.append({
            "tick": int(tick),
            "t": clock.seconds(tick),
            "hour": round(clock.hour_of_day(tick), 6),
            "detections": dets,
        })

    header = {
        "kind": "header",
        "sim_id": sim_spec["sim_id"], "sim_version": sim_spec["version"],
        "sim_spec_hash": sim_lock["hash"],
        "site_id": site_spec["site_id"],
        "spec_version": site_lock["version"], "spec_hash": site_lock["hash"],
        "seed": int(sim_spec["seed"]),
        "tick_s": clock.tick_s, "interval_s": interval,
        "sensor": SENSOR,
        "clutter_count": len(renderer.clutter),
        "tick_count": len(rows),
        "intruder_ticks": intr_visible,
        "truth_hash": th.truth_file_hash(),
        "dataset_fingerprint": th.dataset_fingerprint(sim_spec, sim_lock["hash"]),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text("\n".join([json.dumps(header)] + [json.dumps(x) for x in rows]) + "\n")
    print(f"✔ {len(rows)} radar ticks written (clutter {len(renderer.clutter)} · intruder visible {intr_visible} ticks)")
    print(f"✔ file: {OUT_FILE.relative_to(ROOT)}")
    print(f"\n✔ RADAR STREAM BUILT — {sim_spec['sim_id']} {sim_spec['version']} · {len(rows)} ticks")


if __name__ == "__main__":
    main()