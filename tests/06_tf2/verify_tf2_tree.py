#!/usr/bin/env python3
# ============================================================
# VERIFY TF2 TREE — check twin/tf2_tree.json and
# twin/tf2_transforms.jsonl against the locked spec,
# frames.yaml, and panel_registry.yaml.
# Exit 0 = ok, exit 2 = mismatch, exit 1 = missing file.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read site_spec.yaml, frames.yaml, registry, ontology
# json     -> read lock, tf2_tree.json, tf2_transforms.jsonl
# hashlib  -> recompute spec SHA-256
# math     -> check quaternion norm
# sys      -> exit codes
# pathlib  -> project-root-relative paths
import yaml, json, hashlib, math, sys
from pathlib import Path

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/), so this
# works from any folder.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"
SPEC_PATH       = ROOT / "config/site_spec.yaml"
LOCK_PATH       = ROOT / "config/site_spec.lock"
FRAMES_PATH     = ROOT / "config/frames.yaml"
REGISTRY_PATH   = ROOT / "config/panel_registry.yaml"
ONTOLOGY_PATH   = ROOT / "config/ontology.yaml"
TF2_TREE_PATH   = ROOT / "twin/tf2_tree.json"
TF2_JSONL_PATH  = ROOT / "twin/tf2_transforms.jsonl"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
# Same canonicalisation: drop versioning, sort keys, no spaces.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- FAIL HELPER --------------------------------------------
# Prints error and exits 2 on any mismatch.
def fail(msg):
    print(f"❌ {msg}")
    sys.exit(2)

