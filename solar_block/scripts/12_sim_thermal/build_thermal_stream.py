#!/usr/bin/env python3
"""build_thermal_stream.py — micro-step 2.3: the simulated thermal stream.

For every thermal camera (TH-01 … TH-06) and every sample tick of the locked
sim window it renders one 512 x 640 temperature image in °C:

  - background = ambient temperature from the baseline curve at the sim hour
  - every panel in this camera's coverage map is projected with the same camera
    convention as build_coverage_map.py (camera looks along its local +x) and
    painted with its expected temperature at that hour
  - an active truth event adds its signed delta_temp_c on a centred patch whose
    area is area_frac of the panel
  - per-pixel Gaussian noise with sigma from the spec noise model is added
  - the RNG is seeded from sim seed + camera index + tick → same bytes every run

Output:
  solar_block/sim/out/thermal/<camera>/tick_<nnnn>.npy   float16 °C
  solar_block/sim/out/thermal/index.jsonl                header + one line per frame
"""

import hashlib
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

# --- make the coverage geometry + the shared clock importable ---
sys.path.insert(0, str(ROOT / "scripts" / "09_coverage"))
sys.path.insert(0, str(ROOT / "scripts" / "10_sim_spec"))

import build_coverage_map as cov          # rpy math, world_poses, vec_add, mat_vec
from sim_clock import SimClock, load_sim_spec, parse_hour

CONFIG = ROOT / "config"
SITE_SPEC = CONFIG / "site_spec.yaml"
SITE_LOCK = CONFIG / "site_spec.lock"
FRAMES = CONFIG / "frames.yaml"
BASELINES = CONFIG / "panel_baselines.json"
COVERAGE = CONFIG / "coverage_map.yaml"
SIM_LOCK = ROOT / "sim" / "sim_spec.lock"
TRUTH = ROOT / "sim" / "truth" / "truth.jsonl"
OUT_DIR = ROOT / "sim" / "out" / "thermal"
INDEX = OUT_DIR / "index.jsonl"


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


