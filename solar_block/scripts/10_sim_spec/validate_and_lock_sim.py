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
    "intruder", "scenarios", "rgb_appearance", "lidar_sim", "radar_sim",
    "inverter_sim",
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

        # --- 6b) rendering / electrical blocks: values must be physically sane ---
    app = spec["rgb_appearance"]
    for key in ("ground_rgb", "panel_rgb"):
        rgb = app.get(key)
        if not (isinstance(rgb, list) and len(rgb) == 3 and all(0 <= int(v) <= 255 for v in rgb)):
            abort(f"rgb_appearance.{key} must be 3 channels in 0..255")
    tints = app.get("fault_tint", {})
    if sorted(tints) != sorted(FAULT_CLASSES):
        abort(f"rgb_appearance.fault_tint must define exactly {FAULT_CLASSES}")
    for cls, t in tints.items():
        if t is None:
            continue
        if not (isinstance(t, list) and len(t) == 3 and all(0 <= int(v) <= 255 for v in t)):
            abort(f"rgb_appearance.fault_tint.{cls} must be null or 3 channels in 0..255")
    print("✔ rgb_appearance valid")

    ls = spec["lidar_sim"]
    if not (0 < float(ls["azimuth_step_deg"]) <= 360) or not (0 < float(ls["elevation_step_deg"]) <= 30):
        abort("lidar_sim: azimuth step in (0, 360], elevation step in (0, 30]")
    print("✔ lidar_sim valid")

    rad = spec["radar_sim"]
    r_intr = site["sensors"]["intrinsics"]["radar"]
    az_lim = float(r_intr["hfov_deg"]) / 2.0
    r_lo, r_hi = [float(v) for v in r_intr["range_m"]]
    if not rad.get("static_clutter"):
        abort("radar_sim.static_clutter must not be empty")
    for i, c in enumerate(rad["static_clutter"]):
        if not (r_lo <= float(c["range_m"]) <= r_hi):
            abort(f"radar_sim.static_clutter[{i}] range outside the radar range")
        if not (-az_lim <= float(c["azimuth_deg"]) <= az_lim):
            abort(f"radar_sim.static_clutter[{i}] azimuth outside the radar FOV")
    print("✔ radar_sim valid")

    inv = spec["inverter_sim"]
    if (float(inv["string_voltage_v"]) <= 0
            or not (0 < float(inv["nominal_efficiency_pct"]) <= 100)
            or float(inv["temp_rise_c_at_full_load"]) < 0):
        abort("inverter_sim values invalid")
    print("✔ inverter_sim valid")

    if spec["intruder"].get("approach_side") not in ("inside", "outside"):
        abort("intruder.approach_side must be inside or outside")
    if not (0.0 <= float(spec["environment"]["wind_direction_deg"]) <= 360.0):
        abort("environment.wind_direction_deg must be 0..360")
    print("✔ intruder.approach_side and wind direction valid")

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

    # --- 7b) degradations: negative scenarios for HOLD-SAFE testing ---
    degs = spec.get("degradations", [])
    deg_ids = set()
    deg_last = {}
    sensors_all = (list(site["sensors"]["thermal"]) + list(site["sensors"]["rgb"])
                   + list(site["sensors"]["lidar"]) + list(site["sensors"]["radar"])
                   + list(site["sensors"]["weather"]) + list(site["sensors"]["inverter_telemetry"]))
    for dg in sorted(degs, key=lambda d: int(d["start_s"])):
        did = dg["id"]
        if did in deg_ids:
            abort(f"duplicate degradation id: {did}")
        deg_ids.add(did)
        if dg.get("class") != "sensor_dropout":
            abort(f"{did}: unknown degradation class {dg.get('class')}")
        sid = dg.get("sensor")
        if sid not in sensors_all:
            abort(f"{did}: unknown sensor {sid}")
        s, dur = int(dg["start_s"]), int(dg["duration_s"])
        if s < 0 or dur <= 0 or s + dur > duration_s:
            abort(f"{did}: window outside the sim timeline")
        if s < deg_last.get(sid, 0):
            abort(f"{did}: overlaps another degradation on {sid}")
        deg_last[sid] = s + dur
    print(f"✔ {len(degs)} degradation(s) valid (sensor_dropout · ids · windows)")

    # --- 7c) stream contract: one definition of every stream ---
    sc = spec["stream_contract"]["streams"]
    if sorted(sc) != sorted(STREAMS):
        abort(f"stream_contract must define exactly {STREAMS}")
    for fam, c in sc.items():
        for key in ("dir", "index", "kind", "topic", "msg_type", "encoding", "units", "frame"):
            if key not in c:
                abort(f"stream_contract.{fam} missing {key}")
        if "{sensor}" not in c["topic"]:
            abort(f"stream_contract.{fam}.topic must contain {{sensor}}")
        if c["kind"] not in ("frame", "json"):
            abort(f"stream_contract.{fam}.kind must be frame or json")
        if c["frame"] not in ("sensor", "world"):
            abort(f"stream_contract.{fam}.frame must be sensor or world")
    print("✔ stream_contract valid (6 families · topics · encodings · frames)")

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