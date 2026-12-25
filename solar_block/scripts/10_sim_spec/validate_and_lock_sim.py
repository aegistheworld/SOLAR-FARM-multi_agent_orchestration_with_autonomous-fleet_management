#!/usr/bin/env python3
"""Validate solar_block/sim/sim_spec.yaml against the locked twin, then lock it.

Checks every value (ids, window, rates, events), computes a canonical sha256,
and writes sim/sim_spec.lock (+ appends sim/sim_spec_history.jsonl).
A changed spec is refused unless its `version` was bumped first.
"""

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- files this script reads and writes ---
SIM_SPEC = ROOT / "sim" / "sim_spec.yaml"           # input: simulation definition
SIM_LOCK = ROOT / "sim" / "sim_spec.lock"           # output: hash record
SIM_HISTORY = ROOT / "sim" / "sim_spec_history.jsonl"
SITE_LOCK = ROOT / "config" / "site_spec.lock"      # the twin it must match
SITE_SPEC = ROOT / "config" / "site_spec.yaml"
BASELINES = ROOT / "config" / "panel_baselines.json"

# --- fixed vocabulary (from the architecture, not from the data) ---
STREAMS = ["thermal", "rgb", "lidar", "radar", "weather", "inverter_telemetry"]
FAULT_CLASSES = ["hotspot", "dust", "shadow", "defect"]
REQUIRED_KEYS = [
    "sim_id", "site_id", "version", "twin", "clock", "seed",
    "sampling_interval_s", "environment", "noise", "fault_signatures",
    "intruder", "scenarios",
]


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


def canonical_hash(spec: dict) -> str:
    """sha256 over the spec as canonical JSON (sorted keys, no spaces)."""
    blob = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def parse_hour(text: str) -> float:
    """'09:00' -> 9.0 (hour-of-day as a float)."""
    hh, mm = str(text).split(":")
    return int(hh) + int(mm) / 60.0


