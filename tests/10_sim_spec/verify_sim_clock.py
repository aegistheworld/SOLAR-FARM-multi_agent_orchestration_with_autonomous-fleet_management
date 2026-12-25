#!/usr/bin/env python3
"""Verify sim_clock.py — tick ↔ sim time, sampling ticks, bad intervals rejected."""
import sys
from pathlib import Path

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make scripts/10_sim_spec importable as modules ---
sys.path.insert(0, str(ROOT / "scripts" / "10_sim_spec"))

from sim_clock import SimClock, load_sim_spec, parse_hour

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


def main() -> None:
    # --- build the clock from the locked sim spec ---
    spec = load_sim_spec()
    clock = SimClock(spec)

    # --- 1) tick 0 is the start hour ---
    if abs(clock.hour_of_day(0) - parse_hour(spec["clock"]["start_hour"])) > 1e-9:
        fail("hour_of_day(0) does not equal start_hour")
    ok(f"tick 0 = {spec['clock']['start_hour']} ({clock.start_hour} h)")

    # --- 2) tick count and seconds ---
    if clock.n_ticks != clock.duration_s // clock.tick_s:
        fail("n_ticks is wrong")
    if clock.seconds(0) != 0 or clock.seconds(1) != clock.tick_s:
        fail("seconds() is wrong")
    ok(f"n_ticks = {clock.n_ticks}, tick_s = {clock.tick_s}, duration_s = {clock.duration_s}")

    # --- 3) time is monotonic and ends inside the window ---
    if not clock.hour_of_day(clock.n_ticks - 1) > clock.hour_of_day(0):
        fail("hour_of_day is not increasing")
    ok(f"hour_of_day {clock.hour_of_day(0):.4f} → {clock.hour_of_day(clock.n_ticks - 1):.4f}")

    # --- 4) every stream gets samples at its interval ---
    for name, interval in spec["sampling_interval_s"].items():
        ticks = clock.sample_ticks(interval)
        if not ticks or ticks[0] != 0:
            fail(f"{name}: sample_ticks must start at tick 0")
        if any(t >= clock.n_ticks for t in ticks):
            fail(f"{name}: a sample tick falls outside the timeline")
        gaps = {ticks[i + 1] - ticks[i] for i in range(len(ticks) - 1)}
        if gaps and gaps != {int(interval) // clock.tick_s}:
            fail(f"{name}: samples are not evenly spaced")
        ok(f"{name}: {len(ticks)} samples every {interval}s")

    # --- 5) a non-multiple interval is rejected loudly ---
    bad = {"clock": {"start_hour": "09:00", "duration_s": 1800, "tick_s": 2}}
    try:
        SimClock(bad).sample_ticks(3)
        fail("sample_ticks accepted a non-multiple interval")
    except ValueError:
        ok("non-multiple interval rejected with ValueError")

    # --- final line ---
    print(f"\n✔ SIM CLOCK VERIFIED — {spec['clock']['start_hour']} + {clock.duration_s}s, "
          f"{len(spec['sampling_interval_s'])} streams, {CHECKS} checks")


if __name__ == "__main__":
    main()