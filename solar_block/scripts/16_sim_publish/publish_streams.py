#!/usr/bin/env python3
"""publish_streams.py — micro-step 2.7: publish the simulated streams over ROS 2.

Two modes:
  --check   verify every stream file exists and every header matches the locks
            (no ROS import — safe for CI)
  live      publish the streams on ROS 2, replaying the sim timeline at --speed
            sim seconds per wall second (default 60)

Topics:
  /clock                                     rosgraph_msgs/Clock  (sim time)
  /solar/sensors/thermal/<TH_id>/image      sensor_msgs/Image   32FC1 °C
  /solar/sensors/rgb/<RGB_id>/image         sensor_msgs/Image   rgb8
  /solar/sensors/lidar/<LIDAR_id>/points    sensor_msgs/PointCloud2
  /solar/sensors/radar/<RADAR_id>/detections  std_msgs/String JSON
  /solar/sensors/weather/<WX_id>/reading      std_msgs/String JSON
  /solar/sensors/inverter/<INV_id>/telemetry  std_msgs/String JSON
"""

import argparse
import json
import sys
from pathlib import Path

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the shared modules importable ---
for sub in ("09_coverage", "10_sim_spec", "12_sim_thermal"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_thermal_stream as th

OUT = ROOT / "sim" / "out"

# stream family → (folder, file name)
STREAM_FILES = {
    "thermal": ("thermal", "index.jsonl"),
    "rgb": ("rgb", "index.jsonl"),
    "lidar": ("lidar", "index.jsonl"),
    "radar": ("radar", "detections.jsonl"),
    "weather": ("weather", "weather.jsonl"),
    "inverter_telemetry": ("inverter", "telemetry.jsonl"),
}
FRAME_STREAMS = ("thermal", "rgb", "lidar")


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


def read_jsonl(path: Path) -> list:
    """Load a JSONL file into a list of dicts."""
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def verify_streams() -> dict:
    """Verify every stream file exists and its header matches the locks."""
    ctx = th.load_inputs()
    sim_lock, site_lock = ctx["sim_lock"], ctx["site_lock"]
    summary = {}
    for fam, (sub, fname) in STREAM_FILES.items():
        p = OUT / sub / fname
        if not p.exists():
            abort(f"missing stream file: {p.relative_to(ROOT)}")
        objs = read_jsonl(p)
        header = objs[0]
        if header.get("kind") != "header":
            abort(f"{p.name}: first line is not a header")
        if header.get("sim_spec_hash") != sim_lock["hash"]:
            abort(f"{p.name}: sim_spec_hash != sim lock (stale stream)")
        if header.get("spec_hash") != site_lock["hash"]:
            abort(f"{p.name}: spec_hash != site lock (stale stream)")
        summary[fam] = len(objs) - 1
        print(f"✓ {fam}: {header.get('sensor', fname)} — {len(objs) - 1} records, hashes match")
    for fam in FRAME_STREAMS:
        sub, fname = STREAM_FILES[fam]
        for rec in read_jsonl(OUT / sub / fname)[1:]:
            if not (OUT / rec["file"]).exists():
                abort(f"missing frame file {rec['file']}")
        print(f"✓ {fam}: frame files exist")
    return summary


def topic_token(sensor_id: str) -> str:
    """ROS 2 topic names allow only alphanumerics and '_' — replace '-'."""
    return sensor_id.replace("-", "_")


def topic_names(site_spec: dict) -> list:
    """All sensor topic names, derived from the spec sensor ids."""
    s = site_spec["sensors"]
    out = []
    out += [f"/solar/sensors/thermal/{topic_token(i)}/image" for i in s["thermal"]]
    out += [f"/solar/sensors/rgb/{topic_token(i)}/image" for i in s["rgb"]]
    out += [f"/solar/sensors/lidar/{topic_token(i)}/points" for i in s["lidar"]]
    out += [f"/solar/sensors/radar/{topic_token(i)}/detections" for i in s["radar"]]
    out += [f"/solar/sensors/weather/{topic_token(i)}/reading" for i in s["weather"]]
    out += [f"/solar/sensors/inverter/{topic_token(i)}/telemetry" for i in s["inverter_telemetry"]]
    return out


def stamp_seconds(clock, tick: int) -> float:
    """Sim time as seconds since midnight — what /clock carries."""
    return clock.start_hour * 3600.0 + clock.seconds(tick)


def _by_tick(records: list) -> dict:
    """Group index records by their tick."""
    out = {}
    for rec in records:
        out.setdefault(int(rec["tick"]), []).append(rec)
    return out


def run(speed: float) -> None:
    """Live replay: publish /clock + every stream message in sim-time order."""
    import time

    import numpy as np
    import rclpy
    from builtin_interfaces.msg import Time
    from rclpy.node import Node
    from rosgraph_msgs.msg import Clock
    from sensor_msgs.msg import Image, PointCloud2, PointField
    from std_msgs.msg import String

    ctx = th.load_inputs()
    sim_spec, site_spec, clock = ctx["sim_spec"], ctx["site_spec"], ctx["clock"]

    # --- load the index files (small) ---
    th_rows = read_jsonl(OUT / "thermal" / "index.jsonl")[1:]
    rgb_rows = read_jsonl(OUT / "rgb" / "index.jsonl")[1:]
    lid_rows = read_jsonl(OUT / "lidar" / "index.jsonl")[1:]
    rad_rows = read_jsonl(OUT / "radar" / "detections.jsonl")[1:]
    wx_rows = read_jsonl(OUT / "weather" / "weather.jsonl")[1:]
    inv_rows = read_jsonl(OUT / "inverter" / "telemetry.jsonl")[1:]

    th_by = _by_tick(th_rows)
    rgb_by = _by_tick(rgb_rows)
    lid_by = _by_tick(lid_rows)
    rad_by = {int(r["tick"]): r for r in rad_rows}
    wx_by = {int(r["tick"]): r for r in wx_rows}
    inv_by = {int(r["tick"]): r for r in inv_rows}

    # --- ROS node + publishers ---
    rclpy.init()
    node = Node("solar_stream_publisher")
    clock_pub = node.create_publisher(Clock, "/clock", 10)
    s = site_spec["sensors"]
    th_pubs = {i: node.create_publisher(Image, f"/solar/sensors/thermal/{topic_token(i)}/image", 10) for i in s["thermal"]}
    rgb_pubs = {i: node.create_publisher(Image, f"/solar/sensors/rgb/{topic_token(i)}/image", 10) for i in s["rgb"]}
    lid_pubs = {i: node.create_publisher(PointCloud2, f"/solar/sensors/lidar/{topic_token(i)}/points", 10) for i in s["lidar"]}
    rad_pubs = {i: node.create_publisher(String, f"/solar/sensors/radar/{topic_token(i)}/detections", 10) for i in s["radar"]}
    wx_pubs = {i: node.create_publisher(String, f"/solar/sensors/weather/{topic_token(i)}/reading", 10) for i in s["weather"]}
    inv_pubs = {i: node.create_publisher(String, f"/solar/sensors/inverter/{topic_token(i)}/telemetry", 10) for i in s["inverter_telemetry"]}

    # --- the replay loop: one iteration per sim tick ---
    t0 = time.monotonic()
    for tick in range(clock.n_ticks):
        target = t0 + tick * clock.tick_s / speed
        delay = target - time.monotonic()
        if delay > 0:
            time.sleep(delay)

        sec_f = stamp_seconds(clock, tick)
        sec = int(sec_f)
        stamp = Time(sec=sec, nanosec=int((sec_f - sec) * 1e9))
        clock_pub.publish(Clock(clock=stamp))

        # thermal frames
        for rec in th_by.get(tick, []):
            arr = np.load(OUT / rec["file"]).astype(np.float32)
            msg = Image()
            msg.header.stamp = stamp
            msg.header.frame_id = rec["camera"]
            msg.height, msg.width = arr.shape
            msg.encoding = "32FC1"
            msg.is_bigendian = 0
            msg.step = arr.shape[1] * 4
            msg.data = arr.tobytes()
            th_pubs[rec["camera"]].publish(msg)

        # rgb frames
        for rec in rgb_by.get(tick, []):
            arr = np.load(OUT / rec["file"])
            msg = Image()
            msg.header.stamp = stamp
            msg.header.frame_id = rec["camera"]
            msg.height, msg.width = arr.shape[:2]
            msg.encoding = "rgb8"
            msg.is_bigendian = 0
            msg.step = arr.shape[1] * 3
            msg.data = arr.tobytes()
            rgb_pubs[rec["camera"]].publish(msg)

        # lidar scans
        for rec in lid_by.get(tick, []):
            pts = np.load(OUT / rec["file"]).astype(np.float32)
            msg = PointCloud2()
            msg.header.stamp = stamp
            msg.header.frame_id = "site_enu"
            msg.height = 1
            msg.width = int(pts.shape[0])
            msg.fields = [PointField(name="x", offset=0, datatype=7, count=1),
                          PointField(name="y", offset=4, datatype=7, count=1),
                          PointField(name="z", offset=8, datatype=7, count=1)]
            msg.is_bigendian = False
            msg.point_step = 12
            msg.row_step = 12 * int(pts.shape[0])
            msg.is_dense = True
            msg.data = pts.tobytes()
            lid_pubs[rec["sensor"]].publish(msg)

        # json streams
        if tick in rad_by:
            for pid in s["radar"]:
                rad_pubs[pid].publish(String(data=json.dumps(rad_by[tick])))
        if tick in wx_by:
            for pid in s["weather"]:
                wx_pubs[pid].publish(String(data=json.dumps(wx_by[tick])))
        if tick in inv_by:
            for pid in s["inverter_telemetry"]:
                inv_pubs[pid].publish(String(data=json.dumps(inv_by[tick])))

        rclpy.spin_once(node, timeout_sec=0.0)

    print("✔ replay finished")
    node.destroy_node()
    rclpy.shutdown()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="verify stream files only (no ROS)")
    ap.add_argument("--speed", type=float, default=60.0, help="sim seconds per wall second")
    args = ap.parse_args()
    if args.check:
        summary = verify_streams()
        print(f"\n✔ STREAM PUBLISH CHECK OK — {summary}")
        return
    run(args.speed)


if __name__ == "__main__":
    main()