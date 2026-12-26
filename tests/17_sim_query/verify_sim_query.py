#!/usr/bin/env python3
"""Verify the sim query interface (query_sim.py) against the produced streams."""

import sys
from pathlib import Path
import contextlib
import io

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the project scripts importable ---
for sub in ("10_sim_spec", "09_coverage", "12_sim_thermal", "17_sim_query"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import query_sim as qs

CHECKS = 0


def ok(msg: str) -> None:
    """Record one passed check."""
    global CHECKS
    CHECKS += 1
    print("✓", msg)


def fail(msg: str) -> None:
    """Print the failing check and exit non-zero."""
    print("❌", msg)
    sys.exit(1)


def expect_exit(fn, msg: str) -> None:
    """A refusal is a pass: the call must end with SystemExit (its ❌ line silenced)."""
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            fn()
        except SystemExit:
            ok(f"refused: {msg}")
            return
    fail(f"expected a refusal — {msg}")


def main() -> None:
    q = qs.SimQuery()

    # --- 1) the query loaded only streams whose headers match the sim lock ---
    if q.data["thermal"][0]["sim_spec_hash"] != q.sim_lock["hash"]:
        fail("thermal header does not match the sim lock")
    for fam in ("thermal", "rgb", "lidar", "radar", "weather", "inverter_telemetry"):
        if q.data[fam][0]["sim_spec_hash"] != q.sim_lock["hash"]:
            fail(f"{fam} header does not match the sim lock")
    ok("all six stream headers match the sim lock")

    # --- 2) snapshot(tick 0): clean, all six streams have data ---
    s0 = q.snapshot(0)
    if s0["events"]:
        fail("tick 0 should be clean")
    for fam in ("thermal", "rgb", "lidar", "radar", "weather", "inverter_telemetry"):
        if fam not in s0["streams"]:
            fail(f"snapshot(0) is missing {fam}")
    if s0["streams"]["radar"].get("intruder"):
        fail("tick 0 should have no intruder")
    ok("snapshot(0): clean, all six streams present, no intruder")

    # --- 3) snapshot(300): EV-001 hotspot on P-0021 ---
    s300 = q.snapshot(300)
    ids = [e["event_id"] for e in s300["events"]]
    if ids != ["EV-001"]:
        fail(f"snapshot(300) events {ids} != ['EV-001']")
    if s300["events"][0]["panel"] != "P-0021":
        fail("snapshot(300): EV-001 is not on P-0021")
    ok("snapshot(300): EV-001 hotspot P-0021 active")

    # --- 4) camera query TH-01 / P-0021 @ 300 ≈ baseline + 16 °C (severity 0.8 × 20) ---
    r300 = q.camera_panel("TH-01", "P-0021", 300)
    want = r300["baseline_c"] + 16.0
    if abs(r300["value_c"] - want) > 4.0:
        fail(f"TH-01 P-0021 @300 = {r300['value_c']} °C, expected ≈ {want:.2f}")
    if r300["events"] != ["EV-001"]:
        fail(f"TH-01 P-0021 @300 events {r300['events']} != ['EV-001']")
    ok(f"TH-01 P-0021 @300: {r300['value_c']} °C ≈ {want:.2f} (baseline {r300['baseline_c']})")

    # --- 5) camera query TH-01 / P-0021 @ 0 ≈ baseline (clean) ---
    r0 = q.camera_panel("TH-01", "P-0021", 0)
    if abs(r0["value_c"] - r0["baseline_c"]) > 4.0:
        fail(f"TH-01 P-0021 @0 = {r0['value_c']} °C, expected ≈ {r0['baseline_c']}")
    if r0["events"]:
        fail(f"TH-01 P-0021 @0 events {r0['events']} != []")
    ok(f"TH-01 P-0021 @0: {r0['value_c']} °C ≈ baseline {r0['baseline_c']} (clean)")

    # --- 6) RGB query RGB-06 / P-0012 @ 600 ≈ dust blend [112, 110, 112] ---
    r600 = q.camera_panel("RGB-06", "P-0012", 600)
    v = r600["value_rgb"]
    for got, want_v in zip(v, (112, 110, 112)):
        if abs(got - want_v) > 10:
            fail(f"RGB-06 P-0012 @600 = {v}, expected ≈ [112, 110, 112]")
    ok(f"RGB-06 P-0012 @600: rgb {v} ≈ [112, 110, 112] (dust blend)")

    # --- 7) snapshot(1500): intruder detected ---
    s1500 = q.snapshot(1500)
    if not s1500["streams"]["radar"].get("intruder"):
        fail("snapshot(1500): intruder not flagged")
    ok("snapshot(1500): intruder flagged in radar")

    # --- 8) snapshot(700): dust loss sits on S-01 only ---
    inv = q.snapshot(700)["streams"]["inverter_telemetry"]
    s1, s2 = inv["string_current_a"]["S-01"], inv["string_current_a"]["S-02"]
    if not (s1 < s2 * 0.97):
        fail(f"snapshot(700): S-01 {s1} should be below S-02 {s2} (dust loss)")
    ok(f"snapshot(700): S-01 {s1} < S-02 {s2} — dust loss on the right string")

    # --- 9) refusals: bad camera / panel / tick / non-sample tick / out of window ---
    expect_exit(lambda: q.camera_panel("TH-02", "P-0012", 300),
                "camera does not see panel (not in coverage)")
    expect_exit(lambda: q.camera_panel("TH-01", "P-0021", 301),
                "thermal tick that is not a sample")
    expect_exit(lambda: q.snapshot(1800),
                "tick outside the sim window")
    expect_exit(lambda: q.camera_panel("TH-99", "P-0021", 300),
                "unknown camera")
    expect_exit(lambda: q.camera_panel("TH-01", "P-9999", 300),
                "unknown panel")

    # --- final line ---
    print(f"\n✔ SIM QUERY VERIFIED — {q.sim_spec['sim_id']} {q.sim_spec['version']} · "
          f"snapshot + camera/panel + 5 refusals · {CHECKS} checks")


if __name__ == "__main__":
    main()