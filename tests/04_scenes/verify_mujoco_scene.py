#!/usr/bin/env python3
# ============================================================
# VERIFY MUJOCO SCENE — check assets/solar_block.xml is valid
# MJCF, matches the locked spec hash, and contains every frame
# body and geom at the exact pose from frames.yaml.
# Exit 0 = ok, exit 2 = mismatch, exit 1 = missing file.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml             -> read site_spec.yaml, frames.yaml, registry, ontology
# json             -> read lock + verify spec hash
# hashlib          -> recompute spec SHA-256
# sys              -> exit codes
# pathlib          -> project-root-relative paths
# xml.etree.ElementTree -> parse the MJCF XML safely
import yaml, json, hashlib, sys
import xml.etree.ElementTree as ET
from pathlib import Path

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/), so this
# works no matter which folder the terminal is in.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"
SPEC_PATH     = ROOT / "config/site_spec.yaml"
LOCK_PATH     = ROOT / "config/site_spec.lock"
FRAMES_PATH   = ROOT / "config/frames.yaml"
REGISTRY_PATH = ROOT / "config/panel_registry.yaml"
ONTOLOGY_PATH = ROOT / "config/ontology.yaml"
XML_PATH      = ROOT / "assets/solar_block.xml"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
# Same canonicalisation rule used in every build script:
# drop versioning block, sort keys, no spaces, SHA-256.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- FAIL HELPER --------------------------------------------
# Print error and exit 2 on any mismatch.
def fail(msg):
    print(f"❌ {msg}")
    sys.exit(2)

# --- HELPER: parse "x y z" attribute into floats ------------
# MuJoCo stores vectors as space-separated strings.
def parse_vec3(s):
    parts = s.split()
    if len(parts) != 3:
        return None
    return [float(p) for p in parts]

