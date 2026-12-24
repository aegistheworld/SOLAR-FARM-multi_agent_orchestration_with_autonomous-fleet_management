#!/usr/bin/env python3
# ============================================================
# PUBLISH TF2 — live ROS 2 tf2 broadcaster from locked twin data.
# Reads twin/tf2_tree.json + twin/tf2_transforms.jsonl, verifies
# the spec lock, publishes:
#   - all static transforms once on /tf_static
#   - dynamic robot poses (rover, drone) on /tf at 10 Hz
#   - optionally reads live poses from twin/robot_poses.json if
#     the simulation updates it (falls back to dock pose)
# Use --check to validate data only without ROS 2 installed.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read site_spec.yaml
# json     -> read lock, tf2_tree.json, tf2_transforms.jsonl, robot_poses.json
# hashlib  -> recompute spec SHA-256
# sys      -> exit codes
# pathlib  -> project-root-relative paths
# argparse -> --check flag and optional --rate / --poses-file
# datetime -> timestamps for logging
import yaml, json, hashlib, sys, argparse
from pathlib import Path
from datetime import datetime, timezone

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/), so this
# works from any folder.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SPEC_PATH      = ROOT / "config/site_spec.yaml"
LOCK_PATH      = ROOT / "config/site_spec.lock"
TF2_TREE_PATH  = ROOT / "twin/tf2_tree.json"
TF2_JSONL_PATH = ROOT / "twin/tf2_transforms.jsonl"
LIVE_POSES_PATH = ROOT / "twin/robot_poses.json"  # optional live update file

# --- HASH FUNCTION (must match lock_spec.py) ----------------
# Same canonicalisation: drop versioning, sort keys, no spaces.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- VERIFY LOCK + TF2 ARTIFACTS ----------------------------
# Refuse to publish if any file drifted from the locked spec.
def verify_and_load():
    for p in (SPEC_PATH, LOCK_PATH, TF2_TREE_PATH, TF2_JSONL_PATH):
        if not p.exists():
            raise SystemExit(f"❌ missing file: {p}")

    spec = yaml.safe_load(open(SPEC_PATH))
    lock = json.load(open(LOCK_PATH))
    tf2_doc = json.load(open(TF2_TREE_PATH))
    jsonl_lines = TF2_JSONL_PATH.read_text().strip().splitlines()

    h = compute_hash(spec)
    if h != lock["hash"]:
        raise SystemExit(f"❌ DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")
    if tf2_doc.get("spec_hash") != lock["hash"]:
        raise SystemExit("❌ tf2_tree.json spec_hash mismatch")

    # Parse JSONL into static and dynamic transform lists
    static_xforms = []
    dynamic_poses = []
    for i, line in enumerate(jsonl_lines):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise SystemExit(f"❌ jsonl line {i+1} invalid JSON: {e}")
        if obj.get("type") == "static_transform":
            static_xforms.append(obj)
        elif obj.get("type") == "dynamic_pose":
            dynamic_poses.append(obj)
        else:
            raise SystemExit(f"❌ jsonl line {i+1} unknown type: {obj.get('type')}")

    # Cross-check counts against tf2_tree.json
    if len(static_xforms) != tf2_doc.get("static_transform_count"):
        raise SystemExit("❌ static transform count mismatch vs tf2_tree.json")
    if len(dynamic_poses) != tf2_doc.get("dynamic_pose_count"):
        raise SystemExit("❌ dynamic pose count mismatch vs tf2_tree.json")

    # Ensure every frame in tf2_tree has a transform (except root)
    expected = len(tf2_doc["frames"]) - 1
    if len(static_xforms) + len(dynamic_poses) != expected:
        raise SystemExit(
            f"❌ transform total {len(static_xforms)+len(dynamic_poses)} ≠ {expected}"
        )

    print(f"✔ lock verified ({lock['hash'][:12]}…)")
    print(f"✔ loaded {len(static_xforms)} static + {len(dynamic_poses)} dynamic transforms")
    return spec, lock, tf2_doc, static_xforms, dynamic_poses

