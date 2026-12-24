#!/usr/bin/env python3
# ============================================================
# BUILD TF2 TREE — convert frames.yaml into standard ROS 2 tf2
# transforms (translation + quaternion), validate the tree,
# and write:
#   twin/tf2_tree.json
#   twin/tf2_transforms.jsonl
# All IDs (robots, gate, panels, sensors, assets) come from
# the locked site_spec.yaml — nothing hardcoded.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read site_spec, frames, registry, ontology
# json     -> read lock, write tf2 json/jsonl, log history
# hashlib  -> recompute spec SHA-256
# math     -> RPY degrees -> quaternion conversion
# sys      -> exit codes
# pathlib  -> project-root-relative paths
# datetime -> timestamps
import yaml, json, hashlib, math, sys
from pathlib import Path
from datetime import datetime, timezone

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/), so this
# works no matter which folder the terminal is in.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SPEC_PATH       = ROOT / "config/site_spec.yaml"
LOCK_PATH       = ROOT / "config/site_spec.lock"
FRAMES_PATH     = ROOT / "config/frames.yaml"
REGISTRY_PATH   = ROOT / "config/panel_registry.yaml"
ONTOLOGY_PATH   = ROOT / "config/ontology.yaml"
USD_PATH        = ROOT / "assets/solar_block.usda"
XML_PATH        = ROOT / "assets/solar_block.xml"
TF2_TREE_PATH   = ROOT / "twin/tf2_tree.json"
TF2_JSONL_PATH  = ROOT / "twin/tf2_transforms.jsonl"
HISTORY_PATH    = ROOT / "config/spec_history.jsonl"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
# Same rule: drop versioning, sort keys, no spaces, SHA-256.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- VERIFY ALL UPSTREAM FILES & LOCKS ----------------------
# Never build tf2 tree if any twin artifact drifted from lock.
def verify_upstream(spec):
    for p in (LOCK_PATH, FRAMES_PATH, REGISTRY_PATH,
              ONTOLOGY_PATH, USD_PATH, XML_PATH):
        if not p.exists():
            raise SystemExit(f"❌ missing upstream file: {p}")

    lock = json.load(open(LOCK_PATH))
    h = compute_hash(spec)
    if h != lock["hash"]:
        raise SystemExit(f"❌ DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")

    frames_doc   = yaml.safe_load(open(FRAMES_PATH))
    registry_doc = yaml.safe_load(open(REGISTRY_PATH))
    ontology_doc = yaml.safe_load(open(ONTOLOGY_PATH))

    if frames_doc.get("spec_hash") != lock["hash"]:
        raise SystemExit("❌ frames.yaml spec_hash mismatch")
    if registry_doc.get("spec_hash") != lock["hash"]:
        raise SystemExit("❌ panel_registry.yaml spec_hash mismatch")
    if ontology_doc.get("spec_hash") != lock["hash"]:
        raise SystemExit("❌ ontology.yaml spec_hash mismatch")

    # USD and MuJoCo scenes must also be from this exact lock
    if f'spec_hash = "{lock["hash"]}"' not in USD_PATH.read_text():
        raise SystemExit("❌ USD scene spec_hash mismatch")
    if f"spec_hash={lock['hash']}" not in XML_PATH.read_text():
        raise SystemExit("❌ MuJoCo scene spec_hash mismatch")

    print(f"✔ lock + frames + registry + ontology + USD + MuJoCo verified ({lock['hash'][:12]}…)")
    return lock, frames_doc, registry_doc

# --- RPY (degrees) -> QUATERNION (x,y,z,w) ------------------
# Same rotation convention as frames.yaml and USD/MJCF:
# R = Rz(yaw) * Ry(pitch) * Rx(roll)
def rpy_deg_to_quat_xyzw(rpy_deg):
    r = math.radians(rpy_deg[0]) / 2.0
    p = math.radians(rpy_deg[1]) / 2.0
    y = math.radians(rpy_deg[2]) / 2.0
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    qx = sr * cp * cy - cr * sp * sy
    qy = cr * sp * cy + sr * cp * sy
    qz = cr * cp * sy - sr * sp * cy
    qw = cr * cp * cy + sr * sp * sy
    return [round(qx, 8), round(qy, 8), round(qz, 8), round(qw, 8)]

