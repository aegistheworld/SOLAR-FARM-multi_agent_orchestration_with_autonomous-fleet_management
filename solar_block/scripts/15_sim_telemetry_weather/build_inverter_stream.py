#!/usr/bin/env python3
"""build_inverter_stream.py — micro-step 2.6b: the simulated inverter telemetry.

INV-01 emits one reading every `sampling_interval_s.inverter_telemetry` seconds
with the 7 channels the spec intrinsics define:

  dc_power_w · ac_power_w · dc_voltage_v · dc_current_a · string_current_a ·
  efficiency_pct · inverter_temp_c

Model (every operand from locked data):
  - string base power = irradiance/1000 × panels_per_string × panel.w
  - per-string loss   = Σ active truth `power_loss_pct` on that string / 100
  - dc_power_w        = Σ string power
  - dc_voltage_v      = inverter_sim.string_voltage_v
  - dc_current_a      = dc_power_w / dc_voltage_v · string_current_a per string
  - efficiency_pct    = nominal · ac_power_w = dc × eff/100
  - inverter_temp_c   = ambient + rise × (dc_power_w / rated_total)
  - noise: relative_pct σ from sim_spec.noise.inverter_telemetry
  - seed = sim seed + tick → same bytes every run

Output:
  solar_block/sim/out/inverter/telemetry.jsonl   header + one line per tick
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

OUT_DIR = ROOT / "sim" / "out" / "inverter"
OUT_FILE = OUT_DIR / "telemetry.jsonl"
SENSOR = "INV-01"


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


def panel_to_string_map(site_spec: dict) -> dict:
    """Panel ID → string ID, parsed from the strings block's [first, last] ranges."""
    out = {}
    naming = site_spec["naming"]["panel"]          # "P-%04d"
    for sid, s in site_spec["strings"].items():
        if not isinstance(s, dict):
            continue
        first, last = s["panels"]
        for n in range(int(first.split("-")[1]), int(last.split("-")[1]) + 1):
            out[naming % n] = sid
    return out


class InverterRenderer:
    """Renders one telemetry reading per tick — deterministic per seed."""

    def __init__(self, sim_spec, site_spec, baselines, truth, clock):
        self.clock = clock
        self.channels = list(site_spec["sensors"]["intrinsics"]["inverter_telemetry"]["channels"])
        self.isim = sim_spec["inverter_sim"]
        self.curve = next(iter(baselines["baselines"].values()))["curve"]
        self.seed = int(sim_spec["seed"])
        noise = sim_spec["noise"]["inverter_telemetry"]
        if noise.get("mode") != "relative_pct":
            abort("noise.inverter_telemetry.mode must be relative_pct")
        self.noise_sigma = float(noise["sigma_pct"]) / 100.0

        # --- rated power + per-string sharing, all from the site spec ---
        self.panel_w = float(site_spec["array"]["panel"]["w"])
        self.n_per_string = float(site_spec["strings"]["panels_per_string"])
        self.rated_total = float(site_spec["array"]["panel_count"]) * self.panel_w
        self.p2s = panel_to_string_map(site_spec)
        self.strings = sorted(set(self.p2s.values()))

        # --- truth events that cost power, mapped to their string ---
        self.events = []
        for ev in truth[1:]:
            if ev["class"] == "intruder":
                continue
            pl = ev["signature"].get("power_loss_pct")
            if pl is None:
                continue
            sid = self.p2s[ev["panel"]]
            self.events.append((ev["start_tick"], ev["end_tick"], sid, float(pl) / 100.0))

    def _loss(self, sid: str, tick: int) -> float:
        """Active power-loss fraction on one string at this tick."""
        return sum(loss for a, b, s, loss in self.events if s == sid and a <= tick < b)

    def _model(self, tick: int) -> dict:
        """The noiseless channel values at this tick."""
        hour = self.clock.hour_of_day(tick)
        g = th.interp(self.curve, "irradiance_w_m2", hour)
        ambient = th.interp(self.curve, "ambient_c", hour)
        base = g / 1000.0 * (self.n_per_string * self.panel_w)
        string_power = {s: base * (1.0 - self._loss(s, tick)) for s in self.strings}
        dc = sum(string_power.values())
        v = float(self.isim["string_voltage_v"])
        eff = float(self.isim["nominal_efficiency_pct"])
        return {
            "dc_power_w": dc,
            "ac_power_w": dc * eff / 100.0,
            "dc_voltage_v": v,
            "dc_current_a": dc / v,
            "string_current_a": {s: string_power[s] / v for s in self.strings},
            "efficiency_pct": eff,
            "inverter_temp_c": ambient + float(self.isim["temp_rise_c_at_full_load"]) * (dc / self.rated_total),
        }

    def render(self, tick: int) -> dict:
        """One reading: model values × relative noise, rounded."""
        vals = self._model(tick)
        rng = np.random.default_rng([self.seed, 3, int(tick)])
        out = {}
        for name in self.channels:
            v = vals[name]
            if isinstance(v, dict):
                out[name] = {k: round(x * (1.0 + float(rng.normal(0.0, self.noise_sigma))), 3)
                             for k, x in v.items()}
            else:
                out[name] = round(float(v) * (1.0 + float(rng.normal(0.0, self.noise_sigma))), 3)
        return out


def main() -> None:
    ctx = th.load_inputs()
    sim_spec, sim_lock = ctx["sim_spec"], ctx["sim_lock"]
    site_spec, site_lock = ctx["site_spec"], ctx["site_lock"]
    clock = ctx["clock"]
    if "inverter_sim" not in sim_spec:
        abort("sim_spec has no inverter_sim block (needs sim spec v0.6)")
    print(f"✔ locks verified — sim {sim_spec['version']} · site {site_lock['version']} {site_lock['hash'][:12]}…")

    renderer = InverterRenderer(sim_spec, site_spec, ctx["baselines"], ctx["truth"], clock)
    interval = int(sim_spec["sampling_interval_s"]["inverter_telemetry"])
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
        "channel_names": renderer.channels,
        "tick_count": len(rows),
        "truth_hash": th.truth_file_hash(),
        "dataset_fingerprint": th.dataset_fingerprint(sim_spec, sim_lock["hash"]),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text("\n".join([json.dumps(header)] + [json.dumps(x) for x in rows]) + "\n")
    print(f"✔ {len(rows)} inverter readings written ({len(renderer.channels)} channels)")
    print(f"✔ file: {OUT_FILE.relative_to(ROOT)}")
    print(f"\n✔ INVERTER STREAM BUILT — {sim_spec['sim_id']} {sim_spec['version']} · {len(rows)} ticks")


if __name__ == "__main__":
    main()