def main() -> None:
    # --- load the spec and the twin files it must agree with ---
    if not SIM_SPEC.exists():
        abort(f"missing sim spec: {SIM_SPEC}")
    spec = yaml.safe_load(SIM_SPEC.read_text())
    site_lock = json.loads(SITE_LOCK.read_text())
    site = yaml.safe_load(SITE_SPEC.read_text())
    baselines = json.loads(BASELINES.read_text())

    # --- 1) every required top-level key is present ---
    missing = [k for k in REQUIRED_KEYS if k not in spec]
    if missing:
        abort(f"sim spec is missing keys: {missing}")
    print("✔ required keys present")

    # --- 2) this sim was built against the currently locked twin ---
    if spec["site_id"] != site_lock["site_id"]:
        abort(f"site_id {spec['site_id']} != locked site {site_lock['site_id']}")
    if (spec["twin"]["spec_version"] != site_lock["version"]
            or spec["twin"]["spec_hash"] != site_lock["hash"]):
        abort("twin block (spec_version/spec_hash) does not match the locked site spec")
    print(f"✔ twin matches the site lock ({site_lock['version']} · {site_lock['hash'][:12]}…)")

    # --- 3) clock block: window must sit inside the baseline anchors ---
    clock = spec["clock"]
    start_hour = parse_hour(clock["start_hour"])
    duration_s = int(clock["duration_s"])
    tick_s = int(clock["tick_s"])
    if duration_s <= 0 or tick_s <= 0 or duration_s % tick_s != 0:
        abort("clock invalid: duration_s/tick_s must be positive and duration a multiple of tick")
    anchors = sorted({parse_hour(p["hour"]) for p in next(iter(baselines["baselines"].values()))["curve"]})
    end_hour = start_hour + duration_s / 3600.0
    if start_hour < min(anchors) or end_hour > max(anchors):
        abort(f"sim window {start_hour:.2f}–{end_hour:.2f} h is outside baseline anchors {anchors}")
    print(f"✔ window {start_hour:.2f}–{end_hour:.2f} h sits inside the baseline anchors")

    # --- 4) sampling intervals: one per stream, multiple of the tick ---
    intervals = spec["sampling_interval_s"]
    if sorted(intervals) != sorted(STREAMS):
        abort(f"sampling_interval_s keys must be exactly {STREAMS}, got {sorted(intervals)}")
    for name, value in intervals.items():
        if int(value) <= 0 or int(value) % tick_s != 0:
            abort(f"sampling interval for {name} must be a positive multiple of tick_s")
    print("✔ sampling intervals valid for all 6 streams")

    # --- 5) environment inputs + the baseline curve file it points at ---
    env = spec["environment"]
    if not (ROOT / env["curve_source"]).exists():
        abort(f"environment.curve_source not found: {env['curve_source']}")
    if env["interpolation"] != "piecewise_linear":
        abort("environment.interpolation must be piecewise_linear")
    wind_lo, wind_hi = site["terrain"]["wind_mps"]
    hum_lo, hum_hi = site["terrain"]["humidity_pct"]
    if not (wind_lo <= float(env["wind_speed_ms"]) <= wind_hi):
        abort("environment.wind_speed_ms is outside the terrain wind range")
    if not (hum_lo <= float(env["humidity_pct"]) <= hum_hi):
        abort("environment.humidity_pct is outside the terrain humidity range")
    print("✔ environment valid and the baseline curve source exists")

    # --- 6) noise + fault signatures + intruder parameters ---
    inv_noise = spec["noise"]["inverter_telemetry"]
    if inv_noise.get("mode") != "relative_pct" or float(inv_noise.get("sigma_pct", 0)) <= 0:
        abort("noise.inverter_telemetry must be {mode: relative_pct, sigma_pct > 0}")
    sigs = spec["fault_signatures"]
    if sorted(sigs) != sorted(FAULT_CLASSES):
        abort(f"fault_signatures must define exactly {FAULT_CLASSES}")
    for cls, sig in sigs.items():
        if "delta_temp_c" not in sig and "power_loss_pct" not in sig:
            abort(f"fault signature {cls} has neither delta_temp_c nor power_loss_pct")
        if not (0 < float(sig["area_frac"]) <= 1):
            abort(f"fault signature {cls}: area_frac must be in (0, 1]")
    if float(spec["intruder"]["approach_from_m"]) <= 0 or float(spec["intruder"]["approach_speed_mps"]) <= 0:
        abort("intruder approach values must be positive")
    print("✔ noise, fault signatures and intruder parameters valid")

    # --- 7) scenario events: ids, panels, gate, times, overlaps ---
    panels = set(baselines["baselines"])
    gate_id = site["block"]["gate"]["id"]
    events = spec["scenarios"]
    if not events:
        abort("scenarios list is empty")
    seen_ids = set()
    prev_end = 0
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
        if start_s < prev_end:
            abort(f"{eid}: overlaps the previous event (prev ends at {prev_end}s)")
        prev_end = start_s + dur_s
        if cls == "intruder":
            if ev.get("target") != gate_id:
                abort(f"{eid}: intruder target must be the gate {gate_id}")
            if ev.get("object") not in ("person", "vehicle"):
                abort(f"{eid}: intruder object must be person or vehicle")
        elif ev.get("panel") not in panels:
            abort(f"{eid}: panel {ev.get('panel')} does not exist")
    print(f"✔ {len(events)} scenario events valid (ids, panels, gate, times, no overlap)")

    # --- 8) hash, then lock (unchanged = no-op; changed = version must be bumped) ---
    h = canonical_hash(spec)
    print(f"✔ sim_spec hash = {h}")
    previous = json.loads(SIM_LOCK.read_text()) if SIM_LOCK.exists() else None
    if previous and previous["hash"] == h:
        print(f"✔ already locked: {spec['sim_id']} {spec['version']} — unchanged, nothing written")
        return
    if previous and previous["version"] == spec["version"]:
        abort(f"spec changed but version is still {spec['version']} — bump it (e.g. v0.2) and rerun")

    now = datetime.now(timezone.utc).isoformat()
    SIM_LOCK.write_text(json.dumps({
        "sim_id": spec["sim_id"],
        "version": spec["version"],
        "hash": h,
        "locked_at": now,
    }, indent=2) + "\n")
    with SIM_HISTORY.open("a") as f:
        f.write(json.dumps({
            "event": "locked",
            "sim_id": spec["sim_id"],
            "version": spec["version"],
            "hash": h,
            "at": now,
        }) + "\n")
    print(f"✔ locked: {spec['sim_id']} {spec['version']} — wrote sim/sim_spec.lock")


if __name__ == "__main__":
    main()