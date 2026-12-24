#!/usr/bin/env python3
# ============================================================
# BUILD PANEL REGISTRY + BASELINE TABLE
# Reads the locked site spec and produces two artifacts:
#   1) config/panel_registry.yaml   — every panel ID + its chain
#   2) config/panel_baselines.json  — initial expected temperature
# These are the FIRST data files the world model and perception
# read. Nothing gets built after this without them.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read spec, write registry (human-readable)
# json     -> write baselines (data format) + hash + history§
# hashlib  -> verify lock before building
# sys      -> exit codes
# pathlib  -> file paths
# datetime -> timestamps
import yaml, json, hashlib, sys
from pathlib import Path
from datetime import datetime, timezone

# --- PATHS --------------------------------------------------
# Inputs come from config/, outputs also land in config/.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SPEC_PATH      = ROOT / "config/site_spec.yaml"       # locked input
LOCK_PATH     = ROOT / "config/site_spec.lock"       # lock (hash + version)
REGISTRY_PATH = ROOT / "config/panel_registry.yaml"  # OUTPUT 1
BASELINES_PATH = ROOT / "config/panel_baselines.json" # OUTPUT 2
HISTORY_PATH  = ROOT / "config/spec_history.jsonl"   # audit log

# --- VERIFY THE LOCK BEFORE BUILDING ------------------------
# Never build from a spec that doesn't match its lock —
# that's the rule from step 3, enforced again here.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

def verify_lock(spec):
    if not LOCK_PATH.exists():
        raise SystemExit("❌ no lock file — run scripts/lock_spec.py first")
    lock = json.load(open(LOCK_PATH))
    h = compute_hash(spec)
    if h != lock["hash"]:
        raise SystemExit(f"❌ DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")
    print(f"✔ lock verified: {h[:12]}…")
    return lock

# --- STEP 1: GENERATE THE PANEL ID LIST ---------------------
# Walks the strings (S-01, S-02) in order, and within each
# string, walks its rows in order. Every row gets `panels_per_row`
# panels, numbered sequentially. Result: ordered list of panels
# with row + string + position-in-row.
def build_panels(spec):
    arr = spec["array"]
    s = spec["strings"]
    panels = []
    panels_per_row = arr["panels_per_row"]

    # For each declared string (S-01, S-02, …)
    for i in range(1, s["count"] + 1):
        str_id = f"S-{i:02d}"
        str_conf = s[str_id]
        rows = str_conf["rows"]                 # e.g. [1, 2, 3, 4]
        start_panel = int(str_conf["panels"][0].split("-")[1])  # 1
        end_panel   = int(str_conf["panels"][1].split("-")[1])  # 20

        # Walk each row, drop `panels_per_row` panels into it
        panel_num = start_panel
        for row_num in rows:
            for pos in range(panels_per_row):
                if panel_num > end_panel:
                    break
                panel_id = f"P-{panel_num:04d}"
                panels.append({
                    "panel_id":         panel_id,
                    "row":              f"R-{row_num:02d}",
                    "string":           str_id,
                    "position_in_row":  pos + 1,   # 1-indexed (1..5)
                })
                panel_num += 1

    # Sanity: count must equal spec's panel_count
    if len(panels) != arr["panel_count"]:
        raise SystemExit(f"❌ generated {len(panels)} panels, expected {arr['panel_count']}")
    return panels

# --- STEP 2: ENRICH WITH ELECTRICAL CHAIN -------------------
# Every panel gets the full chain so the world model and agent
# can trace "hotspot on P-0019 → which disconnect to trip?"
# Chain: panel → string → combiner → disconnect → inverter.
def build_registry(spec, panels):
    # Look up the single combiner + single inverter from assets.
    # (This practice site has exactly one of each — but the
    # lookup stays generic so a bigger site can reuse this.)
    combiners = [k for k, v in spec["assets"].items() if v.get("type") == "combiner_box"]
    inverters = [k for k, v in spec["assets"].items() if v.get("type") == "inverter_station"]
    combiner = combiners[0] if combiners else None
    inverter = inverters[0] if inverters else None

    # Build a string → disconnect lookup from assets.
    disconnect_for = {}
    for asset_id, asset in spec["assets"].items():
        if asset.get("type") == "disconnect" and "string" in asset:
            disconnect_for[asset["string"]] = asset_id

    registry = []
    for p in panels:
        registry.append({
            "panel_id":        p["panel_id"],
            "row":             p["row"],
            "position_in_row": p["position_in_row"],
            "string":          p["string"],
            "combiner":        combiner,
            "disconnect":      disconnect_for.get(p["string"]),
            "inverter":        inverter,
            # Frame anchor only named here — actual tf2 frames
            # come in micro-step 2.
            "frame_anchor":    "panel_south_west",
            # Placeholder fields the world model fills in later:
            "install_date":    None,
            "maintenance_log": [],
            "current_state":   "unknown",   # unknown | normal | hotspot | dust | defect | shutdown
            "last_confirmed":  None,
        })
    return registry

