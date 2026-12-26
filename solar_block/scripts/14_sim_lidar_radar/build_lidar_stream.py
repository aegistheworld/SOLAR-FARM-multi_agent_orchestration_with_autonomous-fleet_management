#!/usr/bin/env python3
"""build_lidar_stream.py — micro-step 2.5a: the simulated LiDAR stream.

LIDAR-01 fires a full 360° scan every `sampling_interval_s.lidar` seconds:

  - beam grid from sim_spec.lidar_sim (azimuth step, elevation step) inside the
    lidar's vertical FOV from the spec intrinsics
  - every ray is intersected with the 40 panel quads and the ground plane; the
    nearest hit is the return (occlusion is exact — nearest hit wins)
  - range noise σ from the spec noise model is added along the ray
  - points are written in site_enu (world) coordinates, float32
  - seed = sim seed + tick → same bytes every run

Output:
  solar_block/sim/out/lidar/LIDAR-01/tick_<nnnn>.npy    float32 (N, 3)
  solar_block/sim/out/lidar/index.jsonl                 header + one line per frame
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the shared modules importable ---
for sub in ("09_coverage", "10_sim_spec", "12_sim_thermal"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_thermal_stream as th

OUT_DIR = ROOT / "sim" / "out" / "lidar"
INDEX = OUT_DIR / "index.jsonl"
SENSOR = "LIDAR-01"


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


class LidarRenderer:
    """One scan geometry for LIDAR-01; render(tick) adds range noise."""

    def __init__(self, sim_spec, site_spec, poses, clock):
        self.poses = poses
        self.clock = clock
        intr = site_spec["sensors"]["intrinsics"]["lidar"]
        self.hfov = float(intr["hfov_deg"])
        self.vfov = float(intr["vfov_deg"])
        self.rmin, self.rmax = [float(v) for v in intr["range_m"]]
        self.sigma = float(intr["noise"]["sigma_range_m"])
        self.L, self.Wd = [float(v) for v in site_spec["array"]["panel"]["dims_m"]]
        self.seed = int(sim_spec["seed"])
        ls = sim_spec["lidar_sim"]
        az_step = float(ls["azimuth_step_deg"])
        el_step = float(ls["elevation_step_deg"])

        # --- lidar pose in the world ---
        t, r = poses[SENSOR]
        self.origin = np.array(t, dtype=np.float64)
        rot = np.array(r, dtype=np.float64)

        # --- beam directions: lidar local → world (same +x convention as the cameras) ---
        azs = np.radians(np.arange(0.0, self.hfov, az_step))
        els = np.radians(np.arange(-self.vfov / 2.0, self.vfov / 2.0 + 1e-9, el_step))
        A, E = np.meshgrid(azs, els)
        az = A.ravel()
        el = E.ravel()
        local = np.stack([np.cos(el) * np.cos(az),
                          np.cos(el) * np.sin(az),
                          np.sin(el)], axis=1)
        self.dirs = local @ rot.T          # rows: world-space unit directions

        # --- the 40 panel quads in world space ---
        quads = []
        for pid in sorted(poses):
            if not pid.startswith("P-"):
                continue
            tp, rp = poses[pid]
            tp = np.array(tp, dtype=np.float64)
            rp = np.array(rp, dtype=np.float64)
            corners = [tp + rp @ np.array([x, y, 0.0]) for x, y in
                       ((0.0, 0.0), (self.L, 0.0), (self.L, self.Wd), (0.0, self.Wd))]
            w0 = corners[0]
            e1 = corners[1] - w0
            e2 = corners[3] - w0
            n = np.cross(e1, e2)
            quads.append((w0, e1, e2, n))

        # --- nearest hit per ray: first the panels, then the ground plane z = 0 ---
        n_rays = self.dirs.shape[0]
        best_t = np.full(n_rays, np.inf)
        for (w0, e1, e2, n) in quads:
            with np.errstate(divide="ignore", invalid="ignore"):
                denom = self.dirs @ n
                numer = float(np.dot(w0 - self.origin, n))
                t = numer / denom
                p = self.origin[None, :] + t[:, None] * self.dirs
                u = ((p - w0) @ e1) / float(np.dot(e1, e1))
                v = ((p - w0) @ e2) / float(np.dot(e2, e2))
            ok = ((np.abs(denom) > 1e-9) & (t > 0) &
                  (u >= 0.0) & (u <= 1.0) & (v >= 0.0) & (v <= 1.0))
            best_t = np.where(ok & (t < best_t), t, best_t)

        # ground plane z = 0 (downward rays only), nearest-hit rule applies
        dz = self.dirs[:, 2]
        down = dz < -1e-9
        with np.errstate(divide="ignore", invalid="ignore"):
            t_ground = np.where(down, -self.origin[2] / dz, np.inf)
        best_t = np.where(t_ground < best_t, t_ground, best_t)

        # --- keep only real returns inside the sensor range ---
        self.valid = np.isfinite(best_t) & (best_t >= self.rmin) & (best_t <= self.rmax)
        self.best_t = best_t[self.valid]
        self.hit_dirs = self.dirs[self.valid]

    def render(self, tick: int) -> np.ndarray:
        """One scan at tick: nearest-hit distance + range noise → world points."""
        rng = np.random.default_rng([self.seed, 0, int(tick)])
        t_noisy = self.best_t + rng.normal(0.0, self.sigma, size=self.best_t.shape)
        pts = self.origin[None, :] + t_noisy[:, None] * self.hit_dirs
        return pts.astype(np.float32)


def load_inputs() -> dict:
    """Load + verify every locked input, including the lidar_sim block."""
    ctx = th.load_inputs()          # verifies all locks + frames/baselines/coverage/truth
    if "lidar_sim" not in ctx["sim_spec"]:
        abort("sim_spec has no lidar_sim block (needs sim spec v0.3)")
    return ctx


def main() -> None:
    ctx = load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    clock = ctx["clock"]
    print(f"✔ locks verified — sim {sim_spec['version']} · site {site_lock['version']} {site_lock['hash'][:12]}…")

    renderer = LidarRenderer(sim_spec, site_spec, ctx["poses"], clock)
    interval = int(sim_spec["sampling_interval_s"]["lidar"])
    ticks = clock.sample_ticks(interval)

    sensor_dir = OUT_DIR / SENSOR
    sensor_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for tick in ticks:
        pts = renderer.render(tick)
        name = f"tick_{tick:04d}.npy"
        np.save(sensor_dir / name, pts)
        frames.append({
            "sensor": SENSOR,
            "tick": int(tick),
            "t": clock.seconds(tick),
            "hour": round(clock.hour_of_day(tick), 6),
            "file": f"lidar/{SENSOR}/{name}",
            "points": int(pts.shape[0]),
            "dtype": "float32",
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
        "azimuth_step_deg": float(sim_spec["lidar_sim"]["azimuth_step_deg"]),
        "elevation_step_deg": float(sim_spec["lidar_sim"]["elevation_step_deg"]),
        "rays": int(renderer.dirs.shape[0]),
        "points_per_frame": int(renderer.best_t.shape[0]),
        "ticks": [int(t) for t in ticks],
        "frame_count": len(frames),
        "truth_hash": th.truth_file_hash(),
        "dataset_fingerprint": th.dataset_fingerprint(sim_spec, sim_lock["hash"]),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    INDEX.write_text("\n".join([json.dumps(header)] + [json.dumps(x) for x in frames]) + "\n")
    print(f"✔ {len(frames)} LiDAR scans written ({len(ticks)} ticks × 1 sensor)")
    print(f"✔ return points per scan: {renderer.best_t.shape[0]}")
    print(f"✔ index: {INDEX.relative_to(ROOT)}")
    print(f"\n✔ LIDAR STREAM BUILT — {sim_spec['sim_id']} {sim_spec['version']} · {len(frames)} scans")


if __name__ == "__main__":
    main()