# --- HELPERS TO BUILD ROS 2 MESSAGES ------------------------
# Converts a tf2 dict record into a geometry_msgs/TransformStamped.
# Imported lazily inside main so --check works without ROS 2 installed.
def build_transform_stamped(rec, timestamp, TransformStamped):
    msg = TransformStamped()
    msg.header.stamp = timestamp
    msg.header.frame_id = rec["parent_frame_id"]
    msg.child_frame_id = rec["child_frame_id"]
    t = rec["translation_m"]
    q = rec["rotation_xyzw"]
    msg.transform.translation.x = float(t[0])
    msg.transform.translation.y = float(t[1])
    msg.transform.translation.z = float(t[2])
    msg.transform.rotation.x = float(q[0])
    msg.transform.rotation.y = float(q[1])
    msg.transform.rotation.z = float(q[2])
    msg.transform.rotation.w = float(q[3])
    return msg

# --- OPTIONAL: READ LIVE ROBOT POSES ------------------------
# If twin/robot_poses.json exists, it can override dynamic poses.
# Expected JSON format:
#   {"RV-01": {"translation_m": [x,y,z], "rotation_xyzw": [x,y,z,w]}, ...}
# Falls back to dock pose from tf2_tree.json if file missing.
def load_live_poses(dynamic_poses):
    live = {}
    if LIVE_POSES_PATH.exists():
        try:
            live = json.load(open(LIVE_POSES_PATH))
        except Exception as e:
            print(f"⚠️  could not read live poses file: {e}")
    # Merge live overrides onto dynamic_poses by child_frame_id
    merged = []
    for rec in dynamic_poses:
        child = rec["child_frame_id"]
        if child in live:
            override = live[child]
            new_rec = dict(rec)
            if "translation_m" in override:
                new_rec["translation_m"] = override["translation_m"]
            if "rotation_xyzw" in override:
                new_rec["rotation_xyzw"] = override["rotation_xyzw"]
            merged.append(new_rec)
        else:
            merged.append(rec)
    return merged

# --- MAIN ---------------------------------------------------
def main():
    # 1) CLI flags
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true",
                    help="validate tf2 data only; do not start ROS 2 publisher")
    ap.add_argument("--rate", type=float, default=10.0,
                    help="dynamic transform publish rate in Hz (default 10)")
    args = ap.parse_args()

    # 2) Always verify and load first
    spec, lock, tf2_doc, static_xforms, dynamic_poses = verify_and_load()

    # 3) --check mode: data validated, exit cleanly
    if args.check:
        print("✔ tf2 publisher data check passed (--check mode, not publishing)")
        return

    # 4) ROS 2 imports only needed when actually publishing
    try:
        import rclpy
        from rclpy.node import Node
        from tf2_ros import StaticTransformBroadcaster, TransformBroadcaster
        from geometry_msgs.msg import TransformStamped
    except ImportError as e:
        raise SystemExit(
            f"❌ ROS 2 Python libraries not found ({e}).\n"
            "   Run inside a sourced ROS 2 environment or use --check."
        )

    # 5) Define ROS 2 node
    class Tf2PublisherNode(Node):
        def __init__(self):
            super().__init__("twin_tf2_publisher")

            # Broadcaster for static transforms (/tf_static)
            self.static_broadcaster = StaticTransformBroadcaster(self)

            # Broadcaster for dynamic transforms (/tf)
            self.dynamic_broadcaster = TransformBroadcaster(self)

            # Timestamp helper
            self.clock_type = self.get_clock()

            # Publish all static transforms once at startup
            static_msgs = []
            now = self.clock_type.now().to_msg()
            for rec in static_xforms:
                static_msgs.append(build_transform_stamped(rec, now, TransformStamped))
            self.static_broadcaster.sendTransform(static_msgs)
            self.get_logger().info(
                f"Published {len(static_msgs)} static transforms on /tf_static"
            )

            # Timer to publish dynamic poses at requested Hz
            period = 1.0 / max(args.rate, 1.0)
            self.timer = self.create_timer(period, self.publish_dynamic)
            self.get_logger().info(
                f"Publishing {len(dynamic_poses)} dynamic poses at {args.rate} Hz on /tf"
            )

        def publish_dynamic(self):
            # Reload dynamic poses (in case live poses file updated)
            merged_dynamic = load_live_poses(dynamic_poses)
            now = self.clock_type.now().to_msg()
            msgs = [build_transform_stamped(rec, now, TransformStamped)
                    for rec in merged_dynamic]
            self.dynamic_broadcaster.sendTransform(msgs)

    # 6) Spin ROS 2 node
    rclpy.init()
    node = Tf2PublisherNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()