def canonical_hash(obj: dict) -> str:
    """sha256 of canonical JSON — the same rule the sim lock uses."""
    blob = json.dumps(obj, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def site_spec_hash(spec: dict) -> str:
    """sha256 of the site spec without its 'versioning' block (same as the lock)."""
    body = {k: v for k, v in spec.items() if k != "versioning"}
    blob = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def truth_file_hash() -> str:
    """sha256 of sim/truth/truth.jsonl bytes — the exact truth these streams encode."""
    return hashlib.sha256((ROOT / "sim" / "truth" / "truth.jsonl").read_bytes()).hexdigest()


def dataset_fingerprint(sim_spec: dict, sim_hash: str) -> str:
    """Short stable id of the dataset: sim spec hash + seed + window."""
    body = f"{sim_hash}|{sim_spec['seed']}|{sim_spec['clock']['duration_s']}"
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def interp(curve: list, key: str, hour: float) -> float:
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


def camera_basis(pose):
    """(position, forward, left, up) of a camera — it looks along local +x."""
    t, r = pose
    forward = [r[0][0], r[1][0], r[2][0]]
    left = [r[0][1], r[1][1], r[2][1]]
    up = [r[0][2], r[1][2], r[2][2]]
    return t, forward, left, up


def project(cam, intr, point, W, H):
    """Project a world point to (px, py) in the image, or None if behind the camera."""
    t, forward, left, up = cam
    d = [point[0] - t[0], point[1] - t[1], point[2] - t[2]]
    fwd = d[0] * forward[0] + d[1] * forward[1] + d[2] * forward[2]
    if fwd <= 0.0:
        return None
    x = -(d[0] * left[0] + d[1] * left[1] + d[2] * left[2])   # camera right = -left (real camera view)
    y = d[0] * up[0] + d[1] * up[1] + d[2] * up[2]
    th = math.tan(math.radians(float(intr["hfov_deg"])) / 2.0)
    tv = math.tan(math.radians(float(intr["vfov_deg"])) / 2.0)
    nx = x / (fwd * th)
    ny = y / (fwd * tv)
    px = (nx + 1.0) * 0.5 * (W - 1)
    py = (1.0 - ny) * 0.5 * (H - 1)
    return px, py


def fill_quad(img, pts, value):
    """Fill a convex quad (4 (x, y) pixel points) in a 2-D float image."""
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
    img[y0:y1 + 1, x0:x1 + 1][inside] = value
    return int(inside.sum())


class ThermalRenderer:
    """Renders thermal frames from the locked inputs — deterministic per seed."""

    def __init__(self, sim_spec, site_spec, poses, coverage, baselines, events_by_panel, clock):
        self.poses = poses
        self.coverage = coverage
        self.baselines = baselines
        self.events_by_panel = events_by_panel
        self.clock = clock
        self.intr = site_spec["sensors"]["intrinsics"]["thermal"]
        self.W, self.H = [int(v) for v in self.intr["resolution_px"]]
        self.sigma = float(self.intr["noise"]["sigma_c"])
        self.tmin, self.tmax = [float(v) for v in self.intr["temperature_range_c"]]
        self.L, self.Wd = [float(v) for v in site_spec["array"]["panel"]["dims_m"]]
        self.cams = list(site_spec["sensors"]["thermal"])
        self.seed = int(sim_spec["seed"])

    def _quad(self, pose, local_pts):
        """Local panel XY points → world points (anchor = panel south-west corner)."""
        t, r = pose
        return [cov.vec_add(t, cov.mat_vec(r, [p[0], p[1], 0.0])) for p in local_pts]

    def _panel_quad(self, pose):
        """The 4 panel corners in world space."""
        return self._quad(pose, [(0.0, 0.0), (self.L, 0.0), (self.L, self.Wd), (0.0, self.Wd)])

    def _patch_quad(self, pose, area_frac):
        """Centred rectangle whose area = area_frac × panel area."""
        s = math.sqrt(float(area_frac))
        hx = self.L * s / 2.0
        hy = self.Wd * s / 2.0
        cx = self.L / 2.0
        cy = self.Wd / 2.0
        return self._quad(pose, [(cx - hx, cy - hy), (cx + hx, cy - hy),
                                 (cx + hx, cy + hy), (cx - hx, cy + hy)])

    def render(self, cam_index: int, tick: int) -> np.ndarray:
        """Render one frame for camera #cam_index at the given tick (float16 °C)."""
        cam_id = self.cams[cam_index]
        hour = self.clock.hour_of_day(tick)
        visible = sorted(self.coverage["cameras"][cam_id]["coverage"])
        cam = camera_basis(self.poses[cam_id])

        # background: ambient temperature at this sim hour
        any_curve = self.baselines["baselines"][visible[0]]["curve"]
        ambient = interp(any_curve, "ambient_c", hour)
        img = np.full((self.H, self.W), ambient, dtype=np.float32)

        # project every visible panel, then paint far → near (painter's algorithm)
        entries = []
        for pid in visible:
            pose = self.poses[pid]
            quad = self._panel_quad(pose)
            pts = [project(cam, self.intr, p, self.W, self.H) for p in quad]
            if any(p is None for p in pts):
                continue
            cx = sum(p[0] for p in quad) / 4.0
            cy = sum(p[1] for p in quad) / 4.0
            cz = sum(p[2] for p in quad) / 4.0
            dist = math.dist(cam[0], [cx, cy, cz])
            entries.append((dist, pid, pts))
        entries.sort(reverse=True)

        for _dist, pid, pts in entries:
            curve = self.baselines["baselines"][pid]["curve"]
            base = interp(curve, "expected_panel_c", hour)
            fill_quad(img, pts, base)
            for ev in self.events_by_panel.get(pid, []):
                if ev["start_tick"] <= tick < ev["end_tick"]:
                    delta = ev["signature"].get("delta_temp_c")
                    if delta is not None:
                        pq = self._patch_quad(self.poses[pid], ev["signature"]["area_frac"])
                        ppts = [project(cam, self.intr, p, self.W, self.H) for p in pq]
                        if all(p is not None for p in ppts):
                            fill_quad(img, ppts, base + float(delta))

        # deterministic per-frame noise, then clip to the sensor range
        rng = np.random.default_rng([self.seed, cam_index, int(tick)])
        img += rng.normal(0.0, self.sigma, size=img.shape).astype(np.float32)
        img = np.clip(img, self.tmin, self.tmax)
        return img.astype(np.float16)


def load_inputs() -> dict:
    """Load + verify every locked input this stream depends on."""
    sim_spec = load_sim_spec()
    sim_lock = json.loads(SIM_LOCK.read_text())
    if canonical_hash(sim_spec) != sim_lock["hash"]:
        abort("sim spec drifted from its lock — re-lock before building streams")

    site_spec = yaml.safe_load(SITE_SPEC.read_text())
    site_lock = json.loads(SITE_LOCK.read_text())
    if site_spec_hash(site_spec) != site_lock["hash"]:
        abort("site spec drifted from its lock")
    if sim_spec["twin"]["spec_hash"] != site_lock["hash"]:
        abort("sim spec twin binding does not match the site lock")

    frames_doc = yaml.safe_load(FRAMES.read_text())
    if frames_doc.get("spec_hash") != site_lock["hash"]:
        abort("frames.yaml was built from a different spec")
    baselines = json.loads(BASELINES.read_text())
    if baselines.get("spec_hash") != site_lock["hash"]:
        abort("panel_baselines.json was built from a different spec")
    coverage = yaml.safe_load(COVERAGE.read_text())
    if coverage.get("spec_hash") != site_lock["hash"]:
        abort("coverage_map.yaml was built from a different spec")
    truth = [json.loads(l) for l in TRUTH.read_text().splitlines() if l.strip()]
    if truth[0].get("sim_spec_hash") != sim_lock["hash"]:
        abort("truth.jsonl was built from a different sim spec")

    _by_name, poses = cov.world_poses(frames_doc)
    events_by_panel = {}
    for ev in truth[1:]:
        if ev["class"] != "intruder":
            events_by_panel.setdefault(ev["panel"], []).append(ev)

    return {
        "sim_spec": sim_spec, "sim_lock": sim_lock,
        "site_spec": site_spec, "site_lock": site_lock,
        "poses": poses, "coverage": coverage,
        "baselines": baselines, "truth": truth,
        "events_by_panel": events_by_panel,
        "clock": SimClock(sim_spec),
    }


def main() -> None:
    ctx = load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    clock = ctx["clock"]
    print(f"✔ locks verified — sim {sim_spec['version']} · site {site_lock['version']} {site_lock['hash'][:12]}…")

    renderer = ThermalRenderer(sim_spec, site_spec, ctx["poses"], ctx["coverage"],
                               ctx["baselines"], ctx["events_by_panel"], clock)
    interval = int(sim_spec["sampling_interval_s"]["thermal"])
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
                "file": f"thermal/{cam_id}/{name}",
                "shape": [renderer.H, renderer.W],
                "dtype": "float16",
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
        "truth_hash": truth_file_hash(),
        "dataset_fingerprint": dataset_fingerprint(sim_spec, sim_lock["hash"]),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    INDEX.write_text("\n".join([json.dumps(header)] + [json.dumps(x) for x in frames]) + "\n")
    print(f"✔ {len(frames)} thermal frames written ({len(renderer.cams)} cameras × {len(ticks)} ticks)")
    print(f"✔ index: {INDEX.relative_to(ROOT)}")
    print(f"\n✔ THERMAL STREAM BUILT — {sim_spec['sim_id']} {sim_spec['version']} · {len(frames)} frames")


if __name__ == "__main__":
    main()