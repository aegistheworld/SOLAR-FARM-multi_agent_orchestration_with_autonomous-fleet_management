#!/usr/bin/env python3
"""build_rgb_stream.py — micro-step 2.4: the simulated RGB stream.

For every RGB camera (RGB-01 … RGB-06) and every sample tick of the locked sim
window it renders one 1080 x 1920 colour image (uint8, 0-255):

  - background = ground_rgb from sim_spec rgb_appearance
  - every panel in the camera's coverage map is projected (same convention as
    thermal/coverage: camera looks along local +x) and painted with panel_rgb
  - an active truth event blends the panel patch toward that class's fault_tint:
      colour = panel × (1 - severity) + tint × severity
    (hotspot has tint null → thermal-only, invisible in RGB)
  - per-pixel luminance noise with sigma_luma from the spec noise model is added
  - RNG seeded from sim seed + camera index + tick → same bytes every run

Output:
  solar_block/sim/out/rgb/<camera>/tick_<nnnn>.npy    uint8 (1080, 1920, 3)
  solar_block/sim/out/rgb/index.jsonl                 header + one line per frame
"""

import hashlib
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
for sub in ("09_coverage", "10_sim_spec", "12_sim_thermal"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_coverage_map as cov
import build_thermal_stream as th     # camera_basis, project, interp, load_inputs
from sim_clock import SimClock

OUT_DIR = ROOT / "sim" / "out" / "rgb"
INDEX = OUT_DIR / "index.jsonl"


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


def quad_world(pose, local_pts):
    """Local panel XY points → world points (anchor = panel south-west corner)."""
    t, r = pose
    return [cov.vec_add(t, cov.mat_vec(r, [p[0], p[1], 0.0])) for p in local_pts]


def panel_local(L, Wd):
    """The 4 panel corners in local panel XY."""
    return ((0.0, 0.0), (L, 0.0), (L, Wd), (0.0, Wd))


def patch_local(L, Wd, area_frac):
    """Centred rectangle whose area = area_frac × panel area (side scale √area_frac)."""
    s = math.sqrt(float(area_frac))
    hx, hy = L * s / 2.0, Wd * s / 2.0
    cx, cy = L / 2.0, Wd / 2.0
    return ((cx - hx, cy - hy), (cx + hx, cy - hy), (cx + hx, cy + hy), (cx - hx, cy + hy))


def fill_mask(img, pts, colour):
    """Fill a convex quad (4 (x, y) pixel points) in an RGB float image with a colour."""
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0 = max(0, int(math.floor(min(xs))))
    x1 = min(img.shape[1] - 1, int(math.ceil(max(xs))))
    y0 = max(0, int(math.floor(min(ys))))
    y1 = min(img.shape[0] - 1, int(math.ceil(max(ys))))
    if x1 < x0 or y1 < y0:
        return 0
    # polygon orientation from the shoelace area — all edges must agree with it
    area = 0.0
    for i in range(4):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % 4]
        area += ax * by - bx * ay
    sign = 1.0 if area > 0 else -1.0
    yy, xx = np.mgrid[y0:y1 + 1, x0:x1 + 1]
    px = xx + 0.5
    py = yy + 0.5
    inside = np.ones(px.shape, dtype=bool)
    for i in range(4):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % 4]
        ex, ey = bx - ax, by - ay
        inside &= (sign * (ex * (py - ay) - ey * (px - ax))) >= 0.0
    img[y0:y1 + 1, x0:x1 + 1][inside] = colour
    return int(inside.sum())