# --- MAIN ---------------------------------------------------
def main():
    # 1) All seven files must exist before verification.
    for p in (SPEC_PATH, LOCK_PATH, FRAMES_PATH, REGISTRY_PATH,
              ONTOLOGY_PATH, TF2_TREE_PATH, TF2_JSONL_PATH):
        if not p.exists():
            print(f"❌ missing file: {p}")
            sys.exit(1)

    # 2) Load configs + tf2 outputs.
    spec        = yaml.safe_load(open(SPEC_PATH))
    lock        = json.load(open(LOCK_PATH))
    frames_doc  = yaml.safe_load(open(FRAMES_PATH))
    registry    = yaml.safe_load(open(REGISTRY_PATH))
    ontology    = yaml.safe_load(open(ONTOLOGY_PATH))
    tf2_doc     = json.load(open(TF2_TREE_PATH))
    jsonl_lines = TF2_JSONL_PATH.read_text().strip().splitlines()

    # 3) Verify spec lock + all upstream spec_hash values match.
    h = compute_hash(spec)
    if h != lock["hash"]:
        fail(f"DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")
    for name, doc in (("frames.yaml", frames_doc),
                      ("panel_registry.yaml", registry),
                      ("ontology.yaml", ontology),
                      ("tf2_tree.json", tf2_doc)):
        if doc.get("spec_hash") != lock["hash"]:
            fail(f"{name} spec_hash does not match lock")

    # 4) Build authoritative lookup from frames.yaml.
    frames_by_name = {}
    for fr in frames_doc["frames"]:
        frames_by_name[fr["name"]] = fr

    # 5) Derive expected IDs from locked data (no hardcoded IDs).
    root_frame   = next(fr["name"] for fr in frames_doc["frames"]
                        if fr.get("parent") is None)
    site_frame   = "site_enu"
    gate_id      = spec["block"]["gate"]["id"]
    robot_ids    = sorted([spec["robots"]["rover"]["id"],
                           spec["robots"]["drone"]["id"]])
    panel_ids    = [p["panel_id"] for p in registry["panels"]]
    row_ids      = [f"R-{i:02d}" for i in range(1, int(spec["array"]["rows"]) + 1)]

    # 6) Check tf2_tree top-level fields.
    if tf2_doc.get("root_frame") != root_frame:
        fail(f"root_frame={tf2_doc.get('root_frame')!r}, expected {root_frame!r}")
    if tf2_doc.get("site_frame") != site_frame:
        fail(f"site_frame={tf2_doc.get('site_frame')!r}, expected {site_frame!r}")
    if tf2_doc.get("dynamic_roots") != robot_ids:
        fail(f"dynamic_roots={tf2_doc.get('dynamic_roots')!r}, expected {robot_ids!r}")

    # 7) Check frame list count + duplicates + exact coverage.
    tf2_frames = tf2_doc.get("frames", [])
    if len(tf2_frames) != len(frames_doc["frames"]):
        fail(f"tf2 frame_count={len(tf2_frames)}, "
             f"frames.yaml has {len(frames_doc['frames'])}")
    if tf2_doc.get("frame_count") != len(tf2_frames):
        fail("tf2_tree frame_count field does not match frames list length")

    tf_by_id = {}
    for rec in tf2_frames:
        fid = rec.get("frame_id")
        if not fid:
            fail("tf2 frame missing frame_id")
        if fid in tf_by_id:
            fail(f"duplicate frame_id in tf2_tree: {fid}")
        tf_by_id[fid] = rec

    missing_frames = sorted(set(frames_by_name.keys()) - set(tf_by_id.keys()))
    if missing_frames:
        fail(f"frames missing in tf2_tree: {missing_frames[:10]}")

    # 8) Check tree structure: single root, valid parents, no cycles,
    #    every non-root reaches site_enu.
    root_recs = [r for r in tf2_frames if r.get("parent_frame_id") is None]
    if len(root_recs) != 1 or root_recs[0]["frame_id"] != root_frame:
        fail(f"expected single root {root_frame}, got {len(root_recs)} root(s)")

    for rec in tf2_frames:
        parent = rec.get("parent_frame_id")
        if parent is not None and parent not in tf_by_id:
            fail(f"frame {rec['frame_id']} has missing parent {parent}")

    for rec in tf2_frames:
        seen = set()
        cur = rec["frame_id"]
        while cur is not None:
            if cur in seen:
                fail(f"cycle detected at {cur}")
            seen.add(cur)
            cur = tf_by_id[cur]["parent_frame_id"]
        if rec["frame_id"] != root_frame and site_frame not in seen:
            fail(f"frame {rec['frame_id']} does not connect to {site_frame}")

    # 9) Check required entities are present in tf2 tree.
    required = {root_frame, site_frame, "block_origin", "array_origin", gate_id}
    required |= set(row_ids)
    required |= set(panel_ids)
    for key in ("thermal", "rgb", "lidar", "radar", "weather"):
        required |= set(spec["sensors"][key])
    required |= set(spec["assets"].keys())
    required |= set(robot_ids)

    missing_req = sorted(required - set(tf_by_id.keys()))
    if missing_req:
        fail(f"missing required tf2 frames: {missing_req}")

    # 10) Check every frame pose matches frames.yaml + quaternion is unit norm.
    for fid, rec in tf_by_id.items():
        src = frames_by_name[fid]
        exp_t   = src["translation_m"]
        exp_rpy = src["rotation_rpy_deg"]

        # translation check (tolerance 0.01 m)
        act_t = rec.get("translation_m")
        if not (isinstance(act_t, list) and len(act_t) == 3):
            fail(f"{fid} translation_m malformed: {act_t}")
        for a, e in zip(act_t, exp_t):
            if abs(float(a) - float(e)) > 0.01:
                fail(f"{fid} translation {act_t} ≠ frames.yaml {exp_t}")

        # rpy check (tolerance 0.05 deg)
        act_rpy = rec.get("rotation_rpy_deg")
        if not (isinstance(act_rpy, list) and len(act_rpy) == 3):
            fail(f"{fid} rotation_rpy_deg malformed: {act_rpy}")
        for a, e in zip(act_rpy, exp_rpy):
            if abs(float(a) - float(e)) > 0.05:
                fail(f"{fid} rpy {act_rpy} ≠ frames.yaml {exp_rpy}")

        # quaternion check: 4 numbers + unit norm ≈ 1
        q = rec.get("rotation_xyzw")
        if not (isinstance(q, list) and len(q) == 4):
            fail(f"{fid} rotation_xyzw malformed: {q}")
        norm = math.sqrt(sum(float(v) * float(v) for v in q))
        if abs(norm - 1.0) > 1e-4:
            fail(f"{fid} quaternion not unit norm: {norm}")

        # static/dynamic flag must match derived robot_ids
        exp_static = (fid not in robot_ids)
        if bool(rec.get("is_static")) != exp_static:
            fail(f"{fid} is_static={rec.get('is_static')}, expected {exp_static}")

    # 11) Check static_transforms / dynamic_poses counts & contents.
    static_xforms  = tf2_doc.get("static_transforms", [])
    dynamic_poses  = tf2_doc.get("dynamic_poses", [])
    expected_total = len(tf2_frames) - 1   # everything except root has a parent transform

    if len(static_xforms) + len(dynamic_poses) != expected_total:
        fail(f"static({len(static_xforms)})+dynamic({len(dynamic_poses)}) "
             f"≠ expected {expected_total}")
    if tf2_doc.get("static_transform_count") != len(static_xforms):
        fail("static_transform_count field mismatch")
    if tf2_doc.get("dynamic_pose_count") != len(dynamic_poses):
        fail("dynamic_pose_count field mismatch")

    # Each dynamic pose must be a robot ID; each static must not be.
    dyn_children = {x["child_frame_id"] for x in dynamic_poses}
    if dyn_children != set(robot_ids):
        fail(f"dynamic_poses children {sorted(dyn_children)} ≠ robots {robot_ids}")
    for x in static_xforms:
        if x["child_frame_id"] in robot_ids:
            fail(f"robot frame {x['child_frame_id']} found in static_transforms")

    # 12) Check JSONL transform stream matches counts and fields.
    if len(jsonl_lines) != expected_total:
        fail(f"tf2_transforms.jsonl has {len(jsonl_lines)} lines, expected {expected_total}")

    jsonl_children = set()
    jsonl_static   = 0
    jsonl_dynamic  = 0
    for i, line in enumerate(jsonl_lines):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            fail(f"jsonl line {i+1} invalid JSON: {e}")
        t = obj.get("type")
        if t not in ("static_transform", "dynamic_pose"):
            fail(f"jsonl line {i+1} invalid type: {t}")
        child = obj.get("child_frame_id")
        parent = obj.get("parent_frame_id")
        if child not in tf_by_id:
            fail(f"jsonl line {i+1} unknown child_frame_id: {child}")
        if parent != tf_by_id[child]["parent_frame_id"]:
            fail(f"jsonl line {i+1} parent mismatch for {child}")
        if not (isinstance(obj.get("translation_m"), list) and len(obj["translation_m"]) == 3):
            fail(f"jsonl line {i+1} bad translation_m")
        if not (isinstance(obj.get("rotation_xyzw"), list) and len(obj["rotation_xyzw"]) == 4):
            fail(f"jsonl line {i+1} bad rotation_xyzw")
        if t == "static_transform":
            jsonl_static += 1
        else:
            jsonl_dynamic += 1
        jsonl_children.add(child)

    if jsonl_static != len(static_xforms):
        fail(f"jsonl static count {jsonl_static} ≠ {len(static_xforms)}")
    if jsonl_dynamic != len(dynamic_poses):
        fail(f"jsonl dynamic count {jsonl_dynamic} ≠ {len(dynamic_poses)}")
    if jsonl_children != {r["frame_id"] for r in tf2_frames if r.get("parent_frame_id") is not None}:
        fail("jsonl children do not cover exactly all non-root frames")

    # 13) Spot-check every panel connects to site_enu and has unit quaternion.
    for pid in panel_ids:
        rec = tf_by_id[pid]
        if rec.get("parent_frame_id") not in tf_by_id:
            fail(f"panel {pid} parent missing")
        q = rec["rotation_xyzw"]
        if abs(math.sqrt(sum(v * v for v in q)) - 1.0) > 1e-4:
            fail(f"panel {pid} quaternion not unit norm")

    # 14) All checks passed — print concise summary.
    print(f"✔ lock matches spec ({lock['hash'][:12]}…)")
    print(f"✔ tf2_tree.json matches lock: {len(tf2_frames)} frames, "
          f"{len(static_xforms)} static + {len(dynamic_poses)} dynamic")
    print(f"✔ single root {root_frame} → {site_frame}; all frames connected, no cycles")
    print(f"✔ all {len(panel_ids)} panels + {len(row_ids)} rows + sensors + assets + robots present")
    print(f"✔ all poses match frames.yaml; all quaternions unit norm")
    print(f"✔ tf2_transforms.jsonl: {len(jsonl_lines)} lines match counts and parent/child pairs")
    print("✔ ALL TF2 TREE VERIFIED — Micro-step 6 complete")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()