#!/usr/bin/env python3
"""Verify sim/truth/truth.jsonl — recomputed exactly from the locked sim spec."""

import json
import sys
from pathlib import Path

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make scripts/10_sim_spec importable ---
sys.path.insert(0, str(ROOT / "scripts" / "10_sim_spec"))

from sim_clock import SimClock, load_sim_spec

TRUTH_PATH = ROOT / "sim" / "truth" / "truth.jsonl"
SIM_LOCK = ROOT / "sim" / "sim_spec.lock"

CHECKS = 0
SCALED = ("delta_temp_c", "power_loss_pct")


def ok(msg: str) -> None:
    """Record one passed check."""
    global CHECKS
    CHECKS += 1
    print("✓", msg)


def fail(msg: str) -> None:
    """Print the failing check and exit non-zero."""
    print("❌", msg)
    sys.exit(1)


def main() -> None:
    # --- load sim spec, its lock, and the truth file ---
    spec = load_sim_spec()
    lock = json.loads(SIM_LOCK.read_text())
    clock = SimClock(spec)
    if not TRUTH_PATH.exists():
        fail("missing sim/truth/truth.jsonl — run build_truth.py first")
    objs = [json.loads(line) for line in TRUTH_PATH.read_text().splitlines() if line.strip()]
    header, events = objs[0], objs[1:]

    # --- 1) header matches the locked sim spec and the twin ---
    if header.get("kind") != "header":
        fail("first line of truth.jsonl is not a header")
    if header["sim_id"] != spec["sim_id"] or header["sim_version"] != spec["version"]:
        fail("header sim_id/sim_version do not match the sim spec")
    if header["sim_spec_hash"] != lock["hash"]:
        fail("header sim_spec_hash does not match the sim lock")
    if header["twin_spec_hash"] != spec["twin"]["spec_hash"]:
        fail("header twin_spec_hash does not match the sim spec's twin binding")
    if header["tick_s"] != clock.tick_s or header["duration_s"] != clock.duration_s:
        fail("header tick_s/duration_s do not match the sim clock")
    ok("header matches the locked sim spec and the twin")

    # --- 2) one truth record per scenario, same ids ---
    sim_ids = sorted(e["id"] for e in spec["scenarios"])
    truth_ids = sorted(e["event_id"] for e in events)
    if truth_ids != sim_ids:
        fail(f"truth ids {truth_ids} != sim scenario ids {sim_ids}")
    if header["event_count"] != len(events):
        fail("header event_count does not match the number of records")
    ok(f"{len(events)} truth records for {len(sim_ids)} sim scenarios")

    # --- 3) each record's window, ticks, hours and severity match its sim event ---
    src_by_id = {e["id"]: e for e in spec["scenarios"]}
    for rec in events:
        src = src_by_id[rec["event_id"]]
        s, d = int(src["start_s"]), int(src["duration_s"])
        e = s + d
        if rec["class"] != src["class"]:
            fail(f"{rec['event_id']}: class mismatch")
        if rec["start_s"] != s or rec["end_s"] != e:
            fail(f"{rec['event_id']}: window mismatch")
        if rec["start_tick"] != s // clock.tick_s or rec["end_tick"] != e // clock.tick_s:
            fail(f"{rec['event_id']}: tick mismatch")
        if abs(rec["start_hour"] - clock.hour_of_day(s // clock.tick_s)) > 1e-5:
            fail(f"{rec['event_id']}: start_hour mismatch")
        if abs(rec["end_hour"] - clock.hour_of_day(e // clock.tick_s)) > 1e-5:
            fail(f"{rec['event_id']}: end_hour mismatch")
        if abs(rec["severity"] - float(src["severity"])) > 1e-12:
            fail(f"{rec['event_id']}: severity mismatch")
    ok("windows, ticks, hours and severity match the sim spec")

    # --- 4) fault signatures recompute exactly: signature × severity ---
    for rec in events:
        if rec["class"] == "intruder":
            continue
        src = src_by_id[rec["event_id"]]
        if rec["panel"] != src["panel"]:
            fail(f"{rec['event_id']}: panel mismatch")
        sig = spec["fault_signatures"][rec["class"]]
        sev = rec["severity"]
        for k, v in sig.items():
            want = round(float(v) * sev, 6) if k in SCALED else round(float(v), 6)
            if abs(rec["signature"][k] - want) > 1e-6:
                fail(f"{rec['event_id']}: signature {k} = {rec['signature'][k]} != {want}")
    ok("fault signatures recompute exactly (fault_signatures × severity)")

    # --- 5) intruder signature is valid ---
    intr = spec["intruder"]
    intr_recs = [r for r in events if r["class"] == "intruder"]
    if not intr_recs:
        fail("no intruder truth record found")
    for rec in intr_recs:
        src = src_by_id[rec["event_id"]]
        sig = rec["signature"]
        if sig["object"] != src["object"] or sig["target"] != src["target"]:
            fail(f"{rec['event_id']}: intruder object/target mismatch")
        arrival = round(float(intr["approach_from_m"]) / float(intr["approach_speed_mps"]), 3)
        if abs(sig["arrival_s"] - arrival) > 1e-6:
            fail(f"{rec['event_id']}: arrival_s mismatch")
        if sig["distance_at_end_m"] != 0.0:
            fail(f"{rec['event_id']}: intruder should end at the gate (distance 0)")
    ok("intruder signature valid (approach, arrival, ends at the gate)")

    # --- 6) clean windows are the exact complement of the event windows ---
    spans = sorted((r["start_s"], r["end_s"]) for r in events)
    want, cursor = [], 0
    for s, e in spans:
        if s > cursor:
            want.append([cursor, s])
        cursor = max(cursor, e)
    if cursor < clock.duration_s:
        want.append([cursor, clock.duration_s])
    if header["clean_windows"] != want:
        fail(f"clean windows {header['clean_windows']} != expected {want}")
    ok(f"clean windows exact: {want}")

    # --- 7) overlaps allowed only across different panels (never two intruders) ---
    last_end = {}
    intruder_end = 0
    for rec in sorted(events, key=lambda r: int(r["start_s"])):
        if rec["class"] == "intruder":
            if int(rec["start_s"]) < intruder_end:
                fail("overlapping intruder windows in truth")
            intruder_end = int(rec["end_s"])
        else:
            pid = rec["panel"]
            if int(rec["start_s"]) < last_end.get(pid, 0):
                fail(f"overlapping truth windows on panel {pid}")
            last_end[pid] = int(rec["end_s"])
    ok("overlaps exist only across different panels")

    # --- final line ---
    print(f"\n✔ TRUTH VERIFIED — {spec['sim_id']} {spec['version']} · {len(events)} events "
          f"· clean {want} · {CHECKS} checks")


if __name__ == "__main__":
    main()