class RgbRenderer:
    """Renders RGB frames from the locked inputs — deterministic per seed."""

    def __init__(self, sim_spec, site_spec, poses, coverage, events_by_panel, clock):
        self.poses = poses
        self.coverage = coverage
        self.events_by_panel = events_by_panel
        self.clock = clock
        self.intr = site_spec["sensors"]["intrinsics"]["rgb"]
        self.W, self.H = [int(v) for v in self.intr["resolution_px"]]
        self.sigma = float(self.intr["noise"]["sigma_luma"])
        self.L, self.Wd = [float(v) for v in site_spec["array"]["panel"]["dims_m"]]
        self.cams = list(site_spec["sensors"]["rgb"])
        self.seed = int(sim_spec["seed"])
        app = sim_spec["rgb_appearance"]
        self.ground = np.array(app["ground_rgb"], dtype=np.float32)
        self.panel = np.array(app["panel_rgb"], dtype=np.float32)
        self.tints = {k: (None if v is None else np.array(v, dtype=np.float32))
                      for k, v in app["fault_tint"].items()}

    def render(self, cam_index: int, tick: int) -> np.ndarray:
        """Render one frame for camera #cam_index at the given tick (uint8 RGB)."""
        cam_id = self.cams[cam_index]
        visible = sorted(self.coverage["cameras"][cam_id]["coverage"])
        cam = th.camera_basis(self.poses[cam_id])

        # background: gravel ground
        img = np.empty((self.H, self.W, 3), dtype=np.float32)
        img[:] = self.ground

        # project every visible panel, then paint far → near (painter's algorithm)
        entries = []
        for pid in visible:
            pose = self.poses[pid]
            quad = quad_world(pose, panel_local(self.L, self.Wd))
            pts = [th.project(cam, self.intr, p, self.W, self.H) for p in quad]
            if any(p is None for p in pts):
                continue
            cx = sum(p[0] for p in quad) / 4.0
            cy = sum(p[1] for p in quad) / 4.0
            cz = sum(p[2] for p in quad) / 4.0
            dist = math.dist(cam[0], [cx, cy, cz])
            entries.append((dist, pid, pts))
        entries.sort(reverse=True)

        for _dist, pid, pts in entries:
            fill_mask(img, pts, self.panel)
            for ev in self.events_by_panel.get(pid, []):
                if ev["start_tick"] <= tick < ev["end_tick"]:
                    tint = self.tints.get(ev["class"])
                    if tint is None:
                        continue                      # hotspot → thermal only
                    a = float(ev["severity"])
                    colour = self.panel * (1.0 - a) + tint * a
                    pq = quad_world(self.poses[pid], patch_local(self.L, self.Wd, ev["signature"]["area_frac"]))
                    ppts = [th.project(cam, self.intr, p, self.W, self.H) for p in pq]
                    if all(p is not None for p in ppts):
                        fill_mask(img, ppts, colour)

        # deterministic per-frame luminance noise, then clip into 0-255
        rng = np.random.default_rng([self.seed, cam_index, int(tick)])
        noise = rng.normal(0.0, self.sigma, size=(self.H, self.W)).astype(np.float32)
        img += noise[..., None]
        img = np.clip(np.rint(img), 0.0, 255.0)
        return img.astype(np.uint8)


def load_inputs() -> dict:
    """Load + verify every locked input, including the rgb appearance block."""
    ctx = th.load_inputs()          # verifies all locks + frames/baselines/coverage/truth
    if "rgb_appearance" not in ctx["sim_spec"]:
        abort("sim_spec has no rgb_appearance block (needs sim spec v0.2) — add it before building RGB")
    return ctx


def main() -> None:
    ctx = load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    clock = ctx["clock"]
    print(f"✔ locks verified — sim {sim_spec['version']} · site {site_lock['version']} {site_lock['hash'][:12]}…")

    renderer = RgbRenderer(sim_spec, site_spec, ctx["poses"], ctx["coverage"], ctx["events_by_panel"], clock)
    interval = int(sim_spec["sampling_interval_s"]["rgb"])
    ticks = clock.sample_ticks(interval)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    frames = []
    for ci, cam_id in enumerate(renderer.cams):
        cam_dir = OUT_DIR / cam_id
        cam_dir.mkdir(parents=True, exist_ok=True)
        visible = sorted(ctx["coverage"]["cameras"][cam_id]["coverage"])
        for tick in ticks:
            img = renderer.render(ci, tick)
            name = f"tick_{tick:04d}.npy"
            np.save(cam_dir / name, img)
            active = sorted({ev["event_id"] for pid in visible
                             for ev in ctx["events_by_panel"].get(pid, [])
                             if ev["start_tick"] <= tick < ev["end_tick"]})
            frames.append({
                "camera": cam_id,
                "tick": int(tick),
                "t": clock.seconds(tick),
                "hour": round(clock.hour_of_day(tick), 6),
                "file": f"rgb/{cam_id}/{name}",
                "shape": [renderer.H, renderer.W, 3],
                "dtype": "uint8",
                "panels_visible": len(visible),
                "events": active,
            })

    header = {
        "kind": "header",
        "sim_id": sim_spec["sim_id"], "sim_version": sim_spec["version"],
        "sim_spec_hash": sim_lock["hash"],
        "site_id": site_spec["site_id"],
        "spec_version": site_lock["version"], "spec_hash": site_lock["hash"],
        "seed": int(sim_spec["seed"]),
        "tick_s": clock.tick_s, "interval_s": interval,
        "cameras": renderer.cams, "ticks": [int(t) for t in ticks],
        "frame_count": len(frames),
        "truth_hash": th.truth_file_hash(),
        "dataset_fingerprint": th.dataset_fingerprint(sim_spec, sim_lock["hash"]),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    INDEX.write_text("\n".join([json.dumps(header)] + [json.dumps(x) for x in frames]) + "\n")
    print(f"✔ {len(frames)} RGB frames written ({len(renderer.cams)} cameras × {len(ticks)} ticks)")
    print(f"✔ index: {INDEX.relative_to(ROOT)}")
    print(f"\n✔ RGB STREAM BUILT — {sim_spec['sim_id']} {sim_spec['version']} · {len(frames)} frames")


if __name__ == "__main__":
    main()