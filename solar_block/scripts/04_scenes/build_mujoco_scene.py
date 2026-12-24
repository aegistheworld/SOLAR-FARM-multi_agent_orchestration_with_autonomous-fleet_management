#!/usr/bin/env python3
# ============================================================
# BUILD MUJOCO SCENE — generate assets/solar_block.xml (MJCF)
# from the locked site spec, frames, and panel registry.
# Isaac Sim loads the .usda file; MuJoCo loads this .xml file.
# Both represent the exact same physical solar block.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read site_spec.yaml, frames.yaml, panel_registry.yaml
# json     -> read lock, verify spec hash, log build history
# hashlib  -> recompute spec SHA-256
# sys      -> exit codes
# pathlib  -> project-root-relative paths
# datetime -> timestamps
import yaml, json, hashlib, sys
from pathlib import Path
from datetime import datetime, timezone

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/), so this
# works no matter which folder the terminal is in.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SPEC_PATH     = ROOT / "config/site_spec.yaml"
LOCK_PATH     = ROOT / "config/site_spec.lock"
FRAMES_PATH   = ROOT / "config/frames.yaml"
REGISTRY_PATH = ROOT / "config/panel_registry.yaml"
ONTOLOGY_PATH = ROOT / "config/ontology.yaml"
XML_PATH      = ROOT / "assets/solar_block.xml"
HISTORY_PATH  = ROOT / "config/spec_history.jsonl"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
# Same rule: drop versioning, sort keys, no spaces, SHA-256.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- VERIFY UPSTREAM FILES & LOCK ---------------------------
# Never build physics scene if spec drifted from its lock.
def verify_upstream(spec):
    for p in (LOCK_PATH, FRAMES_PATH, REGISTRY_PATH, ONTOLOGY_PATH):
        if not p.exists():
            raise SystemExit(f"❌ missing upstream file: {p}")

    lock = json.load(open(LOCK_PATH))
    h = compute_hash(spec)
    if h != lock["hash"]:
        raise SystemExit(f"❌ DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")

    frames_doc   = yaml.safe_load(open(FRAMES_PATH))
    registry_doc = yaml.safe_load(open(REGISTRY_PATH))
    ontology_doc = yaml.safe_load(open(ONTOLOGY_PATH))

    if frames_doc.get("spec_hash") != lock["hash"]:
        raise SystemExit("❌ frames.yaml spec_hash mismatch")
    if registry_doc.get("spec_hash") != lock["hash"]:
        raise SystemExit("❌ panel_registry.yaml spec_hash mismatch")
    if ontology_doc.get("spec_hash") != lock["hash"]:
        raise SystemExit("❌ ontology.yaml spec_hash mismatch")

    print(f"✔ lock + frames + registry + ontology verified ({lock['hash'][:12]}…)")
    return lock, frames_doc, registry_doc

# --- FORMAT NUMBERS AS MUJOCO STRINGS -----------------------
# MuJoCo expects "x y z" strings for pos and euler.
def v3(vec):
    return f"{vec[0]:.3f} {vec[1]:.3f} {vec[2]:.3f}"

