#!/usr/bin/env python3
# ============================================================
# VERIFY ARTIFACTS — check the generated panel registry and
# baselines match the locked site spec. This is the gate that
# confirms Micro-step 1 outputs are trustworthy before any
# downstream node (perception, world model, agent) reads them.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read site_spec.yaml + panel_registry.yaml
# json     -> read lock + baselines + history
# hashlib  -> recompute spec hash to compare with lock
# sys      -> exit codes (0 ok, 2 mismatch, 1 missing)
# pathlib  -> project-root-relative paths
import yaml, json, hashlib, sys
from pathlib import Path

# --- PATHS --------------------------------------------------
# ROOT is the project root (one level up from scripts/), so
# this script works no matter which folder you run it from.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"
SPEC_PATH      = ROOT / "config/site_spec.yaml"
LOCK_PATH      = ROOT / "config/site_spec.lock"
REGISTRY_PATH  = ROOT / "config/panel_registry.yaml"
BASELINES_PATH = ROOT / "config/panel_baselines.json"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
# Same canonicalisation rule as lock_spec.py: drop versioning,
# sort keys, no spaces, SHA-256. Keeps verify consistent.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- FAIL HELPER --------------------------------------------
# Prints the error and exits with code 2 (drift / mismatch).
def fail(msg):
    print(f"❌ {msg}")
    sys.exit(2)

# --- MAIN ---------------------------------------------------
def main():
    # 1) All four files must exist before we can verify.
    for p in (SPEC_PATH, LOCK_PATH, REGISTRY_PATH, BASELINES_PATH):
        if not p.exists():
            print(f"❌ missing file: {p}")
            sys.exit(1)

    # 2) Load everything.
    spec      = yaml.safe_load(open(SPEC_PATH))
    lock      = json.load(open(LOCK_PATH))
    registry  = yaml.safe_load(open(REGISTRY_PATH))
    baselines = json.load(open(BASELINES_PATH))

    # 3) Verify the spec still matches its lock.
    h = compute_hash(spec)
    if h != lock["hash"]:
        fail(f"DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")

    # 4) Verify both artifacts recorded the same lock hash.
    if registry.get("spec_hash") != lock["hash"]:
        fail("panel_registry.yaml spec_hash does not match lock")
    if baselines.get("spec_hash") != lock["hash"]:
        fail("panel_baselines.json spec_hash does not match lock")

    # 5) Verify panel count is exactly what the spec says.
    panels = registry["panels"]
    expected_count = spec["array"]["panel_count"]
    if len(panels) != expected_count:
        fail(f"registry has {len(panels)} panels, spec says {expected_count}")

    # 6) Verify every panel ID from P-0001 … P-00NN exists and
    #    there are no duplicates.
    ids = [p["panel_id"] for p in panels]
    expected_ids = [f"P-{i:04d}" for i in range(1, expected_count + 1)]
    if sorted(ids) != expected_ids:
        fail("panel IDs do not match expected sequence P-0001..P-00NN")
    if len(set(ids)) != len(ids):
        fail("duplicate panel IDs found")

    # 7) Verify key wiring chains (first/last of each string).
    #    These are the exact lookups the agent will do later.
    by_id = {p["panel_id"]: p for p in panels}
    checks = [
        ("P-0001", "S-01", "DS-01", "INV-01", "R-01"),
        ("P-0020", "S-01", "DS-01", "INV-01", "R-04"),
        ("P-0021", "S-02", "DS-02", "INV-01", "R-05"),
        ("P-0040", "S-02", "DS-02", "INV-01", "R-08"),
    ]
    for pid, s_id, ds_id, inv_id, row in checks:
        p = by_id.get(pid)
        if not p:
            fail(f"panel {pid} missing from registry")
        if (p["string"], p["disconnect"], p["inverter"], p["row"]) != (s_id, ds_id, inv_id, row):
            fail(f"panel {pid} chain mismatch: got "
                 f"{p['string']}/{p['disconnect']}/{p['inverter']}/{p['row']}")

    # 8) Verify baselines cover exactly the same panel IDs.
    bl_keys = sorted(baselines["baselines"].keys())
    if bl_keys != expected_ids:
        fail("baseline keys do not match panel IDs")

    # 9) Verify each baseline has the 6-point diurnal curve and
    #    reasonable positive expected temperature.
    for pid, entry in baselines["baselines"].items():
        curve = entry.get("curve", [])
        if len(curve) != 6:
            fail(f"baseline {pid} has {len(curve)} points, expected 6")
        for pt in curve:
            if pt["expected_panel_c"] <= 0:
                fail(f"baseline {pid} has non-positive temp at {pt['hour']}")

    # 10) Everything matched → print a concise summary.
    print(f"✔ lock matches spec ({lock['hash'][:12]}…)")
    print(f"✔ registry matches lock: {len(panels)} panels")
    print(f"✔ baselines match lock: {len(bl_keys)} panel curves")
    print("✔ chain spot-checks passed: P-0001→S-01/DS-01, P-0020→S-01, "
          "P-0021→S-02/DS-02, P-0040→S-02")
    print("✔ ALL ARTIFACTS VERIFIED — Micro-step 1 outputs are trustworthy")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()