# --- MAIN ---------------------------------------------------
def main():
    # 1) Load spec + verify all upstream artifacts
    spec = yaml.safe_load(open(SPEC_PATH))
    lock, frames_doc, registry_doc = verify_upstream(spec)

    frames = frames_doc["frames"]
    by_name = {}

    # 2) Build lookup + detect duplicate frame names
    for fr in frames:
        n = fr.get("name")
        if not n:
            raise SystemExit("❌ frame without name in frames.yaml")
        if n in by_name:
            raise SystemExit(f"❌ duplicate frame name: {n}")
        by_name[n] = fr

    # 3) Validate tree structure:
    #    - exactly one root (parent=None)
    #    - every parent exists
    #    - no cycles
    roots = [n for n, fr in by_name.items() if fr.get("parent") is None]
    if len(roots) != 1:
        raise SystemExit(f"❌ expected single root frame, found: {roots}")
    root_frame = roots[0]

    for n, fr in by_name.items():
        p = fr.get("parent")
        if p is not None and p not in by_name:
            raise SystemExit(f"❌ frame {n} has missing parent {p}")

    def walk_to_root(name):
        seen = set()
        cur = name
        while cur is not None:
            if cur in seen:
                raise SystemExit(f"❌ cycle detected at {cur}")
            seen.add(cur)
            cur = by_name[cur].get("parent")
        return seen

    for n in by_name:
        walk_to_root(n)

    # 4) Verify required frames exist — all IDs come from spec/registry
    gate_id    = spec["block"]["gate"]["id"]
    robot_ids  = {spec["robots"]["rover"]["id"], spec["robots"]["drone"]["id"]}

    required = {"wgs84", "site_enu", "block_origin", "array_origin", gate_id}
    required |= {f"R-{i:02d}" for i in range(1, int(spec["array"]["rows"]) + 1)}
    required |= {p["panel_id"] for p in registry_doc["panels"]}
    for key in ("thermal", "rgb", "lidar", "radar", "weather"):
        required |= set(spec["sensors"][key])
    required |= set(spec["assets"].keys())
    required |= robot_ids

    missing = sorted(required - set(by_name.keys()))
    if missing:
        raise SystemExit(f"❌ missing required frames: {missing}")

    # 5) Confirm every non-root frame connects through site_enu
    site_frame = "site_enu"
    for n in by_name:
        if n in (root_frame, site_frame):
            continue
        chain = walk_to_root(n)
        if site_frame not in chain:
            raise SystemExit(f"❌ frame {n} does not connect to {site_frame}")

    # 6) Dynamic roots come from spec["robots"] IDs (data-driven)
    dynamic_roots = set(robot_ids)

    tf_frames = []
    static_transforms = []
    dynamic_poses = []

    for n, fr in by_name.items():
        parent = fr.get("parent")
        t = [round(float(v), 4) for v in fr["translation_m"]]
        rpy = [round(float(v), 4) for v in fr["rotation_rpy_deg"]]
        q = rpy_deg_to_quat_xyzw(rpy)
        is_static = (n not in dynamic_roots)

        rec = {
            "frame_id": n,
            "parent_frame_id": parent,
            "translation_m": t,
            "rotation_rpy_deg": rpy,
            "rotation_xyzw": q,
            "is_static": is_static,
            "kind": fr.get("kind", "entity"),
        }
        tf_frames.append(rec)

        # Root frame has no parent transform
        if parent is None:
            continue

        xform = {
            "parent_frame_id": parent,
            "child_frame_id": n,
            "translation_m": t,
            "rotation_xyzw": q,
        }
        if is_static:
            static_transforms.append(xform)
        else:
            xform["initial_pose_from"] = "frames.yaml (dock pose)"
            dynamic_poses.append(xform)

    # 7) Build final tf2 tree document
    doc = {
        "site_id": spec["site_id"],
        "spec_version": spec["version"],
        "spec_hash": lock["hash"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tf2_version": "v0.1",
        "root_frame": root_frame,
        "site_frame": site_frame,
        "rotation_convention": "R = Rz(yaw)*Ry(pitch)*Rx(roll); quaternion xyzw",
        "units": "m, deg, quaternion xyzw",
        "frame_count": len(tf_frames),
        "static_transform_count": len(static_transforms),
        "dynamic_pose_count": len(dynamic_poses),
        "dynamic_roots": sorted(dynamic_roots),
        "frames": tf_frames,
        "static_transforms": static_transforms,
        "dynamic_poses": dynamic_poses,
    }

    # 8) Write twin/tf2_tree.json
    TF2_TREE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(TF2_TREE_PATH, "w") as f:
        json.dump(doc, f, indent=2)
    print(f"✔ wrote {TF2_TREE_PATH} ({len(tf_frames)} frames, "
          f"{len(static_transforms)} static, {len(dynamic_poses)} dynamic)")

    # 9) Write twin/tf2_transforms.jsonl (one transform per line)
    with open(TF2_JSONL_PATH, "w") as f:
        for xf in static_transforms:
            f.write(json.dumps({"type": "static_transform", **xf}) + "\n")
        for xf in dynamic_poses:
            f.write(json.dumps({"type": "dynamic_pose", **xf}) + "\n")
    print(f"✔ wrote {TF2_JSONL_PATH} ({len(static_transforms) + len(dynamic_poses)} lines)")

    # 10) Log build event to history
    with open(HISTORY_PATH, "a") as f:
        f.write(json.dumps({
            "event": "tf2_tree_built",
            "spec_hash": lock["hash"],
            "frame_count": len(tf_frames),
            "static_count": len(static_transforms),
            "dynamic_count": len(dynamic_poses),
            "at": datetime.now(timezone.utc).isoformat(),
        }) + "\n")
    print("✔ logged tf2_tree_built to history")

    # 11) Print dynamic sample transforms (data-driven, no fixed IDs)
    preview_names = []
    preview_names.append(site_frame)
    preview_names += [p["panel_id"] for p in registry_doc["panels"][:1]]
    preview_names += [p["panel_id"] for p in registry_doc["panels"][-1:]]
    preview_names += spec["sensors"]["thermal"][:1]
    preview_names += sorted(spec["assets"].keys())[:1]
    preview_names += sorted(robot_ids)

    print("\n── sample tf2 transforms ──")
    for name in preview_names:
        if name not in by_name:
            continue
        rec = next(x for x in tf_frames if x["frame_id"] == name)
        print(f"  {name:12s} parent={str(rec['parent_frame_id']):12s} "
              f"t={rec['translation_m']} q={rec['rotation_xyzw']} "
              f"static={rec['is_static']}")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()