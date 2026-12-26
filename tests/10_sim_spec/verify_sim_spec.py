#!/usr/bin/env python3
"""Verify sim/sim_spec.yaml — lock integrity + every value against the twin."""
import hashlib
import json
import sys
from pathlib import Path

import yaml

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

CHECKS = 0
FAULT_CLASSES = ["hotspot", "dust", "shadow", "defect"]

def ok(msg: str) -> None:
    """Record one passed check."""
    global CHECKS
    CHECKS += 1
    print("✓", msg)


def fail(msg: str) -> None:
    """Print the failing check and exit non-zero."""
    print("❌", msg)
    sys.exit(1)

def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


def parse_hour(text: str) -> float:
    """'09:00' -> 9.0 (hour-of-day)."""
    hh, mm = str(text).split(":")
    return int(hh) + int(mm) / 60.0


def main() -> None:
    # --- load the locked files ---
    spec = yaml.safe_load((ROOT / "sim" / "sim_spec.yaml").read_text())
    lock_path = ROOT / "sim" / "sim_spec.lock"
    if not lock_path.exists():
        fail("missing sim/sim_spec.lock — run validate_and_lock_sim.py first")
    lock = json.loads(lock_path.read_text())
    site_lock = json.loads((ROOT / "config" / "site_spec.lock").read_text())
    site = yaml.safe_load((ROOT / "config" / "site_spec.yaml").read_text())
    baselines = json.loads((ROOT / "config" / "panel_baselines.json").read_text())

    # --- 1) the file on disk hashes to the locked hash ---
    blob = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    h = hashlib.sha256(blob.encode("utf-8")).hexdigest()
    if h != lock["hash"]:
        fail(f"sim spec drift: file hash {h[:12]}… != lock {lock['hash'][:12]}…")
    ok(f"sim spec matches the lock hash ({h[:12]}…)")

    # --- 2) lock fields agree with the spec ---
    if spec["sim_id"] != lock["sim_id"] or spec["version"] != lock["version"]:
        fail("lock sim_id/version do not match the spec")
    ok(f"lock fields valid — {spec['sim_id']} {spec['version']}")

    # --- 3) the twin binding is the currently locked site ---
    if spec["site_id"] != site_lock["site_id"]:
        fail("site_id does not match the site lock")
    if (spec["twin"]["spec_version"] != site_lock["version"]
            or spec["twin"]["spec_hash"] != site_lock["hash"]):
        fail("twin block does not match the site lock")
    ok("twin block matches the site lock")

    # --- 4) window sits inside the baseline anchors ---
    start_hour = parse_hour(spec["clock"]["start_hour"])
    duration_s = int(spec["clock"]["duration_s"])
    tick_s = int(spec["clock"]["tick_s"])
    curve = next(iter(baselines["baselines"].values()))["curve"]
    anchors = sorted({parse_hour(p["hour"]) for p in curve})
    end_hour = start_hour + duration_s / 3600.0
    if not (min(anchors) <= start_hour and end_hour <= max(anchors)):
        fail("sim window is outside the baseline anchors")
    ok(f"window {start_hour:.2f}–{end_hour:.2f} h sits inside the anchors")

    # --- 5) sampling intervals valid ---
    intervals = spec["sampling_interval_s"]
    if sorted(intervals) != ["inverter_telemetry", "lidar", "radar", "rgb", "thermal", "weather"]:
        fail("sampling_interval_s keys are incomplete")
    for name, value in intervals.items():
        if int(value) <= 0 or int(value) % tick_s != 0:
            fail(f"sampling interval for {name} is invalid")
    ok("sampling intervals valid for all 6 streams")

    # --- 7) scenario events: ids, panels, gate, times, per-panel no overlap ---
    panels = set(baselines["baselines"])
    gate_id = site["block"]["gate"]["id"]
    events = spec["scenarios"]
    if not events:
        abort("scenarios list is empty")
    seen_ids = set()
    last_end = {}
    intruder_end = 0
    for ev in sorted(events, key=lambda e: int(e["start_s"])):
        eid = ev["id"]
        if eid in seen_ids:
            abort(f"duplicate scenario id: {eid}")
        seen_ids.add(eid)
        cls = ev["class"]
        if cls not in FAULT_CLASSES + ["intruder"]:
            abort(f"{eid}: unknown class {cls}")
        start_s, dur_s = int(ev["start_s"]), int(ev["duration_s"])
        if start_s < 0 or dur_s <= 0 or start_s + dur_s > duration_s:
            abort(f"{eid}: window outside the sim timeline")
        if not (0 < float(ev["severity"]) <= 1):
            abort(f"{eid}: severity must be in (0, 1]")
        if cls == "intruder":
            if start_s < intruder_end:
                abort(f"{eid}: overlaps another intruder event")
            intruder_end = start_s + dur_s
            if ev.get("target") != gate_id:
                abort(f"{eid}: intruder target must be the gate {gate_id}")
            if ev.get("object") not in ("person", "vehicle"):
                abort(f"{eid}: intruder object must be person or vehicle")
        else:
            pid = ev.get("panel")
            if pid not in panels:
                abort(f"{eid}: panel {pid} does not exist")
            if start_s < last_end.get(pid, 0):
                abort(f"{eid}: overlaps another event on the same panel {pid}")
            last_end[pid] = start_s + dur_s
    print(f"✔ {len(events)} scenario events valid (ids, panels, gate, times, per-panel no overlap)")

    # --- 7) fault signatures cover the 4 classes ---
    if sorted(spec["fault_signatures"]) != ["defect", "dust", "hotspot", "shadow"]:
        fail("fault_signatures must define hotspot, dust, shadow, defect")
    ok("fault signatures present for the 4 classes")

    # --- final line ---
    print(f"\n✔ SIM SPEC VERIFIED — {spec['sim_id']} {spec['version']} "
          f"(twin {site_lock['version']}, {len(spec['scenarios'])} events, {CHECKS} checks)")


if __name__ == "__main__":
    main()