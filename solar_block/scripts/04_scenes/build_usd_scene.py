#!/usr/bin/env python3
# ============================================================
# BUILD USD SCENE — generate assets/solar_block.usda from the
# locked site spec, frames, panel registry, and ontology.
# Produces a valid OpenUSD ASCII (.usda) 3D scene with exact
# frame poses, panel array, perimeter, sensors, electrical
# assets, robots, and zone volumes.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read spec/registry/frames/ontology
# json     -> read lock, verify spec hash, log history
# hashlib  -> recompute spec SHA-256
# sys      -> exit codes
# pathlib  -> project-root-relative paths
# datetime -> timestamps
import yaml, json, hashlib, sys
from pathlib import Path
from datetime import datetime, timezone

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/), so this
# script runs from any folder.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SPEC_PATH     = ROOT / "config/site_spec.yaml"
LOCK_PATH     = ROOT / "config/site_spec.lock"
REGISTRY_PATH = ROOT / "config/panel_registry.yaml"
FRAMES_PATH   = ROOT / "config/frames.yaml"
ONTOLOGY_PATH = ROOT / "config/ontology.yaml"
USD_PATH      = ROOT / "assets/solar_block.usda"
HISTORY_PATH  = ROOT / "config/spec_history.jsonl"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- VERIFY ALL UPSTREAM LOCKS BEFORE BUILDING --------------
def verify_upstream(spec):
    for p in (LOCK_PATH, REGISTRY_PATH, FRAMES_PATH, ONTOLOGY_PATH):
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
    return lock, frames_doc, registry_doc, ontology_doc

# --- SMALL USDA FORMATTER HELPERS ---------------------------
# Format numbers cleanly for USDA output.
def f3(v):
    # format a 3-element vector as (x, y, z)
    return f"({v[0]:.3f}, {v[1]:.3f}, {v[2]:.3f})"

# Build a simple transform block for an Xform prim:
# translation + rotateXYZ + xformOpOrder.
def xform_ops(translate, rotate_xyz):
    return [
        f"        double3 xformOp:translate = {f3(translate)}",
        f"        float3 xformOp:rotateXYZ = {f3(rotate_xyz)}",
        '        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]',
    ]

# --- BUILD PRIM PATH FOR EVERY FRAME ------------------------
# Walk the parent chain from a frame up to site_enu so the
# USD prim path mirrors the exact frame tree.
def prim_path_for(frame_name, by_name):
    parts = []
    cur = frame_name
    while cur is not None and cur != "wgs84":
        parts.append(cur)
        cur = by_name[cur]["parent"]
    parts.reverse()
    # place everything under /World/site_enu/...
    return "/World/site_enu/" + "/".join(parts)

# --- BUILD THE PERIMETER FENCE WITH GATE GAP ----------------
# 4 fence segments around block_east x block_north, 2.4 m tall,
# leaving a 6 m gate opening centered on south side (y = 0).
def build_fence_lines(block_east, block_north, fence_h, gate_w):
    lines = []
    indent = "            "
    # South-west segment (from x=0 to x=(east-gate_w)/2)
    sw_w = (block_east - gate_w) / 2.0
    lines += [
        f'{indent}def Cube "Fence_SW"',
        f'{indent}{{',
        f'{indent}    double size = 1',
        f'{indent}    double3 xformOp:translate = ({sw_w/2:.3f}, 0.0, {fence_h/2:.3f})',
        f'{indent}    float3 xformOp:scale = ({sw_w:.3f}, 0.1, {fence_h:.3f})',
        f'{indent}    uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
        f'{indent}}}',
    ]
    # South-east segment (from x=(east+gate_w)/2 to x=east)
    se_w = sw_w
    se_x = (block_east + gate_w) / 2.0
    lines += [
        f'{indent}def Cube "Fence_SE"',
        f'{indent}{{',
        f'{indent}    double size = 1',
        f'{indent}    double3 xformOp:translate = ({se_x + se_w/2:.3f}, 0.0, {fence_h/2:.3f})',
        f'{indent}    float3 xformOp:scale = ({se_w:.3f}, 0.1, {fence_h:.3f})',
        f'{indent}    uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
        f'{indent}}}',
    ]
    # North fence (full east span)
    lines += [
        f'{indent}def Cube "Fence_North"',
        f'{indent}{{',
        f'{indent}    double size = 1',
        f'{indent}    double3 xformOp:translate = ({block_east/2:.3f}, {block_north:.3f}, {fence_h/2:.3f})',
        f'{indent}    float3 xformOp:scale = ({block_east:.3f}, 0.1, {fence_h:.3f})',
        f'{indent}    uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
        f'{indent}}}',
    ]
    # East fence (full north span)
    lines += [
        f'{indent}def Cube "Fence_East"',
        f'{indent}{{',
        f'{indent}    double size = 1',
        f'{indent}    double3 xformOp:translate = ({block_east:.3f}, {block_north/2:.3f}, {fence_h/2:.3f})',
        f'{indent}    float3 xformOp:scale = (0.1, {block_north:.3f}, {fence_h:.3f})',
        f'{indent}    uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
        f'{indent}}}',
    ]
    # West fence (full north span)
    lines += [
        f'{indent}def Cube "Fence_West"',
        f'{indent}{{',
        f'{indent}    double size = 1',
        f'{indent}    double3 xformOp:translate = (0.0, {block_north/2:.3f}, {fence_h/2:.3f})',
        f'{indent}    float3 xformOp:scale = (0.1, {block_north:.3f}, {fence_h:.3f})',
        f'{indent}    uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
        f'{indent}}}',
    ]
    return lines

