#!/usr/bin/env python3
"""Verify the weather stream in sim/out/weather against the locked inputs."""

import json
import sys
from pathlib import Path

import numpy as np

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the project scripts importable ---
for sub in ("10_sim_spec", "09_coverage", "12_sim_thermal", "15_sim_telemetry_weather"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_weather_stream as bw
import build_thermal_stream as th

OUT_ROOT = ROOT / "sim" / "out"
PATH = OUT_ROOT / "weather" / "weather.jsonl"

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
    # --- load the weather file + the locked inputs ---
    if not PATH.exists():
        fail("missing sim/out/weather/weather.jsonl — run build_weather_stream.py first")
    objs = [json.loads(l) for l in PATH.read_text().splitlines() if l.strip()]
    header, rows = objs[0], objs[1:]
    ctx = th.load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    clock = ctx["clock"]

    # --- 1) header matches the locks ---
    if header.get("kind") != "header":
        fail("first line is not a header")
    if header["sim_spec_hash"] != sim_lock["hash"]:
        fail("header sim_spec_hash != sim lock")
    if header["spec_hash"] != site_lock["hash"]:
        fail("header spec_hash != site lock")
    if header["seed"] != int(sim_spec["seed"]):
        fail("header seed mismatch")
    if header["sensor"] != "WX-01":
        fail("header sensor is not WX-01")
    ok("header matches the sim lock and the site lock")

    # --- 2) tick grid: 1800 ticks ---
    interval = int(sim_spec["sampling_interval_s"]["weather"])
    ticks = [int(t) for t in clock.sample_ticks(interval)]
    if header["tick_count"] != len(ticks) or len(rows) != len(ticks):
        fail("tick count mismatch")
    if [int(r["tick"]) for r in rows] != ticks:
        fail("tick sequence is not 0..1799")
    ok(f"{len(rows)} weather readings = the sim grid")

    # --- 3) timestamps match the shared clock ---
    for rec in rows:
        if rec["t"] != clock.seconds(rec["tick"]):
            fail(f"tick {rec['tick']}: t mismatch")
        if abs(rec["hour"] - clock.hour_of_day(rec["tick"])) > 1e-5:
            fail(f"tick {rec['tick']}: hour mismatch")
    ok("timestamps match the sim clock")

    # --- 4) channels are exactly the spec channels ---
    channels = site_spec["sensors"]["intrinsics"]["weather"]["channels"]
    names = sorted(channels.keys())
    for rec in rows:
        if sorted(rec["channels"].keys()) != names:
            fail(f"tick {rec['tick']}: channel set mismatch")
    ok(f"channel set matches the spec — {', '.join(names)}")

    # --- 5) every value inside its spec range ---
    for rec in rows:
        for name in names:
            lo, hi = [float(v) for v in channels[name]["range"]]
            v = float(rec["channels"][name])
            if not (lo <= v <= hi):
                fail(f"tick {rec['tick']}: {name} = {v} outside [{lo}, {hi}]")
    ok("all values inside their spec ranges")

    # --- 6) noise: residuals vs the noiseless base ≈ channel sigma ---
    curve = next(iter(ctx["baselines"]["baselines"].values()))["curve"]
    env = sim_spec["environment"]

    def base_value(name: str, hour: float) -> float:
        """The noiseless value of one channel (same sources the builder uses)."""
        if name == "irradiance_wm2":
            return th.interp(curve, "irradiance_w_m2", hour)
        if name == "air_temperature_c":
            return th.interp(curve, "ambient_c", hour)
        if name == "wind_speed_ms":
            return float(env["wind_speed_ms"])
        if name == "wind_direction_deg":
            return float(env["wind_direction_deg"])
        if name == "humidity_pct":
            return float(env["humidity_pct"])
        fail(f"unknown channel {name}")

    for name in names:
        sigma = float(channels[name]["noise_sigma"])
        res = [float(r["channels"][name]) - base_value(name, r["hour"]) for r in rows]
        sd = float(np.std(res))
        if not (0.5 * sigma <= sd <= 1.5 * sigma):
            fail(f"{name}: residual std {sd:.3f} not near sigma {sigma}")
    ok("noise residuals match the spec sigmas")

    # --- 7) deterministic: re-render tick 600 and compare with the saved line ---
    renderer = bw.WeatherRenderer(sim_spec, site_spec, ctx["baselines"], clock)
    again = renderer.render(600)
    if json.dumps(again) != json.dumps(rows[600]["channels"]):
        fail("re-render of tick 600 differs from the saved reading")
    ok("re-render byte-identical (seed deterministic)")

    # --- final line ---
    print(f"\n✔ WEATHER STREAM VERIFIED — {sim_spec['sim_id']} {sim_spec['version']} · "
          f"{len(rows)} ticks · {len(names)} channels · {CHECKS} checks")


if __name__ == "__main__":
    main()