#!/usr/bin/env python3
"""build_weather_stream.py — micro-step 2.6a: the simulated weather stream.

WX-01 emits one reading every `sampling_interval_s.weather` seconds with the five
channels the spec intrinsics define:

  irradiance_wm2      ← baseline curve irradiance_w_m2 interpolated at the sim hour
  air_temperature_c   ← baseline curve ambient_c interpolated at the sim hour
  wind_speed_ms       ← sim_spec.environment.wind_speed_ms
  wind_direction_deg  ← sim_spec.environment.wind_direction_deg
  humidity_pct        ← sim_spec.environment.humidity_pct

each + Gaussian noise (sigma from the channel), clipped to its spec range, wind
direction wrapped 0-360. Seed = sim seed + tick → same bytes every run.

Output:
  solar_block/sim/out/weather/weather.jsonl   header + one line per tick
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the shared modules importable ---
for sub in ("09_coverage", "10_sim_spec", "12_sim_thermal"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_thermal_stream as th

OUT_DIR = ROOT / "sim" / "out" / "weather"
OUT_FILE = OUT_DIR / "weather.jsonl"
SENSOR = "WX-01"


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


class WeatherRenderer:
    """Renders one weather reading per tick — deterministic per seed."""

    def __init__(self, sim_spec, site_spec, baselines, clock):
        self.clock = clock
        self.intr = site_spec["sensors"]["intrinsics"]["weather"]
        self.channels = self.intr["channels"]
        self.env = sim_spec["environment"]
        self.curve = next(iter(baselines["baselines"].values()))["curve"]
        self.seed = int(sim_spec["seed"])

    def _base(self, name: str, hour: float) -> float:
        """The noiseless value of one channel at this sim hour."""
        if name == "irradiance_wm2":
            return th.interp(self.curve, "irradiance_w_m2", hour)
        if name == "air_temperature_c":
            return th.interp(self.curve, "ambient_c", hour)
        if name == "wind_speed_ms":
            return float(self.env["wind_speed_ms"])
        if name == "wind_direction_deg":
            return float(self.env["wind_direction_deg"])
        if name == "humidity_pct":
            return float(self.env["humidity_pct"])
        abort(f"weather channel {name!r} has no source")

    def render(self, tick: int) -> dict:
        """One reading: all five channels with their own noise, clipped to range."""
        hour = self.clock.hour_of_day(tick)
        rng = np.random.default_rng([self.seed, 2, int(tick)])
        out = {}
        for name, ch in self.channels.items():
            val = self._base(name, hour) + float(rng.normal(0.0, float(ch["noise_sigma"])))
            lo, hi = [float(v) for v in ch["range"]]
            val = min(max(val, lo), hi)
            if name == "wind_direction_deg":
                val = val % 360.0
            out[name] = round(val, 3)
        return out


def main() -> None:
    ctx = th.load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    clock = ctx["clock"]
    print(f"✔ locks verified — sim {sim_spec['version']} · site {site_lock['version']} {site_lock['hash'][:12]}…")

    renderer = WeatherRenderer(sim_spec, site_spec, ctx["baselines"], clock)
    interval = int(sim_spec["sampling_interval_s"]["weather"])
    ticks = clock.sample_ticks(interval)

    rows = []
    for tick in ticks:
        rows.append({
            "tick": int(tick),
            "t": clock.seconds(tick),
            "hour": round(clock.hour_of_day(tick), 6),
            "channels": renderer.render(tick),
        })

    header = {
        "kind": "header",
        "sim_id": sim_spec["sim_id"], "sim_version": sim_spec["version"],
        "sim_spec_hash": sim_lock["hash"],
        "site_id": site_spec["site_id"],
        "spec_version": site_lock["version"], "spec_hash": site_lock["hash"],
        "seed": int(sim_spec["seed"]),
        "tick_s": clock.tick_s, "interval_s": interval,
        "sensor": SENSOR,
        "channel_names": list(renderer.channels.keys()),
        "tick_count": len(rows),
        "truth_hash": th.truth_file_hash(),
        "dataset_fingerprint": th.dataset_fingerprint(sim_spec, sim_lock["hash"]),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text("\n".join([json.dumps(header)] + [json.dumps(x) for x in rows]) + "\n")
    print(f"✔ {len(rows)} weather readings written ({len(renderer.channels)} channels)")
    print(f"✔ file: {OUT_FILE.relative_to(ROOT)}")
    print(f"\n✔ WEATHER STREAM BUILT — {sim_spec['sim_id']} {sim_spec['version']} · {len(rows)} ticks")


if __name__ == "__main__":
    main()