# --- MAIN ---------------------------------------------------
def main():
    # 1) Load spec + verify all upstream locks
    spec = yaml.safe_load(open(SPEC_PATH))
    lock, frames_doc, registry_doc, ontology_doc = verify_upstream(spec)

    frames = frames_doc["frames"]
    by_name = {fr["name"]: fr for fr in frames}
    children = {}
    for fr in frames:
        children.setdefault(fr["parent"], []).append(fr["name"])

    # 2) Read core geometry numbers from spec
    footprint    = spec["block"]["footprint_m"]
    block_north  = float(footprint[0])   # 60 m
    block_east   = float(footprint[1])   # 40 m
    fence_h      = float(spec["block"]["fence"]["height_m"])
    gate_w       = float(spec["block"]["gate"]["width_m"])
    panel_l      = float(spec["array"]["panel"]["dims_m"][0])  # 2.28
    panel_w      = float(spec["array"]["panel"]["dims_m"][1])  # 1.13
    pole_h       = float(spec["sensors"]["pole_height_m"])

    # 3) Assemble USDA lines
    lines = []
    lines += [
        "#usda 1.0",
        "(",
        '    defaultPrim = "World"',
        "    metersPerUnit = 1",
        '    upAxis = "Z"',
        "    customLayerData = {",
        f'        string site_id = "{spec["site_id"]}"',
        f'        string spec_version = "{spec["version"]}"',
        f'        string spec_hash = "{lock["hash"]}"',
        f'        string twin_version = "{lock["version"]}"',
        f'        string generated_at = "{datetime.now(timezone.utc).isoformat()}"',
        "    }",
        ")",
        "",
        'def Xform "World"',
        "{",
        '    def Xform "site_enu"',
        "    {",
    ]

    # 4) Terrain slab (40 m East x 60 m North, thin slab below z=0)
    lines += [
        '        def Cube "Terrain"',
        "        {",
        "            double size = 1",
        f"            double3 xformOp:translate = ({block_east/2:.3f}, {block_north/2:.3f}, -0.05)",
        f"            float3 xformOp:scale = ({block_east:.3f}, {block_north:.3f}, 0.10)",
        '            uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
        "        }",
    ]

    # 5) Perimeter fence group with gate gap on south side
    lines += [
        '        def Xform "Perimeter"',
        "        {",
    ]
    lines += build_fence_lines(block_east, block_north, fence_h, gate_w)
    lines += [
        "        }",
    ]

    # 6) Recursively emit every frame from frames.yaml as Xform prims.
    #    We start from site_enu's children (skip wgs84/site_enu themselves
    #    since site_enu prim is already open above).
    emitted_paths = set()

    def emit_frame(name, indent_level):
        nonlocal lines
        fr = by_name[name]
        ind = " " * indent_level
        # If this is the array_origin or block_origin or row/panel/sensor/asset,
        # emit an Xform with exact translation + rotation from frames.yaml.
        custom_id = name
        kind = fr.get("kind", "entity")
        lines.append(f'{ind}{{}}'.replace("{}", f'def Xform "{name}"'))
        lines.append(f"{ind}(")
        lines.append(f"{ind}    customData = {{")
        lines.append(f'{ind}        string entity_id = "{custom_id}"')
        lines.append(f'{ind}        string kind = "{kind}"')
        lines.append(f"{ind}    }}")
        lines.append(f"{ind})")
        lines.append(f"{ind}{{")
        # standard transform ops from frames.yaml
        t = fr["translation_m"]
        r = fr["rotation_rpy_deg"]
        lines.append(f"{ind}    double3 xformOp:translate = {f3(t)}")
        lines.append(f"{ind}    float3 xformOp:rotateXYZ = {f3(r)}")
        lines.append(f'{ind}    uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ"]')

        # Panel geometry for P-xxxx frames
        if name.startswith("P-"):
            # Panel mesh from SW corner: local +X length, +Y width, thin Z
            lines += [
                f'{ind}    def Cube "PanelMesh"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        double3 xformOp:translate = ({panel_l/2:.3f}, {panel_w/2:.3f}, 0.0)",
                f"{ind}        float3 xformOp:scale = ({panel_l:.3f}, {panel_w:.3f}, 0.04)",
                f'{ind}        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                f"{ind}    }}",
            ]

        # Pole + camera body for perimeter camera poles (TH-xx / RGB-xx)
        elif name.startswith("TH-") or name.startswith("RGB-"):
            # Cylinder pole from z=-pole_h to z=0 (mount point at top = frame origin)
            cam_kind = "ThermalCam" if name.startswith("TH-") else "RGBCam"
            lines += [
                f'{ind}    def Cylinder "Pole"',
                f"{ind}    {{",
                f"{ind}        double radius = 0.08",
                f"{ind}        double height = {pole_h:.3f}",
                f"{ind}        double3 xformOp:translate = (0.0, 0.0, {-pole_h/2:.3f})",
                f'{ind}        uniform token[] xformOpOrder = ["xformOp:translate"]',
                f"{ind}    }}",
                f'{ind}    def Cube "{cam_kind}"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        float3 xformOp:scale = (0.35, 0.25, 0.25)",
                f"{ind}    }}",
            ]

        # Combiner box, inverter, gate, rover, drone, weather, lidar, radar, siren, lights
        elif name == "CB-01":
            lines += [
                f'{ind}    def Cube "CombinerCabinet"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        double3 xformOp:translate = (0.0, 0.0, 0.9)",
                f"{ind}        float3 xformOp:scale = (1.2, 0.8, 1.8)",
                f'{ind}        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                f"{ind}    }}",
            ]
        elif name == "INV-01":
            lines += [
                f'{ind}    def Cube "InverterStation"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        double3 xformOp:translate = (0.0, 0.0, 1.1)",
                f"{ind}        float3 xformOp:scale = (4.0, 2.5, 2.2)",
                f'{ind}        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                f"{ind}    }}",
            ]
        elif name == "GATE-01":
            lines += [
                f'{ind}    def Cube "GateBarrier"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        double3 xformOp:translate = (0.0, 0.0, 0.5)",
                f"{ind}        float3 xformOp:scale = ({gate_w:.3f}, 0.2, 0.3)",
                f'{ind}        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                f"{ind}    }}",
            ]
        elif name == "RV-01":
            lines += [
                f'{ind}    def Cube "RoverChassis"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        double3 xformOp:translate = (0.0, 0.0, 0.35)",
                f"{ind}        float3 xformOp:scale = (1.2, 0.8, 0.5)",
                f'{ind}        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                f"{ind}    }}",
                f'{ind}    def Cube "BrushArm"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        double3 xformOp:translate = (0.55, 0.0, 0.75)",
                f"{ind}        float3 xformOp:scale = (0.35, 0.25, 0.6)",
                f'{ind}        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                f"{ind}    }}",
            ]
        elif name == "DR-01":
            lines += [
                f'{ind}    def Cube "DroneDock"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        double3 xformOp:translate = (0.0, 0.0, 0.2)",
                f"{ind}        float3 xformOp:scale = (1.2, 1.2, 0.4)",
                f'{ind}        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                f"{ind}    }}",
                f'{ind}    def Cube "DroneBody"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        double3 xformOp:translate = (0.0, 0.0, 0.55)",
                f"{ind}        float3 xformOp:scale = (0.5, 0.5, 0.15)",
                f'{ind}        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                f"{ind}    }}",
            ]
        elif name == "WL-01" or name == "WL-02":
            lines += [
                f'{ind}    def Sphere "Beacon"',
                f"{ind}    {{",
                f"{ind}        double radius = 0.15",
                f"{ind}    }}",
            ]
        elif name == "SIREN-01":
            lines += [
                f'{ind}    def Cylinder "SirenHorn"',
                f"{ind}    {{",
                f"{ind}        double radius = 0.18",
                f"{ind}        double height = 0.35",
                f"{ind}    }}",
            ]
        elif name == "DS-01" or name == "DS-02":
            lines += [
                f'{ind}    def Cube "DisconnectSwitch"',
                f"{ind}    {{",
                f"{ind}        double size = 1",
                f"{ind}        float3 xformOp:scale = (0.35, 0.25, 0.5)",
                f"{ind}    }}",
            ]

        # Recurse into child frames (sorted for deterministic output)
        for child in sorted(children.get(name, [])):
            emit_frame(child, indent_level + 4)

        lines.append(f"{ind}}}")

    # Emit all direct children of site_enu (except wgs84)
    for child in sorted(children.get("site_enu", [])):
        emit_frame(child, 8)

    # 7) Zone visualization prims under site_enu/Zones
    lines += [
        '        def Xform "Zones"',
        "        {",
    ]
    zone_boxes = {
        # zone name: (center_x, center_y, center_z, scale_x, scale_y, scale_z)
        "zone_block":          (block_east/2, block_north/2, 0.2, block_east, block_north, 0.4),
        "zone_array":          (6.0 + (5*panel_l)/2, 4.0 + 21.0, 0.5, 5*panel_l + 2, 43.0, 1.0),
        "zone_restricted":     (block_east - 4, block_north/2, 1.0, 4.0, 4.0, 2.0),
        "zone_no_fly":         (block_east - 1.5, block_north/2, 5.0, 12.0, 12.0, 10.0),
        "zone_rover_keepout":  (6.0 + (5*panel_l)/2, 4.0 + 21.0, 0.3, 5*panel_l, 43.0, 0.6),
        "zone_drone_corridor": (6.0 + (5*panel_l)/2, 4.0 + 21.0, 17.5, 12.0, 44.0, 25.0),
        "zone_gate":           (block_east/2, 0.0, 1.0, gate_w, 4.0, 2.0),
    }
    for zname, (cx, cy, cz, sx, sy, sz) in zone_boxes.items():
        lines += [
            f'            def Cube "{zname}"',
            "            {",
            "                double size = 1",
            f"                double3 xformOp:translate = ({cx:.3f}, {cy:.3f}, {cz:.3f})",
            f"                float3 xformOp:scale = ({sx:.3f}, {sy:.3f}, {sz:.3f})",
            '                uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
            "            }",
        ]
    lines += [
        "        }",
        "    }",
        "}",
    ]

    # 8) Write assets/solar_block.usda
    USD_PATH.parent.mkdir(parents=True, exist_ok=True)
    USD_PATH.write_text("\n".join(lines) + "\n")
    print(f"✔ wrote {USD_PATH} ({len(lines)} lines)")

    # 9) Log build event
    with open(HISTORY_PATH, "a") as f:
        f.write(json.dumps({
            "event": "usd_scene_built",
            "spec_hash": lock["hash"],
            "usd_path": str(USD_PATH.relative_to(ROOT)),
            "frame_count": len(frames),
            "at": datetime.now(timezone.utc).isoformat(),
        }) + "\n")
    print("✔ logged usd_scene_built to history")

    # 10) Summary
    print(f"✔ scene includes {len(frames)} frame prims, terrain, perimeter fence + gate, "
          f"40 panels, 12 camera poles, electrical assets, rover, drone, 7 zones")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()