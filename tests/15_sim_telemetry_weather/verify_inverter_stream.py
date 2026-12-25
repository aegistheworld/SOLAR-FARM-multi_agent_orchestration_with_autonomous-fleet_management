#!/usr/bin/env python3
"""Verify the inverter telemetry in sim/out/inverter against the locked inputs."""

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

import build_inverter_stream as bi
import build_thermal_stream as th

OUT_ROOT = ROOT / "sim" / "out"
PATH = OUT_ROOT / "inverter" / "telemetry.jsonl"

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
    # --- load the telemetry file + the locked inputs ---
    if not PATH.exists():
        fail("missing sim/out/inverter/telemetry.jsonl — run build_inverter_stream.py first")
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
    if header["sensor"] != "INV-01":
        fail("header sensor is not INV-01")
    ok("header matches the sim lock and the site lock")

    # --- 2) tick grid: 1800 ticks ---
    interval = int(sim_spec["sampling_interval_s"]["inverter_telemetry"])
    ticks = [int(t) for t in clock.sample_ticks(interval)]
    if header["tick_count"] != len(ticks) or len(rows) != len(ticks):
        fail("tick count mismatch")
    if [int(r["tick"]) for r in rows] != ticks:
        fail("tick sequence is not 0..1799")
    ok(f"{len(rows)} inverter readings = the sim grid")

    # --- 3) timestamps match the shared clock ---
    for rec in rows:
        if rec["t"] != clock.seconds(rec["tick"]):
            fail(f"tick {rec['tick']}: t mismatch")
        if abs(rec["hour"] - clock.hour_of_day(rec["tick"])) > 1e-5:
            fail(f"tick {rec['tick']}: hour mismatch")
    ok("timestamps match the sim clock")

    # --- 4) channels are exactly the spec channels ---
    channels = list(site_spec["sensors"]["intrinsics"]["inverter_telemetry"]["channels"])
    for rec in rows:
        if sorted(rec["channels"].keys()) != sorted(channels):
            fail(f"tick {rec['tick']}: channel set mismatch")
    ok(f"channel set matches the spec — {', '.join(channels)}")

    # --- 5) rebuild the electrical model from the locked inputs ---
    curve = next(iter(ctx["baselines"]["baselines"].values()))["curve"]
    p2s = {}
    naming = site_spec["naming"]["panel"]
    for sid, s in site_spec["strings"].items():
        if isinstance(s, dict):
            a, b = s["panels"]
            for n in range(int(a.split("-")[1]), int(b.split("-")[1]) + 1):
                p2s[naming % n] = sid
    strings = sorted(set(p2s.values()))

    losing = []
    for ev in ctx["truth"][1:]:
        if ev["class"] == "intruder":
            continue
        pl = ev["signature"].get("power_loss_pct")
        if pl is not None:
            losing.append((ev["start_tick"], ev["end_tick"], p2s[ev["panel"]], float(pl) / 100.0))

    isim = sim_spec["inverter_sim"]
    v_nom = float(isim["string_voltage_v"])
    eff_nom = float(isim["nominal_efficiency_pct"])
    rise = float(isim["temp_rise_c_at_full_load"])
    panel_w = float(site_spec["array"]["panel"]["w"])
    n_per = float(site_spec["strings"]["panels_per_string"])
    rated = float(site_spec["array"]["panel_count"]) * panel_w

    def model(tick: int) -> dict:
        hour = clock.hour_of_day(tick)
        g = th.interp(curve, "irradiance_w_m2", hour)
        amb = th.interp(curve, "ambient_c", hour)
        base = g / 1000.0 * (n_per * panel_w)
        sp = {}
        for s in strings:
            loss = sum(l for a, b, sid, l in losing if sid == s and a <= tick < b)
            sp[s] = base * (1.0 - loss)
        dc = sum(sp.values())
        return {
            "dc_power_w": dc,
            "ac_power_w": dc * eff_nom / 100.0,
            "dc_voltage_v": v_nom,
            "dc_current_a": dc / v_nom,
            "string_current_a": {s: sp[s] / v_nom for s in strings},
            "efficiency_pct": eff_nom,
            "inverter_temp_c": amb + rise * (dc / rated),
        }

    def close(actual: float, expect: float, tol: float = 0.06) -> bool:
        return abs(actual - expect) <= tol * abs(expect)

    # --- 6) every channel matches the model within the noise band (6 %) ---
    for rec in rows:
        exp = model(rec["tick"])
        ch = rec["channels"]
        for name in ("dc_power_w", "ac_power_w", "dc_voltage_v", "dc_current_a",
                     "efficiency_pct", "inverter_temp_c"):
            if not close(float(ch[name]), float(exp[name])):
                fail(f"tick {rec['tick']}: {name} = {ch[name]} vs model {exp[name]:.3f}")
        for s in strings:
            if not close(float(ch["string_current_a"][s]), float(exp["string_current_a"][s])):
                fail(f"tick {rec['tick']}: string_current_a[{s}] off model")
    ok("all channels match the electrical model within the noise band")

    # --- 7) internal physics: string currents sum to dc_current_a ---
    for rec in rows:
        ch = rec["channels"]
        ssum = sum(float(v) for v in ch["string_current_a"].values())
        if not close(float(ssum), float(ch["dc_current_a"]), 0.05):
            fail(f"tick {rec['tick']}: Σ string_current_a != dc_current_a")
    ok("string currents sum to dc_current_a")

    # --- 8) noise: relative residual std on dc_power ≈ sim sigma ---
    res = [float(r["channels"]["dc_power_w"]) / model(r["tick"])["dc_power_w"] - 1.0 for r in rows]
    sd = float(np.std(res))
    sigma = float(sim_spec["noise"]["inverter_telemetry"]["sigma_pct"]) / 100.0
    if not (0.5 * sigma <= sd <= 1.5 * sigma):
        fail(f"relative noise std {sd*100:.2f}% not near {sigma*100:.2f}%")
    ok(f"relative noise on dc_power: σ {sd*100:.2f}% ≈ {sigma*100:.2f}%")

    # --- 9) deterministic: re-render tick 700 and compare with the saved line ---
    renderer = bi.InverterRenderer(sim_spec, site_spec, ctx["baselines"], ctx["truth"], clock)
    again = renderer.render(700)
    if json.dumps(again) != json.dumps(rows[700]["channels"]):
        fail("re-render of tick 700 differs from the saved reading")
    ok("re-render byte-identical (seed deterministic)")

    # --- final line ---
    print(f"\n✔ INVERTER STREAM VERIFIED — {sim_spec['sim_id']} {sim_spec['version']} · "
          f"{len(rows)} ticks · {len(channels)} channels · {CHECKS} checks")


if __name__ == "__main__":
    main()