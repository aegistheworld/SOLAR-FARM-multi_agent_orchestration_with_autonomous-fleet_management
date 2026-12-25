#!/usr/bin/env python3
"""Build sim/truth/truth.jsonl from the locked sim spec.

Every scenario event becomes one truth record: its window in seconds/ticks/hour-of-day,
severity, and its expected signature (fault signature × severity).
The header carries sim/twin identity and the clean (no-fault) windows.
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

# --- make scripts/10_sim_spec importable ---
sys.path.insert(0, str(ROOT / "scripts" / "10_sim_spec"))

from sim_clock import SimClock, load_sim_spec

SIM_LOCK = ROOT / "sim" / "sim_spec.lock"
TRUTH_DIR = ROOT / "sim" / "truth"
TRUTH_PATH = TRUTH_DIR / "truth.jsonl"

# --- signature fields that scale with severity (area_frac does not) ---
SCALED = ("delta_temp_c", "power_loss_pct")


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


def canonical_hash(spec: dict) -> str:
    """sha256 over the spec as canonical JSON — must equal the lock's hash."""
    blob = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def r(x: float, nd: int = 6) -> float:
    """Round to keep stored truth values free of float noise."""
    return round(float(x), nd)


def main() -> None:
    # --- 1) load sim spec and verify its lock before doing anything ---
    spec = load_sim_spec()
    if not SIM_LOCK.exists():
        abort("missing sim/sim_spec.lock — run validate_and_lock_sim.py first")
    lock = json.loads(SIM_LOCK.read_text())
    if canonical_hash(spec) != lock["hash"]:
        abort("sim spec drifted from its lock — re-lock before building truth")
    print(f"✔ sim spec locked ({spec['sim_id']} {spec['version']} · {lock['hash'][:12]}…)")

    # --- 2) the shared clock ---
    clock = SimClock(spec)
    tick_s = clock.tick_s

    # --- 3) header: sim identity, twin binding, clean (no-fault) windows ---
    events = sorted(spec["scenarios"], key=lambda e: int(e["start_s"]))
    spans = [(int(e["start_s"]), int(e["start_s"]) + int(e["duration_s"])) for e in events]
    clean, cursor = [], 0
    for s, e in spans:
        if s > cursor:
            clean.append([cursor, s])
        cursor = max(cursor, e)
    if cursor < clock.duration_s:
        clean.append([cursor, clock.duration_s])

    header = {
        "kind": "header",
        "sim_id": spec["sim_id"],
        "sim_version": spec["version"],
        "sim_spec_hash": lock["hash"],
        "site_id": spec["site_id"],
        "twin_spec_version": spec["twin"]["spec_version"],
        "twin_spec_hash": spec["twin"]["spec_hash"],
        "tick_s": tick_s,
        "duration_s": clock.duration_s,
        "event_count": len(events),
        "clean_windows": clean,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

    # --- 4) one truth record per injected event ---
    records = []
    for ev in events:
        cls = ev["class"]
        sev = float(ev["severity"])
        start_s = int(ev["start_s"])
        dur_s = int(ev["duration_s"])
        end_s = start_s + dur_s
        rec = {
            "kind": "event",
            "event_id": ev["id"],
            "class": cls,
            "start_s": start_s,
            "end_s": end_s,
            "start_tick": start_s // tick_s,
            "end_tick": end_s // tick_s,
            "start_hour": r(clock.hour_of_day(start_s // tick_s)),
            "end_hour": r(clock.hour_of_day(end_s // tick_s)),
            "severity": sev,
        }
        if cls == "intruder":
            # intruder: which object, where, and how the distance to the gate changes
            intr = spec["intruder"]
            dist0 = float(intr["approach_from_m"])
            speed = float(intr["approach_speed_mps"])
            rec["signature"] = {
                "object": ev["object"],
                "target": ev["target"],
                "approach_from_m": dist0,
                "approach_speed_mps": speed,
                "arrival_s": r(dist0 / speed, 3),
                "distance_at_start_m": r(dist0, 3),
                "distance_at_end_m": r(max(0.0, dist0 - speed * dur_s), 3),
            }
        else:
            # panel fault: expected signature = class signature × severity
            rec["panel"] = ev["panel"]
            sig = spec["fault_signatures"][cls]
            rec["signature"] = {
                k: (r(float(v) * sev) if k in SCALED else r(float(v)))
                for k, v in sig.items()
            }
        records.append(rec)

    # --- 5) write truth.jsonl: header line, then one line per event ---
    TRUTH_DIR.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(header, separators=(",", ":"))]
    lines += [json.dumps(rec, separators=(",", ":")) for rec in records]
    TRUTH_PATH.write_text("\n".join(lines) + "\n")
    print(f"✔ {len(records)} truth records built")
    print(f"✔ clean windows: {clean}")
    print(f"✔ wrote sim/truth/truth.jsonl ({len(lines)} lines)")
    print(f"\n✔ TRUTH BUILT — {spec['sim_id']} {spec['version']} · {len(records)} events")


if __name__ == "__main__":
    main()