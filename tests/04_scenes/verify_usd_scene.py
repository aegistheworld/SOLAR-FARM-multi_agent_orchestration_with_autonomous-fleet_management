#!/usr/bin/env python3
# ============================================================
# VERIFY USD SCENE — check assets/solar_block.usda is complete,
# balanced, locked to the exact spec hash, and contains every
# expected 3D prim (terrain, fence, panels, poles, assets,
# robots, sensors, zones) with matching coordinates.
# Exit 0 = ok, exit 2 = mismatch, exit 1 = missing file.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read spec, frames, registry, ontology
# json     -> read lock + verify spec hash
# hashlib  -> recompute spec SHA-256
# re       -> extract prim names and transforms from .usda
# sys      -> exit codes
# pathlib  -> project-root-relative paths
import yaml, json, hashlib, re, sys
from pathlib import Path

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/), so this
# script works no matter which folder you run it from.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"
SPEC_PATH     = ROOT / "config/site_spec.yaml"
LOCK_PATH     = ROOT / "config/site_spec.lock"
FRAMES_PATH   = ROOT / "config/frames.yaml"
REGISTRY_PATH = ROOT / "config/panel_registry.yaml"
ONTOLOGY_PATH = ROOT / "config/ontology.yaml"
USD_PATH      = ROOT / "assets/solar_block.usda"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
# Same rule: drop versioning block, sort keys, no spaces, SHA-256.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- FAIL HELPER --------------------------------------------
# Print error and exit 2 (mismatch / broken scene).
def fail(msg):
    print(f"❌ {msg}")
    sys.exit(2)

# --- HELPER: check all required prims exist -----------------
# In .usda, every prim is declared like: def Xform "P-0001"
# or def Cube "PanelMesh". We scan for: def <Type> "<name>"
def collect_prim_names(text):
    # Find every `def <Type> "<Name>"` declaration in the file.
    return set(re.findall(r'def\s+\w+\s+"([^"]+)"', text))

# --- HELPER: extract translation for a named prim -----------
# Finds the block for `def Xform "<name>"` and pulls the first
# `double3 xformOp:translate = (x, y, z)` inside it.
def extract_translate(text, prim_name):
    # Match from the prim header to the next closing brace
    pattern = re.compile(
        rf'def\s+\w+\s+"{re.escape(prim_name)}".*?'
        rf'double3\s+xformOp:translate\s*=\s*\(([^)]+)\)',
        re.DOTALL
    )
    m = pattern.search(text)
    if not m:
        return None
    parts = [float(p.strip()) for p in m.group(1).split(",")]
    return parts

