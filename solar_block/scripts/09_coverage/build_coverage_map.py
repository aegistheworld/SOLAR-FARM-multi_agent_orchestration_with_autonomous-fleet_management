#!/usr/bin/env python3
"""
build_coverage_map.py — S2: which camera sees which panel.

For every camera in the locked spec (6 thermal + 6 RGB) and every one of the
40 panels:
  - take the camera's world pose from config/frames.yaml
  - take its field of view + range from the locked spec intrinsics
  - lay a 3 x 3 grid of sample points on the panel surface
  - count how many sample points fall inside the camera's frustum

Writes config/coverage_map.yaml. Nothing is hardcoded — poses come from
frames, FOV/range from the spec intrinsics, panel size from the spec array
block. Refuses to run if the spec, the lock and frames agree no more.
"""

import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import yaml

# --- project root: the folder that contains config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())

# --- all paths are relative to the project root ---
CONFIG = ROOT / "config"
SPEC_PATH = CONFIG / "site_spec.yaml"
LOCK_PATH = CONFIG / "site_spec.lock"
FRAMES_PATH = CONFIG / "frames.yaml"
OUT_PATH = CONFIG / "coverage_map.yaml"

# --- sampling grid on every panel: 3 x 3 = 9 sample points ---
GRID_X = 3
GRID_Y = 3
SAMPLE_COUNT = GRID_X * GRID_Y


def die(msg):
    """Print a fatal error and stop."""
    print(f"FATAL: {msg}")
    raise SystemExit(1)


def canonical_spec_hash(spec):
    """sha256 of the spec without its 'versioning' block — same rule as the lock script."""
    body = {k: v for k, v in spec.items() if k != "versioning"}
    blob = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def rpy_matrix(roll, pitch, yaw):
    """Rotation matrix of the site convention R = Rz(yaw) * Ry(pitch) * Rx(roll)."""
    cr, sr = math.cos(math.radians(roll)), math.sin(math.radians(roll))
    cp, sp = math.cos(math.radians(pitch)), math.sin(math.radians(pitch))
    cy, sy = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    return [
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp, cp * sr, cp * cr],
    ]


def mat_mul(a, b):
    """Multiply two 3x3 matrices."""
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def mat_vec(m, v):
    """Multiply a 3x3 matrix by a 3-vector."""
    return [
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    ]


def vec_add(a, b):
    """Add two 3-vectors."""
    return [a[0] + b[0], a[1] + b[1], a[2] + b[2]]


def world_poses(frames_doc):
    """Return (by_name, {frame name: (world position, world rotation)}) — every
    frame resolved by walking its parent chain."""
    by_name = {f["name"]: f for f in frames_doc["frames"]}
    cache = {}

    def resolve(name):
        if name in cache:
            return cache[name]
        f = by_name[name]
        t_local = [float(v) for v in f["translation_m"]]
        r_local = rpy_matrix(*[float(v) for v in f["rotation_rpy_deg"]])
        parent = f.get("parent")
        if not parent:
            pose = (t_local, r_local)
        else:
            pt, pr = resolve(parent)
            pose = (vec_add(pt, mat_vec(pr, t_local)), mat_mul(pr, r_local))
        cache[name] = pose
        return pose

    return by_name, {name: resolve(name) for name in by_name}


def panel_sample_points(pose, dims_m):
    """9 points spread over the panel surface (anchor = panel south-west corner)."""
    t, r = pose
    length, width = float(dims_m[0]), float(dims_m[1])
    pts = []
    for i in range(GRID_X):
        x = length * i / (GRID_X - 1)
        for j in range(GRID_Y):
            y = width * j / (GRID_Y - 1)
            pts.append(vec_add(t, mat_vec(r, [x, y, 0.0])))
    return pts


