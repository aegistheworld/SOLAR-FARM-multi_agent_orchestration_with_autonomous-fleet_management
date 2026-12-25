#!/usr/bin/env python3
# ============================================================
# VERIFY FRAMES — check config/frames.yaml is complete, valid,
# and matches the locked site spec + panel registry.
# Fails loudly if anything is missing, duplicated, cyclic, or
# if any panel's row parent doesn't match the registry.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read site_spec.yaml, frames.yaml, panel_registry.yaml
# json     -> read lock + recompute spec hash
# hashlib  -> SHA-256 of spec (must match lock)
# math     -> check finite numbers (isnan / isinf)
# sys      -> exit codes: 0 ok, 2 mismatch, 1 missing file
# pathlib  -> project-root-relative paths
import yaml, json, hashlib, math, sys
from pathlib import Path

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/), so this
# works no matter which folder you run it from.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"
SPEC_PATH     = ROOT / "config/site_spec.yaml"
LOCK_PATH     = ROOT / "config/site_spec.lock"
REGISTRY_PATH = ROOT / "config/panel_registry.yaml"
FRAMES_PATH   = ROOT / "config/frames.yaml"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
# Same canonicalisation: drop versioning, sort keys, no spaces.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- FAIL HELPER --------------------------------------------
def fail(msg):
    print(f"❌ {msg}")
    sys.exit(2)

# --- MAIN ---------------------------------------------------
def main():
    # 1) All four files must exist first.
    for p in (SPEC_PATH, LOCK_PATH, REGISTRY_PATH, FRAMES_PATH):
        if not p.exists():
            print(f"❌ missing file: {p}")
            sys.exit(1)

    # 2) Load everything.
    spec     = yaml.safe_load(open(SPEC_PATH))
    lock     = json.load(open(LOCK_PATH))
    registry = yaml.safe_load(open(REGISTRY_PATH))
    frames_doc = yaml.safe_load(open(FRAMES_PATH))

    # 3) Spec must match its lock (drift check).
    h = compute_hash(spec)
    if h != lock["hash"]:
        fail(f"DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")

    # 4) frames.yaml must have been built from this exact lock,
    #    and registry must match too.
    if frames_doc.get("spec_hash") != lock["hash"]:
        fail("frames.yaml spec_hash does not match lock")
    if registry.get("spec_hash") != lock["hash"]:
        fail("panel_registry.yaml spec_hash does not match lock")

    # 5) Basic structure of frames.yaml.
    frames = frames_doc.get("frames", [])
    if len(frames) != frames_doc.get("frame_count"):
        fail(f"frame_count={frames_doc.get('frame_count')} "
             f"but frames list has {len(frames)} entries")

    # 6) Build lookup by name and check duplicates.
    by_name = {}
    for fr in frames:
        name = fr.get("name")
        if not name:
            fail("frame missing name")
        if name in by_name:
            fail(f"duplicate frame name: {name}")
        by_name[name] = fr

    # 7) Every parent must exist (except root wgs84, parent=None).
    for fr in frames:
        parent = fr.get("parent")
        if parent is not None and parent not in by_name:
            fail(f"frame {fr['name']} has missing parent {parent}")

    # 8) Detect cycles in parent chain.
    for fr in frames:
        seen = set()
        cur = fr["name"]
        while cur is not None:
            if cur in seen:
                fail(f"cycle detected at {cur}")
            seen.add(cur)
            cur = by_name[cur]["parent"]

    # 9) Validate numeric translations: finite, reasonable bounds.
    for fr in frames:
        t = fr.get("translation_m")
        if not (isinstance(t, list) and len(t) == 3):
            fail(f"frame {fr['name']} translation_m malformed: {t}")
        for v in t:
            if not isinstance(v, (int, float)) or math.isnan(v) or math.isinf(v):
                fail(f"frame {fr['name']} has non-finite translation: {v}")
        if t[2] < -2 or t[2] > 50:
            fail(f"frame {fr['name']} z={t[2]} outside sane range [-2, 50]")

    # 10) Required frame IDs must all exist.
    rows = int(spec["array"]["rows"])
    pcount = int(spec["array"]["panel_count"])
    required = {"wgs84", "site_enu", "block_origin", "array_origin"}
    required |= {f"R-{i:02d}" for i in range(1, rows + 1)}
    required |= {f"P-{i:04d}" for i in range(1, pcount + 1)}
    for key in ("thermal", "rgb", "lidar", "radar", "weather"):
        required |= set(spec["sensors"][key])
    required |= set(spec["assets"].keys())
    required |= {spec["robots"]["rover"]["id"], spec["robots"]["drone"]["id"]}
    required |= {"GATE-01"}

    missing = sorted(required - set(by_name.keys()))
    if missing:
        fail(f"missing required frames: {missing}")

    # 11) Cross-check every panel in panel_registry.yaml:
    #     frame must exist AND its parent must equal panel's row.
    for panel in registry["panels"]:
        pid = panel["panel_id"]
        if pid not in by_name:
            fail(f"panel {pid} has no frame in frames.yaml")
        actual_parent = by_name[pid]["parent"]
        if actual_parent != panel["row"]:
            fail(f"panel {pid} parent is {actual_parent}, "
                 f"registry says row {panel['row']}")

    # 12) Cross-check row frames exist and have array_origin as parent.
    for i in range(1, rows + 1):
        rid = f"R-{i:02d}"
        if by_name[rid]["parent"] != "array_origin":
            fail(f"row {rid} parent is {by_name[rid]['parent']}, "
                 f"expected array_origin")

    # 13) Helper: compute world position (site_enu frame) by walking
    #     parents and summing translations (valid because rotation of
    #     chain block→array→row is 0, and panel/camera translations
    #     are local offsets; for a lookup sanity check this is enough).
    def world_xyz(frame_name):
        x = y = z = 0.0
        cur = frame_name
        while cur is not None:
            t = by_name[cur]["translation_m"]
            x += t[0]; y += t[1]; z += t[2]
            cur = by_name[cur]["parent"]
        return (round(x, 2), round(y, 2), round(z, 2))

    # 14) Print summary + a few GPS-style lookups.
    print(f"✔ lock matches spec ({lock['hash'][:12]}…)")
    print(f"✔ frames match lock: {len(frames)} frames, "
          f"max chain valid, no cycles")
    print(f"✔ all {pcount} panel frames match registry rows")
    print("✔ required sensors / assets / robots / gate frames present")
    print("\n── sample world coordinates (site ENU, meters) ──")
    for name in ["P-0001", "P-0020", "P-0021", "P-0040",
                 "TH-01", "CB-01", "INV-01", "RV-01", "DR-01"]:
        print(f"  {name:8s} -> x={world_xyz(name)[0]:7.2f}  "
              f"y={world_xyz(name)[1]:7.2f}  z={world_xyz(name)[2]:6.2f}")
    print("\n✔ ALL FRAMES VERIFIED — Micro-step 2 (Coordinate Frames) complete")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()