# --- MAIN ---------------------------------------------------
def main():
    # 1) Load spec + verify locks
    spec = yaml.safe_load(open(SPEC_PATH))
    lock, frames_doc, registry_doc = verify_upstream(spec)

    frames = frames_doc["frames"]
    by_name = {fr["name"]: fr for fr in frames}

    # Build parent -> children map so we emit nested <body> tags
    # exactly matching frames.yaml parent chain.
    children = {}
    roots = []
    for fr in frames:
        parent = fr.get("parent")
        if parent is None:
            roots.append(fr["name"])
        else:
            children.setdefault(parent, []).append(fr["name"])

    # 2) Read core geometry from spec
    footprint   = spec["block"]["footprint_m"]
    block_north = float(footprint[0])   # 60 m
    block_east  = float(footprint[1])   # 40 m
    fence_h     = float(spec["block"]["fence"]["height_m"])
    gate_w      = float(spec["block"]["gate"]["width_m"])
    panel_l     = float(spec["array"]["panel"]["dims_m"][0])  # 2.28 m
    panel_w     = float(spec["array"]["panel"]["dims_m"][1])  # 1.13 m
    pole_h      = float(spec["sensors"]["pole_height_m"])     # 6.0 m

    # 3) Start XML lines
    lines = []
    lines += [
        '<mujoco model="solar_block">',
        '  <!-- Generated from locked site_spec.yaml + frames.yaml -->',
        f'  <!-- site_id={spec["site_id"]} spec_hash={lock["hash"]} -->',
        '',
        '  <!-- Compiler: angles in degrees (matches frames.yaml RPY), auto limits -->',
        '  <compiler angle="degree" autolimits="true"/>',
        '',
        '  <!-- Physics options: 2 ms timestep, Earth gravity -->',
        '  <option timestep="0.002" gravity="0 0 -9.81"/>',
        '',
        '  <!-- Visual defaults so the block is easy to inspect in viewer -->',
        '  <visual>',
        '    <headlight diffuse="0.6 0.6 0.6" ambient="0.3 0.3 0.3" specular="0.1 0.1 0.1"/>',
        '    <rgba haze="0.15 0.25 0.35 1"/>',
        '    <global azimuth="135" elevation="-20" offwidth="1280" offheight="720"/>',
        '  </visual>',
        '',
        '  <!-- Default visual settings for geoms -->',
        '  <default>',
        '    <geom contype="0" conaffinity="0" density="1"/>',
        '  </default>',
        '',
        '  <worldbody>',
    ]

    # 4) Helper to emit one frame body + its geometry
    # We use `nonlocal lines` so appending works cleanly inside nested function.
    def emit_body(name, indent):
        nonlocal lines
        fr = by_name[name]
        t   = fr["translation_m"]
        rpy = fr["rotation_rpy_deg"]
        kind = fr.get("kind", "entity")
        pad = " " * indent

        # Body header with exact local pos + euler from frames.yaml
        lines.append(f'{pad}<body name="{name}" pos="{v3(t)}" euler="{v3(rpy)}">')

        inner = " " * (indent + 2)

        # Geometry based on frame name / kind -------------------
        if name.startswith("P-"):
            # Panel box: origin at SW corner, so shift by half panel length/width
            hx = panel_l / 2.0
            hy = panel_w / 2.0
            lines.append(
                f'{inner}<geom name="{name}_mesh" type="box" '
                f'size="{hx:.3f} {hy:.3f} 0.020" pos="{hx:.3f} {hy:.3f} 0.000" '
                f'rgba="0.05 0.15 0.45 1"/>'
            )

        elif name.startswith("TH-") or name.startswith("RGB-"):
            # Pole goes from z = -pole_h up to 0 (frame origin is mount at top)
            # Camera box sits at frame origin.
            cam_rgba = "0.9 0.3 0.1 1" if name.startswith("TH-") else "0.2 0.6 0.9 1"
            cam_name = "ThermalCam" if name.startswith("TH-") else "RGBCam"
            lines.append(
                f'{inner}<geom name="{name}_pole" type="cylinder" '
                f'size="0.080 {pole_h/2.0:.3f}" pos="0 0 {-pole_h/2.0:.3f}" '
                f'rgba="0.4 0.4 0.4 1"/>'
            )
            lines.append(
                f'{inner}<geom name="{name}_{cam_name}" type="box" '
                f'size="0.175 0.125 0.125" pos="0 0 0" rgba="{cam_rgba}"/>'
            )

        elif name == "CB-01":
            lines.append(
                f'{inner}<geom name="CB-01_cabinet" type="box" '
                f'size="0.600 0.400 0.900" pos="0 0 0.900" rgba="0.5 0.5 0.55 1"/>'
            )

        elif name == "INV-01":
            lines.append(
                f'{inner}<geom name="INV-01_station" type="box" '
                f'size="2.000 1.250 1.100" pos="0 0 1.100" rgba="0.3 0.3 0.35 1"/>'
            )

        elif name in ("DS-01", "DS-02"):
            lines.append(
                f'{inner}<geom name="{name}_switch" type="box" '
                f'size="0.175 0.125 0.250" pos="0 0 0.000" rgba="0.8 0.7 0.1 1"/>'
            )

        elif name == "SIREN-01":
            lines.append(
                f'{inner}<geom name="SIREN-01_horn" type="cylinder" '
                f'size="0.180 0.175" pos="0 0 0" rgba="0.9 0.1 0.1 1"/>'
            )

        elif name in ("WL-01", "WL-02"):
            lines.append(
                f'{inner}<geom name="{name}_beacon" type="sphere" '
                f'size="0.150" pos="0 0 0" rgba="1.0 0.8 0.0 1"/>'
            )

        elif name == "GATE-01":
            lines.append(
                f'{inner}<geom name="GATE-01_barrier" type="box" '
                f'size="{gate_w/2.0:.3f} 0.100 0.150" pos="0 0 0.500" rgba="0.8 0.8 0.8 1"/>'
            )

        elif name == "RV-01":
            # Rover chassis + brush arm
            lines.append(
                f'{inner}<geom name="RV-01_chassis" type="box" '
                f'size="0.600 0.400 0.250" pos="0 0 0.350" rgba="0.1 0.7 0.2 1"/>'
            )
            lines.append(
                f'{inner}<geom name="RV-01_brush_arm" type="box" '
                f'size="0.175 0.125 0.300" pos="0.550 0 0.750" rgba="0.2 0.2 0.2 1"/>'
            )

        elif name == "DR-01":
            # Drone dock + drone body
            lines.append(
                f'{inner}<geom name="DR-01_dock" type="box" '
                f'size="0.600 0.600 0.200" pos="0 0 0.200" rgba="0.2 0.2 0.2 1"/>'
            )
            lines.append(
                f'{inner}<geom name="DR-01_body" type="box" '
                f'size="0.250 0.250 0.075" pos="0 0 0.550" rgba="0.9 0.9 0.9 1"/>'
            )

        elif name == "LIDAR-01":
            lines.append(
                f'{inner}<geom name="LIDAR-01_body" type="cylinder" '
                f'size="0.100 0.120" pos="0 0 0" rgba="0.2 0.9 0.9 1"/>'
            )

        elif name == "RADAR-01":
            lines.append(
                f'{inner}<geom name="RADAR-01_body" type="box" '
                f'size="0.250 0.100 0.150" pos="0 0 0" rgba="0.9 0.5 0.1 1"/>'
            )

        elif name == "WX-01":
            lines.append(
                f'{inner}<geom name="WX-01_pole" type="cylinder" '
                f'size="0.050 1.500" pos="0 0 -1.500" rgba="0.5 0.5 0.5 1"/>'
            )
            lines.append(
                f'{inner}<geom name="WX-01_head" type="sphere" '
                f'size="0.150" pos="0 0 0" rgba="0.9 0.9 0.9 1"/>'
            )

        # Recurse to child frames (sorted for deterministic output)
        for child in sorted(children.get(name, [])):
            emit_body(child, indent + 2)

        lines.append(f"{pad}</body>")

    # 5) Emit root frame(s) from frames.yaml (normally just wgs84)
    for root in sorted(roots):
        # Special handling for site_enu: attach terrain, perimeter fence,
        # and zone boxes directly inside it so coordinates match USD.
        if root == "wgs84":
            lines.append('    <body name="wgs84" pos="0 0 0" euler="0 0 0">')
            # site_enu as child of wgs84 (pos 0,0,0)
            lines.append('      <body name="site_enu" pos="0 0 0" euler="0 0 0">')

            # Terrain slab: top surface at z=0, 40 m East x 60 m North
            lines.append(
                f'        <geom name="Terrain" type="box" '
                f'size="{block_east/2.0:.3f} {block_north/2.0:.3f} 0.050" '
                f'pos="{block_east/2.0:.3f} {block_north/2.0:.3f} -0.050" '
                f'rgba="0.45 0.40 0.30 1"/>'
            )

            # Perimeter fence: 5 segments leaving a gate gap on south side
            sw_w = (block_east - gate_w) / 2.0
            se_x = (block_east + gate_w) / 2.0
            lines.append(
                f'        <geom name="Fence_SW" type="box" '
                f'size="{sw_w/2.0:.3f} 0.050 {fence_h/2.0:.3f}" '
                f'pos="{sw_w/2.0:.3f} 0.000 {fence_h/2.0:.3f}" rgba="0.3 0.3 0.3 1"/>'
            )
            lines.append(
                f'        <geom name="Fence_SE" type="box" '
                f'size="{sw_w/2.0:.3f} 0.050 {fence_h/2.0:.3f}" '
                f'pos="{se_x + sw_w/2.0:.3f} 0.000 {fence_h/2.0:.3f}" rgba="0.3 0.3 0.3 1"/>'
            )
            lines.append(
                f'        <geom name="Fence_North" type="box" '
                f'size="{block_east/2.0:.3f} 0.050 {fence_h/2.0:.3f}" '
                f'pos="{block_east/2.0:.3f} {block_north:.3f} {fence_h/2.0:.3f}" rgba="0.3 0.3 0.3 1"/>'
            )
            lines.append(
                f'        <geom name="Fence_East" type="box" '
                f'size="0.050 {block_north/2.0:.3f} {fence_h/2.0:.3f}" '
                f'pos="{block_east:.3f} {block_north/2.0:.3f} {fence_h/2.0:.3f}" rgba="0.3 0.3 0.3 1"/>'
            )
            lines.append(
                f'        <geom name="Fence_West" type="box" '
                f'size="0.050 {block_north/2.0:.3f} {fence_h/2.0:.3f}" '
                f'pos="0.000 {block_north/2.0:.3f} {fence_h/2.0:.3f}" rgba="0.3 0.3 0.3 1"/>'
            )

            # All direct children of site_enu (block_origin, poles, assets, etc.)
            for child in sorted(children.get("site_enu", [])):
                emit_body(child, 8)

            # Zone boxes (visual-only, transparent) at same centers/sizes as USD
            zone_boxes = {
                "zone_block":          (block_east/2, block_north/2, 0.2, block_east, block_north, 0.4, "0.2 0.8 0.2 0.15"),
                "zone_array":          (6.0 + (5*panel_l)/2, 4.0 + 21.0, 0.5, 5*panel_l + 2, 43.0, 1.0, "0.2 0.4 0.9 0.15"),
                "zone_restricted":     (block_east - 4, block_north/2, 1.0, 4.0, 4.0, 2.0, "0.9 0.1 0.1 0.20"),
                "zone_no_fly":         (block_east - 1.5, block_north/2, 5.0, 12.0, 12.0, 10.0, "1.0 0.0 0.0 0.10"),
                "zone_rover_keepout":  (6.0 + (5*panel_l)/2, 4.0 + 21.0, 0.3, 5*panel_l, 43.0, 0.6, "0.9 0.6 0.0 0.15"),
                "zone_drone_corridor": (6.0 + (5*panel_l)/2, 4.0 + 21.0, 17.5, 12.0, 44.0, 25.0, "0.0 0.8 0.9 0.08"),
                "zone_gate":           (block_east/2, 0.0, 1.0, gate_w, 4.0, 2.0, "0.9 0.9 0.0 0.20"),
            }
            lines.append('        <body name="Zones" pos="0 0 0" euler="0 0 0">')
            for zname, (cx, cy, cz, sx, sy, sz, rgba) in zone_boxes.items():
                lines.append(
                    f'          <geom name="{zname}" type="box" '
                    f'size="{sx/2.0:.3f} {sy/2.0:.3f} {sz/2.0:.3f}" '
                    f'pos="{cx:.3f} {cy:.3f} {cz:.3f}" rgba="{rgba}"/>'
                )
            lines.append('        </body>')

            lines.append('      </body>')
            lines.append('    </body>')
        else:
            emit_body(root, 4)

    # 6) Close tags
    lines += [
        '  </worldbody>',
        '</mujoco>',
    ]

    # 7) Write assets/solar_block.xml
    XML_PATH.parent.mkdir(parents=True, exist_ok=True)
    XML_PATH.write_text("\n".join(lines) + "\n")
    print(f"✔ wrote {XML_PATH} ({len(lines)} lines)")

    # 8) Log build event to history
    with open(HISTORY_PATH, "a") as f:
        f.write(json.dumps({
            "event": "mujoco_scene_built",
            "spec_hash": lock["hash"],
            "xml_path": str(XML_PATH.relative_to(ROOT)),
            "frame_count": len(frames),
            "at": datetime.now(timezone.utc).isoformat(),
        }) + "\n")
    print("✔ logged mujoco_scene_built to history")
    print(f"✔ MJCF includes all {len(frames)} frame bodies + terrain + 5 fence segments + 7 zones")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()