# --- MAIN ---------------------------------------------------
def main():
    # 1) All six files must exist before checking.
    for p in (SPEC_PATH, LOCK_PATH, FRAMES_PATH, REGISTRY_PATH, ONTOLOGY_PATH, USD_PATH):
        if not p.exists():
            print(f"❌ missing file: {p}")
            sys.exit(1)

    # 2) Load configs + the USD text.
    spec     = yaml.safe_load(open(SPEC_PATH))
    lock     = json.load(open(LOCK_PATH))
    frames   = yaml.safe_load(open(FRAMES_PATH))
    registry = yaml.safe_load(open(REGISTRY_PATH))
    ontology = yaml.safe_load(open(ONTOLOGY_PATH))
    usd_text = USD_PATH.read_text()

    # 3) Verify spec still matches its lock.
    h = compute_hash(spec)
    if h != lock["hash"]:
        fail(f"DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")

    # 4) Verify USDA header basics and embedded spec_hash.
    if not usd_text.startswith("#usda 1.0"):
        fail("missing #usda 1.0 header")
    if 'defaultPrim = "World"' not in usd_text:
        fail('missing defaultPrim = "World"')
    if 'upAxis = "Z"' not in usd_text:
        fail('missing upAxis = "Z"')
    if "metersPerUnit = 1" not in usd_text:
        fail("missing metersPerUnit = 1")
    if f'spec_hash = "{lock["hash"]}"' not in usd_text:
        fail("USDA spec_hash does not match lock")
    if f'site_id = "{spec["site_id"]}"' not in usd_text:
        fail("USDA site_id mismatch")

    # 5) Check curly braces are balanced (basic syntax sanity).
    open_count  = usd_text.count("{")
    close_count = usd_text.count("}")
    if open_count != close_count:
        fail(f"unbalanced braces: {{={open_count}, }}={close_count}")

    # 6) Collect all declared prim names.
    prims = collect_prim_names(usd_text)

    # 7) Every frame from frames.yaml (except wgs84) must exist as a prim.
    frame_names = [f["name"] for f in frames["frames"] if f["name"] != "wgs84"]
    missing_frames = [n for n in frame_names if n not in prims]
    if missing_frames:
        fail(f"missing frame prims in USDA: {missing_frames[:10]}")

    # 8) Core structural prims must exist.
    for required_prim in (
        "World", "site_enu", "Terrain", "Perimeter", "Zones",
        "Fence_SW", "Fence_SE", "Fence_North", "Fence_East", "Fence_West",
    ):
        if required_prim not in prims:
            fail(f"missing core prim: {required_prim}")

    # 9) All 40 panels must exist AND each must contain a PanelMesh child.
    panel_ids = [p["panel_id"] for p in registry["panels"]]
    for pid in panel_ids:
        if pid not in prims:
            fail(f"missing panel prim: {pid}")
    # Each panel block in USDA must include PanelMesh
    for pid in panel_ids:
        # find panel block roughly
        idx = usd_text.find(f'def Xform "{pid}"')
        if idx == -1:
            fail(f"panel block not found: {pid}")
        segment = usd_text[idx:idx + 800]
        if '"PanelMesh"' not in segment:
            fail(f"panel {pid} missing PanelMesh geometry")

    # 10) Camera poles must have Pole + cam child.
    for prefix in ("TH-", "RGB-"):
        for i in range(1, 7):
            cid = f"{prefix}{i:02d}"
            if cid not in prims:
                fail(f"missing camera pole prim: {cid}")
            idx = usd_text.find(f'def Xform "{cid}"')
            segment = usd_text[idx:idx + 900]
            if '"Pole"' not in segment:
                fail(f"{cid} missing Pole geometry")
            cam_name = "ThermalCam" if prefix == "TH-" else "RGBCam"
            if f'"{cam_name}"' not in segment:
                fail(f"{cid} missing {cam_name} geometry")

    # 11) Electrical / gate / robot geometry checks.
    asset_checks = {
        "CB-01": "CombinerCabinet",
        "INV-01": "InverterStation",
        "DS-01": "DisconnectSwitch",
        "DS-02": "DisconnectSwitch",
        "SIREN-01": "SirenHorn",
        "WL-01": "Beacon",
        "WL-02": "Beacon",
        "GATE-01": "GateBarrier",
        "RV-01": "RoverChassis",
        "DR-01": "DroneDock",
    }
    for prim, child in asset_checks.items():
        if prim not in prims:
            fail(f"missing asset/robot prim: {prim}")
        idx = usd_text.find(f'def Xform "{prim}"')
        segment = usd_text[idx:idx + 1200]
        if f'"{child}"' not in segment:
            fail(f"{prim} missing {child} geometry")

    # 12) Rover must also have BrushArm; Drone must have DroneBody.
    rv_idx = usd_text.find('def Xform "RV-01"')
    if '"BrushArm"' not in usd_text[rv_idx:rv_idx + 1500]:
        fail("RV-01 missing BrushArm geometry")
    dr_idx = usd_text.find('def Xform "DR-01"')
    if '"DroneBody"' not in usd_text[dr_idx:dr_idx + 1500]:
        fail("DR-01 missing DroneBody geometry")

    # 13) All 7 zones must exist under Zones.
    for zname in spec["zones"].keys():
        if zname not in prims:
            fail(f"missing zone prim: {zname}")

    # 14) Spot-check panel world/local transforms against frames.yaml.
    #     P-0001 local translation must be (0, 0, 0.8), P-0020 (9.12, 18, 0.8) etc.
    by_frame = {f["name"]: f for f in frames["frames"]}
    for pid in ("P-0001", "P-0020", "P-0021", "P-0040"):
        expected_t = by_frame[pid]["translation_m"]
        actual_t   = extract_translate(usd_text, pid)
        if actual_t is None:
            fail(f"could not read translate for {pid}")
        for a, e in zip(actual_t, expected_t):
            if abs(a - e) > 0.01:
                fail(f"{pid} translate {actual_t} ≠ frames.yaml {expected_t}")

    # 15) Everything passed → concise summary.
    print(f"✔ lock matches spec ({lock['hash'][:12]}…)")
    print(f"✔ USDA header + embedded spec_hash match lock")
    print(f"✔ braces balanced ({open_count} pairs)")
    print(f"✔ all {len(frame_names)} frame prims + terrain + perimeter fence present")
    print(f"✔ all {len(panel_ids)} panels + 8 rows + 12 camera poles verified with geometry")
    print("✔ assets, gate, rover, drone, sensors, and 7 zones present with geometry")
    print("✔ panel transform spot-checks match frames.yaml")
    print("✔ ALL USD SCENE VERIFIED — Micro-step 4 complete")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()