# --- STEP 3: INITIAL BASELINE TEMPERATURE CURVE -------------
# A simple physics-informed PRIOR. This is the world model's
# starting belief before any real observation.
# Over time, `learned_dynamics` will refine these per-panel
# based on actual data. So this formula is NOT hardcoded truth —
# it is the seed the learning replaces.
#
# Rule of thumb for PV panels:
#   T_panel ≈ T_ambient + (irradiance / 1000) × 25 °C
# Example: 38°C ambient, 1050 W/m² → ~64°C panel (realistic).
def build_baselines(registry):
    # Reference diurnal points for a Dubai desert day.
    # (hour, ambient_c, irradiance_w_m2)
    diurnal = [
        ("06:00", 22,    0),
        ("09:00", 30,  500),
        ("12:00", 38, 1050),
        ("15:00", 42,  800),
        ("18:00", 35,  150),
        ("21:00", 30,    0),
    ]

    baselines = {}
    for p in registry:
        curve = []
        for hour, amb, irr in diurnal:
            t_panel = amb + (irr / 1000.0) * 25.0
            curve.append({
                "hour":               hour,
                "ambient_c":          amb,
                "irradiance_w_m2":    irr,
                "expected_panel_c":   round(t_panel, 1),
            })
        baselines[p["panel_id"]] = {
            "curve":      curve,
            "source":     "initial_prior",   # changes to "learned" after feedback
            "confidence": "low",             # low until real data collected
        }
    return baselines

# --- MAIN ---------------------------------------------------
def main():
    # 1) Load + verify lock
    spec = yaml.safe_load(open(SPEC_PATH))
    lock = verify_lock(spec)
    print(f"✔ spec version {spec['version']} verified")

    # 2) Generate panels + registry
    panels = build_panels(spec)
    registry = build_registry(spec, panels)
    print(f"✔ generated {len(registry)} panel entries")

    # 3) Generate baselines
    baselines = build_baselines(registry)
    print(f"✔ generated baseline curves for {len(baselines)} panels")

    # 4) Write OUTPUT 1 — registry as YAML (human readable)
    registry_doc = {
        "site_id":        spec["site_id"],
        "spec_version":   spec["version"],
        "spec_hash":      lock["hash"],       # trace back to exact spec version
        "generated_at":   datetime.now(timezone.utc).isoformat(),
        "panels":         registry,
    }
    with open(REGISTRY_PATH, "w") as f:
        yaml.safe_dump(registry_doc, f, sort_keys=False, default_flow_style=False)
    print(f"✔ wrote {REGISTRY_PATH}")

    # 5) Write OUTPUT 2 — baselines as JSON (data format)
    baselines_doc = {
        "site_id":      spec["site_id"],
        "spec_hash":    lock["hash"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model":        "T_panel = T_ambient + (irradiance/1000) * 25",
        "note":         "initial prior — refined by learned_dynamics after real observations",
        "baselines":    baselines,
    }
    with open(BASELINES_PATH, "w") as f:
        json.dump(baselines_doc, f, indent=2)
    print(f"✔ wrote {BASELINES_PATH}")

    # 6) Log the build to history
    with open(HISTORY_PATH, "a") as f:
        f.write(json.dumps({
            "event":        "panel_registry_built",
            "spec_hash":    lock["hash"],
            "panel_count":  len(registry),
            "at":           datetime.now(timezone.utc).isoformat(),
        }) + "\n")
    print("✔ logged to history")

    # 7) Preview a few panels so you can eyeball the result
    print("\n── Preview (first / mid / last of each string) ──")
    for panel in [registry[0], registry[19], registry[20], registry[39]]:
        print(f"  {panel['panel_id']}  row={panel['row']}  "
              f"string={panel['string']}  disconnect={panel['disconnect']}  "
              f"inverter={panel['inverter']}")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()