def in_frustum(cam_pose, intr, point):
    """True when a world point is inside the camera frustum and its range."""
    t, r = cam_pose
    # the camera looks along its local +x; local +y is left, +z is up
    forward = [r[0][0], r[1][0], r[2][0]]
    left = [r[0][1], r[1][1], r[2][1]]
    up = [r[0][2], r[1][2], r[2][2]]

    d = [point[0] - t[0], point[1] - t[1], point[2] - t[2]]
    fwd = d[0] * forward[0] + d[1] * forward[1] + d[2] * forward[2]
    if fwd <= 0.0:
        return False
    x = d[0] * left[0] + d[1] * left[1] + d[2] * left[2]
    y = d[0] * up[0] + d[1] * up[1] + d[2] * up[2]
    if abs(x) > fwd * math.tan(math.radians(intr["hfov_deg"]) / 2.0):
        return False
    if abs(y) > fwd * math.tan(math.radians(intr["vfov_deg"]) / 2.0):
        return False
    dist = math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)
    rmin, rmax = float(intr["range_m"][0]), float(intr["range_m"][1])
    return rmin <= dist <= rmax


def main():
    spec = yaml.safe_load(SPEC_PATH.read_text())
    lock = yaml.safe_load(LOCK_PATH.read_text())

    # --- gate 1: the spec must still be the locked spec ---
    if canonical_spec_hash(spec) != lock.get("hash"):
        die("spec/lock mismatch — re-lock the spec (01_spec/validate_and_lock.py) before building the coverage map")
    if spec.get("version") != lock.get("version"):
        die("spec version and lock version disagree")

    # --- gate 2: frames must have been built from the same spec ---
    frames_doc = yaml.safe_load(FRAMES_PATH.read_text())
    if frames_doc.get("spec_hash") != lock.get("hash"):
        die("frames.yaml was built from a different spec — rebuild frames first")

    by_name, poses = world_poses(frames_doc)

    # --- the panels, from the frames (named P-nnnn) ---
    panel_ids = sorted(n for n in by_name if n.startswith("P-"))
    dims = spec["array"]["panel"]["dims_m"]

    # --- build the per-camera coverage table ---
    cameras = {}
    for group in ("thermal", "rgb"):
        intr = spec["sensors"]["intrinsics"][group]
        for cid in spec["sensors"][group]:
            cam_pose = poses[cid]
            coverage = {}
            for pid in panel_ids:
                pts = panel_sample_points(poses[pid], dims)
                n_in = sum(1 for p in pts if in_frustum(cam_pose, intr, p))
                if n_in > 0:
                    coverage[pid] = round(n_in / SAMPLE_COUNT, 4)
            cameras[cid] = {
                "group": group,
                "kind": by_name[cid]["kind"],
                "frame": cid,
                "hfov_deg": float(intr["hfov_deg"]),
                "vfov_deg": float(intr["vfov_deg"]),
                "range_m": [float(intr["range_m"][0]), float(intr["range_m"][1])],
                "panel_count_any": len(coverage),
                "panel_count_full": sum(1 for v in coverage.values() if v >= 1.0),
                "coverage": dict(sorted(coverage.items())),
            }

    # --- reverse index: for every panel, which cameras can see it (any sample) ---
    panels = {}
    for pid in panel_ids:
        panels[pid] = {
            "thermal": sorted(c for c, d in cameras.items()
                              if d["group"] == "thermal" and pid in d["coverage"]),
            "rgb": sorted(c for c, d in cameras.items()
                          if d["group"] == "rgb" and pid in d["coverage"]),
        }

    out = {
        "site_id": spec["site_id"],
        "spec_version": spec["version"],
        "spec_hash": lock["hash"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "method": "frustum_grid",
        "grid_px": [GRID_X, GRID_Y],
        "samples_per_panel": SAMPLE_COUNT,
        "note": "camera looks along its local +x; fraction = share of panel sample points inside the FOV and range",
        "cameras_total": len(cameras),
        "panels_total": len(panel_ids),
        "cameras": cameras,
        "panels": panels,
    }
    OUT_PATH.write_text(yaml.safe_dump(out, sort_keys=False))

    # --- short summary so a human can see the shape at a glance ---
    print(f"✔ lock verified ({lock['version']}, {lock['hash'][:12]}…)")
    print(f"✔ {len(cameras)} cameras × {len(panel_ids)} panels — frustum test done")
    for cid in sorted(cameras):
        c = cameras[cid]
        print(f"  {cid:<6} sees {c['panel_count_any']:>2} / {len(panel_ids)} panels  (fully: {c['panel_count_full']})")
    print(f"✔ wrote {OUT_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()