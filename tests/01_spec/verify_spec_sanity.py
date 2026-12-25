#!/usr/bin/env python3
"""
verify_spec_sanity.py — physical plausibility checks on the locked site spec.

The lock proves the spec has NOT CHANGED (hash).
These checks prove the numbers INSIDE it agree with each other:
counts add up, clearances fit, sensor envelopes cover the environment.

Read-only: nothing written, no version bump.
"""

import json
import math
import sys
from pathlib import Path

import yaml

# --- locate the project root from this file's own path (works at any folder depth) ---
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"
SPEC_PATH = ROOT / "config" / "site_spec.yaml"
LOCK_PATH = ROOT / "config" / "site_spec.lock"

# --- shared counters for the pass / fail lines ---
CHECKS = 0
FAILS = 0


def good(message):
    """Print one passing check."""
    global CHECKS
    CHECKS += 1
    print(f"✔ {message}")


def bad(message):
    """Print one failing check and remember that something failed."""
    global CHECKS, FAILS
    CHECKS += 1
    FAILS += 1
    print(f"❌ {message}")


def covers(outer, inner):
    """True when the numeric range 'outer' completely contains 'inner'."""
    return outer[0] <= inner[0] and outer[1] >= inner[1]


def main():
    spec = yaml.safe_load(SPEC_PATH.read_text())
    lock = json.loads(LOCK_PATH.read_text())

    # ---- 1. the spec we check must be the locked one ----
    if (spec.get("version") != lock.get("version")
            or (spec.get("versioning") or {}).get("spec_hash") != lock.get("hash")):
        bad("spec does not match the lock — relock first")
        return 1
    good(f"spec matches lock ({lock['version']}, {str(lock['hash'])[:12]}…)")

    arr, st, blk = spec["array"], spec["strings"], spec["block"]
    rob, sens, ter = spec["robots"], spec["sensors"], spec["terrain"]
    rows, ppr = arr["rows"], arr["panels_per_row"]

    # ---- 2. counts add up ----
    if rows * ppr != arr["panel_count"]:
        bad(f"array: {rows} rows × {ppr}/row = {rows * ppr} != panel_count {arr['panel_count']}")
    else:
        good(f"array: {rows} rows × {ppr} panels = {arr['panel_count']} panels")

    if st["count"] * st["panels_per_string"] != arr["panel_count"]:
        bad(f"strings: {st['count']} × {st['panels_per_string']} != {arr['panel_count']} panels")
    else:
        good(f"strings: {st['count']} × {st['panels_per_string']} = {arr['panel_count']} panels")

    # ---- 3. the string rows cover every row exactly once ----
    all_rows = []
    for sid in [k for k in st if k.startswith("S-")]:
        all_rows += list(st[sid]["rows"])
    if sorted(all_rows) != list(range(1, rows + 1)):
        bad(f"string rows do not cover 1..{rows} exactly once")
    else:
        good(f"string rows cover 1..{rows} exactly once")

    # ---- 4. each string's panel ID range matches its rows ----
    for sid in [k for k in st if k.startswith("S-")]:
        first, last = st[sid]["panels"]
        got = (int(first.split("-")[1]), int(last.split("-")[1]))
        want = ((min(st[sid]["rows"]) - 1) * ppr + 1, max(st[sid]["rows"]) * ppr)
        if got != want:
            bad(f"{sid}: panels {first}–{last} do not match rows {st[sid]['rows']}")
        else:
            good(f"{sid}: rows {st[sid]['rows'][0]}–{st[sid]['rows'][-1]} → {first}–{last}")

    # ---- 5. every string has its own disconnect switch ----
    for sid in [k for k in st if k.startswith("S-")]:
        ds = [a for a, v in spec["assets"].items()
              if v.get("type") == "disconnect" and v.get("string") == sid]
        if not ds:
            bad(f"{sid}: no disconnect switch in assets")
        else:
            good(f"{sid}: disconnect {ds[0]}")

    # ---- 6. panel tilt geometry: ground depth / height rise / row clearance ----
    L, W = arr["panel"]["dims_m"]
    tilt = math.radians(arr["panel"]["tilt_deg"])
    depth = L * math.cos(tilt)   # ground distance the tilted panel spans across the rows
    rise = L * math.sin(tilt)    # height the top edge gains over the bottom edge
    pitch = arr["row_pitch_m"]
    clear = pitch - depth
    aisle = rob["rover"]["aisle_width_m"]
    if clear <= 0:
        bad(f"row pitch {pitch} m < panel depth {depth:.2f} m — rows overlap")
    elif clear < aisle:
        bad(f"row clearance {clear:.2f} m < rover aisle {aisle} m — rover cannot pass")
    else:
        good(f"row clearance: pitch {pitch} − depth {depth:.2f} = {clear:.2f} m ≥ rover aisle {aisle} m")

    # ---- 7. panel top stays below the sensor pole and below the fence ----
    top = arr["mount_height_m"] + rise
    if top >= sens["pole_height_m"]:
        bad(f"panel top {top:.2f} m ≥ sensor pole {sens['pole_height_m']} m")
    elif top >= blk["fence"]["height_m"]:
        bad(f"panel top {top:.2f} m ≥ fence {blk['fence']['height_m']} m")
    else:
        good(f"panel top {top:.2f} m < pole {sens['pole_height_m']} m and fence {blk['fence']['height_m']} m")

    # ---- 8. array bounding box fits inside the block footprint (long side to long side) ----
    ext_north = (rows - 1) * pitch + depth   # extent across the rows
    ext_east = ppr * L                       # extent along one row
    need, have = sorted([ext_north, ext_east]), sorted(blk["footprint_m"])
    if need[0] > have[0] or need[1] > have[1]:
        bad(f"array {ext_north:.1f} × {ext_east:.1f} m does not fit block {blk['footprint_m']} m")
    else:
        good(f"array {ext_north:.1f} × {ext_east:.1f} m fits block {blk['footprint_m'][0]} × {blk['footprint_m'][1]} m")

    # ---- 9. gate and access road can take the rover ----
    gate, road = blk["gate"]["width_m"], blk["access_road"]["width_m"]
    if gate < road:
        bad(f"gate {gate} m narrower than access road {road} m")
    elif road < aisle:
        bad(f"access road {road} m narrower than rover aisle {aisle} m")
    else:
        good(f"gate {gate} m ≥ road {road} m ≥ rover aisle {aisle} m")

    # ---- 10. drone AGL range equals its corridor ----
    agl, corridor = list(rob["drone"]["agl_m"]), list(spec["zones"]["zone_drone_corridor"]["agl_m"])
    if agl != corridor:
        bad(f"drone AGL {agl} != zone_drone_corridor {corridor}")
    else:
        good(f"drone AGL {agl} matches zone_drone_corridor")

    # ---- 11. sensor envelopes cover the terrain envelope ----
    therm = sens["intrinsics"]["thermal"]["temperature_range_c"]
    if not covers(therm, ter["temp_c"]) or therm[1] < ter["surface_temp_c_max"]:
        bad(f"thermal range {therm} does not cover terrain {ter['temp_c']} / surface max {ter['surface_temp_c_max']}")
    else:
        good(f"thermal range {therm} covers terrain {ter['temp_c']} and surface max {ter['surface_temp_c_max']}")

    wx = sens["intrinsics"]["weather"]["channels"]
    for name, rng, env in [
        ("irradiance", wx["irradiance_wm2"]["range"], ter["irradiance_w_m2"]),
        ("air temperature", wx["air_temperature_c"]["range"], ter["temp_c"]),
        ("wind speed", wx["wind_speed_ms"]["range"], ter["wind_mps"]),
        ("humidity", wx["humidity_pct"]["range"], ter["humidity_pct"]),
    ]:
        if not covers(rng, env):
            bad(f"weather {name} range {rng} does not cover terrain {env}")
        else:
            good(f"weather {name} {rng} covers terrain {env}")

    if wx["wind_speed_ms"]["range"][1] < ter["gust_mps_max"]:
        bad(f"weather wind max {wx['wind_speed_ms']['range'][1]} < gust {ter['gust_mps_max']}")
    else:
        good(f"weather wind range covers gusts ({ter['gust_mps_max']} m/s)")

    # ---- 12. sensor IDs unique, thermal camera count = perimeter poles ----
    fam = ["thermal", "rgb", "lidar", "radar", "weather", "inverter_telemetry"]
    ids = [i for f in fam for i in sens[f]]
    if len(ids) != len(set(ids)):
        bad("duplicate sensor IDs across families")
    else:
        good(f"sensor IDs unique: {len(ids)} across {len(fam)} families")

    if len(sens["thermal"]) != blk["perimeter_poles"]:
        bad(f"{len(sens['thermal'])} thermal cameras != {blk['perimeter_poles']} perimeter poles")
    else:
        good(f"{len(sens['thermal'])} thermal cameras = {blk['perimeter_poles']} perimeter poles")

    # ---- final line ----
    if FAILS:
        print(f"\n❌ SPEC SANITY FAILED — {FAILS} of {CHECKS} checks failed")
        return 1
    print(f"\n✔ SPEC SANITY VERIFIED — {CHECKS} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())