#!/usr/bin/env python3
"""build_visibility.py — S5: sensor visibility for LiDAR + radar.

The camera coverage map stops at thermal/rgb. lidar_cluster and radar_CFAR →
panel association need the same answer for the other two spatial sensors. Derived
from the twin geometry + the same data-driven beam grid the lidar stream uses:

  LiDAR-01 : same rays as sim_spec.lidar_sim → nearest hit per ray → rays hitting
             a panel count for that panel (true occlusion)
  RADAR-01 : frustum test on a 3×3 grid of panel sample points (azimuth · elevation ·
             range from the radar intrinsics)

Output: solar_block/sim/sensor_visibility.yaml
"""

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import yaml

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the shared modules importable ---
for sub in ("09_coverage", "10_sim_spec", "12_sim_thermal"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_thermal_stream as th

OUT_FILE = ROOT / "sim" / "sensor_visibility.yaml"


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


def main() -> None:
    ctx = th.load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    poses = ctx["poses"]
    L, Wd = [float(v) for v in site_spec["array"]["panel"]["dims_m"]]
    panel_ids = sorted(p for p in poses if p.startswith("P-"))

    # ---------------- LiDAR: nearest-hit ray cast ----------------
    intr = site_spec["sensors"]["intrinsics"]["lidar"]
    lidar_id = site_spec["sensors"]["lidar"][0]
    hfov, vfov = float(intr["hfov_deg"]), float(intr["vfov_deg"])
    rmin, rmax = [float(v) for v in intr["range_m"]]
    step_az = float(sim_spec["lidar_sim"]["azimuth_step_deg"])
    step_el = float(sim_spec["lidar_sim"]["elevation_step_deg"])

    t, r = poses[lidar_id]
    origin = np.array(t, dtype=np.float64)
    rot = np.array(r, dtype=np.float64)
    azs = np.radians(np.arange(0.0, hfov, step_az))
    els = np.radians(np.arange(-vfov / 2.0, vfov / 2.0 + 1e-9, step_el))
    A, E = np.meshgrid(azs, els)
    az = A.ravel()
    el = E.ravel()
    local = np.stack([np.cos(el) * np.cos(az),
                      np.cos(el) * np.sin(az),
                      np.sin(el)], axis=1)
    dirs = local @ rot.T

    quads = []
    for pid in panel_ids:
        tp, rp = poses[pid]
        tp = np.array(tp, dtype=np.float64)
        rp = np.array(rp, dtype=np.float64)
        corners = [tp + rp @ np.array([x, y, 0.0]) for x, y in
                   ((0.0, 0.0), (L, 0.0), (L, Wd), (0.0, Wd))]
        w0 = corners[0]
        e1 = corners[1] - w0
        e2 = corners[3] - w0
        quads.append((pid, w0, e1, e2, np.cross(e1, e2)))

    best_t = np.full(dirs.shape[0], np.inf)
    best_pid = np.full(dirs.shape[0], "", dtype=object)
    for (pid, w0, e1, e2, n) in quads:
        with np.errstate(divide="ignore", invalid="ignore"):
            denom = dirs @ n
            numer = float(np.dot(w0 - origin, n))
            tt = numer / denom
            p = origin[None, :] + tt[:, None] * dirs
            u = ((p - w0) @ e1) / float(np.dot(e1, e1))
            v = ((p - w0) @ e2) / float(np.dot(e2, e2))
        ok = ((np.abs(denom) > 1e-9) & (tt > 0) & (u >= 0) & (u <= 1) & (v >= 0) & (v <= 1))
        better = ok & (tt < best_t)
        best_t = np.where(better, tt, best_t)
        best_pid = np.where(better, pid, best_pid)

    dz = dirs[:, 2]
    with np.errstate(divide="ignore", invalid="ignore"):
        t_ground = np.where(dz < -1e-9, -origin[2] / dz, np.inf)
    ground_better = t_ground < best_t
    in_range = np.isfinite(best_t) & (best_t >= rmin) & (best_t <= rmax)
    panel_hit = in_range & (~ground_better) & (best_pid != "")

    counts = {pid: int(np.sum(panel_hit & (best_pid == pid))) for pid in panel_ids}
    lidar_out = {
        "frame": lidar_id,
        "rays": int(dirs.shape[0]),
        "panels": {pid: {"rays": counts[pid], "visible": counts[pid] > 0} for pid in panel_ids},
        "visible_count": sum(1 for v in counts.values() if v > 0),
    }

    # ---------------- RADAR: 3x3 frustum grid ----------------
    rintr = site_spec["sensors"]["intrinsics"]["radar"]
    radar_id = site_spec["sensors"]["radar"][0]
    rhfov, rvfov = float(rintr["hfov_deg"]), float(rintr["vfov_deg"])
    rr_min, rr_max = [float(v) for v in rintr["range_m"]]
    rt, rr = poses[radar_id]
    rpos = np.array(rt, dtype=np.float64)
    rrot = np.array(rr, dtype=np.float64)
    fwd = rrot[:, 0]
    left = rrot[:, 1]
    up = rrot[:, 2]

    grid = [(i / 2.0, j / 2.0) for i in range(3) for j in range(3)]
    fracs = {}
    for pid in panel_ids:
        tp, rp = poses[pid]
        tp = np.array(tp, dtype=np.float64)
        rp = np.array(rp, dtype=np.float64)
        hit = 0
        for gx, gy in grid:
            p = tp + rp @ np.array([gx * L, gy * Wd, 0.0])
            d = p - rpos
            rng = float(np.linalg.norm(d))
            if not (rr_min <= rng <= rr_max):
                continue
            azd = math.degrees(math.atan2(float(d @ left), float(d @ fwd)))
            eld = math.degrees(math.asin(float(d @ up) / rng))
            if abs(azd) <= rhfov / 2.0 and abs(eld) <= rvfov / 2.0:
                hit += 1
        fracs[pid] = hit / 9.0

    radar_out = {
        "frame": radar_id,
        "grid": "3x3",
        "panels": {pid: {"fraction": round(fracs[pid], 4), "visible": fracs[pid] > 0}
                   for pid in panel_ids},
        "visible_count": sum(1 for v in fracs.values() if v > 0),
    }

    doc = {
        "kind": "sensor_visibility",
        "spec_version": site_lock["version"],
        "spec_hash": site_lock["hash"],
        "sim_version": sim_spec["version"],
        "sim_spec_hash": sim_lock["hash"],
        "lidar": {lidar_id: lidar_out},
        "radar": {radar_id: radar_out},
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    OUT_FILE.write_text(yaml.safe_dump(doc, sort_keys=False))
    print(f"✔ LiDAR {lidar_id}: {lidar_out['visible_count']} / {len(panel_ids)} panels visible")
    print(f"✔ radar {radar_id}: {radar_out['visible_count']} / {len(panel_ids)} panels visible")
    print(f"✔ wrote {OUT_FILE.relative_to(ROOT)}")
    print(f"\n✔ SENSOR VISIBILITY BUILT — {sim_spec['sim_id']} {sim_spec['version']}")


if __name__ == "__main__":
    main()