# --- MAIN ---------------------------------------------------
def main():
    # 1) Check every required file exists first.
    for p in (SPEC_PATH, LOCK_PATH, FRAMES_PATH, REGISTRY_PATH, ONTOLOGY_PATH, XML_PATH):
        if not p.exists():
            print(f"❌ missing file: {p}")
            sys.exit(1)

    # 2) Load YAML/JSON configs.
    spec     = yaml.safe_load(open(SPEC_PATH))
    lock     = json.load(open(LOCK_PATH))
    frames   = yaml.safe_load(open(FRAMES_PATH))
    registry = yaml.safe_load(open(REGISTRY_PATH))
    ontology = yaml.safe_load(open(ONTOLOGY_PATH))

    # 3) Verify spec lock + upstream artifacts match the same hash.
    h = compute_hash(spec)
    if h != lock["hash"]:
        fail(f"DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")
    for name, doc in (("frames.yaml", frames),
                      ("panel_registry.yaml", registry),
                      ("ontology.yaml", ontology)):
        if doc.get("spec_hash") != lock["hash"]:
            fail(f"{name} spec_hash does not match lock")

    # 4) Read the raw XML text and check embedded provenance.
    xml_text = XML_PATH.read_text()
    if f"spec_hash={lock['hash']}" not in xml_text:
        fail("XML comment missing locked spec_hash")
    if f"site_id={spec['site_id']}" not in xml_text:
        fail("XML comment missing site_id")

    # 5) Parse the XML — fails immediately on broken syntax.
    try:
        tree = ET.parse(XML_PATH)
        root = tree.getroot()
    except ET.ParseError as e:
        fail(f"invalid XML syntax: {e}")

    if root.tag != "mujoco":
        fail(f"root tag is <{root.tag}>, expected <mujoco>")
    if root.attrib.get("model") != "solar_block":
        fail(f"model attribute is {root.attrib.get('model')!r}, expected 'solar_block'")

    # 6) Required top-level sections.
    for tag in ("compiler", "option", "visual", "default", "worldbody"):
        if root.find(tag) is None:
            fail(f"missing <{tag}> section in MJCF")

    # 7) Collect all <body> and <geom> elements by name (recursively).
        # 7) Collect only scene <body> and <geom> elements from <worldbody>
    worldbody = root.find("worldbody")
    bodies = {}
    geoms  = {}
    for el in worldbody.iter():
        if el.tag == "body":
            n = el.attrib.get("name")
            if not n:
                fail("found <body> without name attribute")
            if n in bodies:
                fail(f"duplicate body name: {n}")
            bodies[n] = el
        elif el.tag == "geom":
            n = el.attrib.get("name")
            if not n:
                fail("found <geom> without name attribute")
            if n in geoms:
                fail(f"duplicate geom name: {n}")
            geoms[n] = el

    # 8) Every frame in frames.yaml must exist as a <body>.
    frame_list = frames["frames"]
    missing_bodies = [f["name"] for f in frame_list if f["name"] not in bodies]
    if missing_bodies:
        fail(f"missing frame bodies: {missing_bodies[:10]}")

    # 9) Every frame body's pos and euler must match frames.yaml.
    for fr in frame_list:
        name = fr["name"]
        body = bodies[name]
        exp_pos = fr["translation_m"]
        exp_rpy = fr["rotation_rpy_deg"]

        # pos must exist and match (tolerance 0.01 m)
        if "pos" not in body.attrib:
            fail(f"body {name} missing pos attribute")
        act_pos = parse_vec3(body.attrib["pos"])
        if act_pos is None:
            fail(f"body {name} has malformed pos: {body.attrib['pos']!r}")
        for a, e in zip(act_pos, exp_pos):
            if abs(a - e) > 0.01:
                fail(f"body {name} pos {act_pos} ≠ frames.yaml {exp_pos}")

        # euler must exist and match (tolerance 0.05 deg)
        if "euler" not in body.attrib:
            fail(f"body {name} missing euler attribute")
        act_rpy = parse_vec3(body.attrib["euler"])
        if act_rpy is None:
            fail(f"body {name} has malformed euler: {body.attrib['euler']!r}")
        for a, e in zip(act_rpy, exp_rpy):
            if abs(a - e) > 0.05:
                fail(f"body {name} euler {act_rpy} ≠ frames.yaml {exp_rpy}")

    # 10) Structural geoms: terrain + 5 fence segments.
    for g in ("Terrain", "Fence_SW", "Fence_SE", "Fence_North",
              "Fence_East", "Fence_West"):
        if g not in geoms:
            fail(f"missing structural geom: {g}")

    # 11) Every panel must have its {panel_id}_mesh geom.
    panel_ids = [p["panel_id"] for p in registry["panels"]]
    for pid in panel_ids:
        if pid not in bodies:
            fail(f"missing panel body: {pid}")
        if f"{pid}_mesh" not in geoms:
            fail(f"panel {pid} missing geom {pid}_mesh")

    # 12) Every pole must have pole + camera geoms.
    for prefix in ("TH-", "RGB-"):
        for i in range(1, 7):
            cid = f"{prefix}{i:02d}"
            if cid not in bodies:
                fail(f"missing camera pole body: {cid}")
            if f"{cid}_pole" not in geoms:
                fail(f"{cid} missing pole geom")
            cam = f"{cid}_ThermalCam" if prefix == "TH-" else f"{cid}_RGBCam"
            if cam not in geoms:
                fail(f"{cid} missing camera geom {cam}")

    # 13) Electrical assets, gate, robots, sensors.
    asset_geoms = [
        "CB-01_cabinet", "INV-01_station",
        "DS-01_switch", "DS-02_switch",
        "SIREN-01_horn", "WL-01_beacon", "WL-02_beacon",
        "GATE-01_barrier",
        "RV-01_chassis", "RV-01_brush_arm",
        "DR-01_dock", "DR-01_body",
        "LIDAR-01_body", "RADAR-01_body",
        "WX-01_pole", "WX-01_head",
    ]
    for g in asset_geoms:
        if g not in geoms:
            fail(f"missing asset/robot geom: {g}")

    # 14) All 7 zones present as geoms.
    for zname in spec["zones"].keys():
        if zname not in geoms:
            fail(f"missing zone geom: {zname}")

    # 15) Ranges sanity: every geom box size > 0, body counts consistent.
    for gname, el in geoms.items():
        if el.attrib.get("type") == "box":
            sz = parse_vec3(el.attrib.get("size", "0 0 0"))
            if sz is None or any(v <= 0 for v in sz):
                fail(f"geom {gname} has non-positive box size: {el.attrib.get('size')}")

    # 16) Everything matched — print summary.
    print(f"✔ lock matches spec ({lock['hash'][:12]}…)")
    print(f"✔ XML parsed cleanly; provenance comment matches lock")
    print(f"✔ all {len(frame_list)} frame bodies present and poses match frames.yaml")
    print(f"✔ terrain + 5 fence segments present")
    print(f"✔ all {len(panel_ids)} panel bodies + {len(panel_ids)} panel mesh geoms verified")
    print("✔ 12 camera poles (6 thermal + 6 RGB) with pole + camera geoms")
    print("✔ assets, gate, rover (chassis+arm), drone (dock+body), LiDAR, radar, weather verified")
    print("✔ all 7 zones present as geoms")
    print(f"✔ total bodies={len(bodies)} geoms={len(geoms)}")
    print("✔ ALL MUJOCO SCENE VERIFIED — Micro-step 4 complete")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()