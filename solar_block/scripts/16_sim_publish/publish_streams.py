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
from datetime import datetime, timezone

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
    sim_spec = ctx["sim_spec"]
    files = {fam: (c["dir"], c["index"]) for fam, c in sim_spec["stream_contract"]["streams"].items()}
    summary = {}
    for fam, (sub, fname) in files.items():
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
        sub, fname = files[fam]
        for rec in read_jsonl(OUT / sub / fname)[1:]:
            if not (OUT / rec["file"]).exists():
                abort(f"missing frame file {rec['file']}")
        print(f"✓ {fam}: frame files exist")
    return summary


def topic_token(sensor_id: str) -> str:
    """ROS 2 topic names allow only alphanumerics and '_' — replace '-'."""
    return sensor_id.replace("-", "_")


def topic_names(site_spec: dict, sim_spec: dict) -> list:
    """All sensor topic names — stream contract × the spec sensor ids."""
    topics = []
    for fam, c in sim_spec["stream_contract"]["streams"].items():
        for sid in site_spec["sensors"][fam]:
            topics.append(c["topic"].replace("{sensor}", topic_token(sid)))
    return topics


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
    sc = sim_spec["stream_contract"]["streams"]
    world_frame = sim_spec["stream_contract"]["world_frame"]
    files = {fam: (c["dir"], c["index"]) for fam, c in sc.items()}

    def idx(fam):
        return OUT / files[fam][0] / files[fam][1]

    # --- degradation windows from sim spec (sensor_dropout = emit nothing in window) ---
    tick_s = clock.tick_s
    drops = [(dg["sensor"], int(dg["start_s"]) // tick_s,
              (int(dg["start_s"]) + int(dg["duration_s"])) // tick_s)
             for dg in sim_spec.get("degradations", []) if dg.get("class") == "sensor_dropout"]

    def dropped(sensor_id, tick):
        """True when this sensor is inside a sensor_dropout window at this tick."""
        return any(sensor_id == sid and a <= tick < b for sid, a, b in drops)

    # --- load the index files (small) ---
    th_rows = read_jsonl(idx("thermal"))[1:]
    rgb_rows = read_jsonl(idx("rgb"))[1:]
    lid_rows = read_jsonl(idx("lidar"))[1:]
    rad_rows = read_jsonl(idx("radar"))[1:]
    wx_rows = read_jsonl(idx("weather"))[1:]
    inv_rows = read_jsonl(idx("inverter_telemetry"))[1:]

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

    def tpc(fam, sid):
        return sc[fam]["topic"].replace("{sensor}", topic_token(sid))

    th_pubs = {i: node.create_publisher(Image, tpc("thermal", i), 10) for i in s["thermal"]}
    rgb_pubs = {i: node.create_publisher(Image, tpc("rgb", i), 10) for i in s["rgb"]}
    lid_pubs = {i: node.create_publisher(PointCloud2, tpc("lidar", i), 10) for i in s["lidar"]}
    rad_pubs = {i: node.create_publisher(String, tpc("radar", i), 10) for i in s["radar"]}
    wx_pubs = {i: node.create_publisher(String, tpc("weather", i), 10) for i in s["weather"]}
    inv_pubs = {i: node.create_publisher(String, tpc("inverter_telemetry", i), 10) for i in s["inverter_telemetry"]}

    epoch_pub = node.create_publisher(String, "/solar/sim/epoch", 10)
    fingerprint = th.dataset_fingerprint(sim_spec, ctx["sim_lock"]["hash"])
    epoch_id = f"E-{fingerprint}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    epoch_msg = json.dumps({
        "epoch_id": epoch_id,
        "dataset_fingerprint": fingerprint,
        "truth_hash": th.truth_file_hash(),
        "sim_id": sim_spec["sim_id"], "sim_version": sim_spec["version"],
        "sim_spec_hash": ctx["sim_lock"]["hash"],
    })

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
        epoch_pub.publish(String(data=epoch_msg))

        # thermal frames
        for rec in th_by.get(tick, []):
            if dropped(rec["camera"], tick):
                continue
            arr = np.load(OUT / rec["file"]).astype(np.float32)
            msg = Image()
            msg.header.stamp = stamp
            msg.header.frame_id = rec["camera"] if sc["thermal"]["frame"] == "sensor" else world_frame;
            msg.height, msg.width = arr.shape
            msg.encoding = sc["thermal"]["encoding"]
            msg.is_bigendian = 0
            msg.step = arr.shape[1] * 4
            msg.data = arr.tobytes()
            th_pubs[rec["camera"]].publish(msg)

        # rgb frames
        for rec in rgb_by.get(tick, []):
            if dropped(rec["camera"], tick):
                continue
            arr = np.load(OUT / rec["file"])
            msg = Image()
            msg.header.stamp = stamp
            msg.header.frame_id = rec["camera"] if sc["rgb"]["frame"] == "sensor" else world_frame;
            msg.height, msg.width = arr.shape[:2]
            msg.encoding = sc["rgb"]["encoding"]
            msg.is_bigendian = 0
            msg.step = arr.shape[1] * 3
            msg.data = arr.tobytes()
            rgb_pubs[rec["camera"]].publish(msg)

        # lidar scans
        for rec in lid_by.get(tick, []):
            if dropped(rec["sensor"], tick):
                continue
            pts = np.load(OUT / rec["file"]).astype(np.float32)
            msg = PointCloud2()
            msg.header.stamp = stamp
            msg.header.frame_id = rec["sensor"] if sc["lidar"]["frame"] == "sensor" else world_frame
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
                if not dropped(pid, tick):
                    rad_pubs[pid].publish(String(data=json.dumps(rad_by[tick])))
        if tick in wx_by:
            for pid in s["weather"]:
                if not dropped(pid, tick):
                    wx_pubs[pid].publish(String(data=json.dumps(wx_by[tick])))
        if tick in inv_by:
            for pid in s["inverter_telemetry"]:
                if not dropped(pid, tick):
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