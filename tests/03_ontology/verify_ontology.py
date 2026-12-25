#!/usr/bin/env python3
# ============================================================
# VERIFY ONTOLOGY — check config/ontology.yaml is complete,
# matches the locked spec, panel registry, and frames, and has
# valid knowledge-graph relationships.
# Exit 0 = good, exit 2 = mismatch, exit 1 = missing file.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read spec, registry, frames, ontology
# json     -> read lock + recompute spec hash
# hashlib  -> SHA-256 of spec
# sys      -> exit codes
# pathlib  -> project-root-relative paths
import yaml, json, hashlib, sys
from pathlib import Path

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/), so this
# works no matter which folder you run it from.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"
SPEC_PATH     = ROOT / "config/site_spec.yaml"
LOCK_PATH     = ROOT / "config/site_spec.lock"
REGISTRY_PATH = ROOT / "config/panel_registry.yaml"
FRAMES_PATH   = ROOT / "config/frames.yaml"
ONTOLOGY_PATH = ROOT / "config/ontology.yaml"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
# Same canonicalisation: drop versioning, sort keys, no spaces.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- FAIL HELPER --------------------------------------------
# Prints error and exits with code 2 (mismatch / drift).
def fail(msg):
    print(f"❌ {msg}")
    sys.exit(2)

# --- MAIN ---------------------------------------------------
def main():
    # 1) All five files must exist before verification.
    for p in (SPEC_PATH, LOCK_PATH, REGISTRY_PATH, FRAMES_PATH, ONTOLOGY_PATH):
        if not p.exists():
            print(f"❌ missing file: {p}")
            sys.exit(1)

    # 2) Load everything.
    spec      = yaml.safe_load(open(SPEC_PATH))
    lock      = json.load(open(LOCK_PATH))
    registry  = yaml.safe_load(open(REGISTRY_PATH))
    frames    = yaml.safe_load(open(FRAMES_PATH))
    ontology  = yaml.safe_load(open(ONTOLOGY_PATH))

    # 3) Spec must still match lock (drift check).
    h = compute_hash(spec)
    if h != lock["hash"]:
        fail(f"DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")

    # 4) Ontology must be built from this exact lock.
    if ontology.get("spec_hash") != lock["hash"]:
        fail("ontology.yaml spec_hash does not match lock")

    # 5) Required top-level sections must exist.
    for key in ("classes", "zones", "vocabularies", "instances", "relationships"):
        if key not in ontology:
            fail(f"ontology missing section: {key}")

    # 6) Class groups must exist and contain core classes.
    classes = ontology["classes"]
    for group in ("infrastructure", "mobile_robots", "dynamic_entities"):
        if group not in classes:
            fail(f"classes missing group: {group}")

    # check key semantic classes exist
    for cls in ("panel", "row", "string", "combiner_box", "inverter_station",
                "disconnect", "fence", "gate", "person", "vehicle",
                "dust", "shadow", "hotspot", "cell_defect"):
        found = any(cls in grp for grp in classes.values())
        if not found:
            fail(f"missing required semantic class: {cls}")

    # 7) Every zone in spec must exist in ontology zones.
    spec_zones = set(spec["zones"].keys())
    onto_zones = set(ontology["zones"].keys())
    if spec_zones != onto_zones:
        fail(f"zone mismatch: missing={sorted(spec_zones - onto_zones)}, "
             f"extra={sorted(onto_zones - spec_zones)}")

    # 8) Controlled vocabularies must exist and be non-empty.
    vocab = ontology["vocabularies"]
    for key in ("fault_classes", "severity_levels", "verification_status",
                "entity_states", "autonomy_levels", "actions"):
        if not vocab.get(key):
            fail(f"missing or empty vocabulary: {key}")
    for fc in ("hotspot", "dust", "shadow", "cell_defect"):
        if fc not in vocab["fault_classes"]:
            fail(f"fault_classes missing: {fc}")

    # 9) Instances must match spec + registry exactly.
    inst = ontology["instances"]
    reg_panels = [p["panel_id"] for p in registry["panels"]]
    if sorted(inst.get("panels", [])) != sorted(reg_panels):
        fail("instances.panels does not match panel_registry.yaml")

    expected_rows = [f"R-{i:02d}" for i in range(1, int(spec["array"]["rows"]) + 1)]
    if sorted(inst.get("rows", [])) != sorted(expected_rows):
        fail("instances.rows mismatch")

    expected_strings = [f"S-{i:02d}" for i in range(1, int(spec["strings"]["count"]) + 1)]
    if sorted(inst.get("strings", [])) != sorted(expected_strings):
        fail("instances.strings mismatch")

    if sorted(inst.get("robots", [])) != sorted([spec["robots"]["rover"]["id"],
                                                 spec["robots"]["drone"]["id"]]):
        fail("instances.robots mismatch")

    if sorted(inst.get("zones", [])) != sorted(spec_zones):
        fail("instances.zones mismatch")

    # 10) Validate relationships list.
    rels = ontology["relationships"]
    if not isinstance(rels, list) or len(rels) == 0:
        fail("relationships list is empty or malformed")
    if ontology.get("relationship_count") != len(rels):
        fail(f"relationship_count={ontology.get('relationship_count')} "
             f"but list has {len(rels)}")

    # Build sets for edge validation
    frame_names = {f["name"] for f in frames["frames"]}
    known_entities = set(inst["panels"]) | set(inst["rows"]) | set(inst["strings"]) \
                   | set(inst["assets"]) | set(inst["robots"]) | set(inst["zones"])
    for s_group in inst["sensors"].values():
        known_entities |= set(s_group)

    # Validate each edge has subject, predicate, object, and valid frame refs
    panel_edge_preds = {p: set() for p in reg_panels}
    for i, r in enumerate(rels):
        if not all(k in r for k in ("subject", "predicate", "object")):
            fail(f"relationship[{i}] malformed: {r}")
        if r["subject"] not in known_entities and r["subject"] not in ("wgs84", "site_enu"):
            fail(f"relationship[{i}] unknown subject: {r['subject']}")
        if r["predicate"] == "has_frame":
            if r["object"] not in frame_names:
                fail(f"relationship[{i}] has_frame references missing frame: {r['object']}")
        if r["subject"] in panel_edge_preds:
            panel_edge_preds[r["subject"]].add(r["predicate"])

    # 11) Every panel must have its full 6-edge chain.
    required_panel_preds = {
        "part_of_row", "belongs_to_string", "wired_to_combiner",
        "protected_by_disconnect", "feeds_inverter", "has_frame"
    }
    for pid, preds in panel_edge_preds.items():
        missing = required_panel_preds - preds
        if missing:
            fail(f"panel {pid} missing relationships: {sorted(missing)}")

    # 12) All good → print summary and exit 0.
    print(f"✔ lock matches spec ({lock['hash'][:12]}…)")
    print(f"✔ ontology matches lock: {sum(len(v) for v in classes.values())} classes, "
          f"{len(onto_zones)} zones, {len(rels)} relationships")
    print(f"✔ all {len(reg_panels)} panels have full 6-edge chain + valid frames")
    print("✔ zones, vocabularies, and instances match spec/registry/frames")
    print("✔ ALL ONTOLOGY VERIFIED — Micro-step 3 complete")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()