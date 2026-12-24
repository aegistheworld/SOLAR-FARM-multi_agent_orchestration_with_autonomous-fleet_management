#!/usr/bin/env python3
# ============================================================
# BUILD FRAMES — define the coordinate frame chain for the
# solar block and generate config/frames.yaml from the locked
# site_spec.yaml. Every sensor, robot, and panel will hang off
# this tree.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read spec, write frames.yaml
# json     -> read lock + verify hash + append history
# hashlib  -> recompute spec hash
# math     -> trigonometry for tilt / yaw calculations
# sys      -> exit codes
# pathlib  -> project-root-relative paths
# datetime -> timestamps
import yaml, json, hashlib, math, sys
from pathlib import Path
from datetime import datetime, timezone

# --- PATHS --------------------------------------------------
# ROOT is project root, so this script works from anywhere.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SPEC_PATH    = ROOT / "config/site_spec.yaml"
LOCK_PATH    = ROOT / "config/site_spec.lock"
FRAMES_PATH  = ROOT / "config/frames.yaml"
HISTORY_PATH = ROOT / "config/spec_history.jsonl"

# --- HASH CHECK (same rule as lock_spec.py) -----------------
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- VERIFY LOCK BEFORE BUILDING ----------------------------
def verify_lock(spec):
    if not LOCK_PATH.exists():
        raise SystemExit("❌ lock missing — run scripts/lock_spec.py first")
    lock = json.load(open(LOCK_PATH))
    h = compute_hash(spec)
    if h != lock["hash"]:
        raise SystemExit(f"❌ DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")
    print(f"✔ lock verified: {h[:12]}…")
    return lock

# --- SMALL HELPER: append one frame -------------------------
# Every frame is: name, parent, translation_m, rotation_rpy_deg, kind
# rotation_rpy_deg = [roll_x_deg, pitch_y_deg, yaw_z_deg]
# convention: R = Rz(yaw) * Ry(pitch) * Rx(roll) in site ENU
def add_frame(frames, name, parent, t, rpy, kind):
    frames.append({
        "name": name,
        "parent": parent,
        "translation_m": [round(float(v), 3) for v in t],
        "rotation_rpy_deg": [round(float(v), 3) for v in rpy],
        "kind": kind,
    })

# --- MAIN ---------------------------------------------------
def main():
    # 1) Load spec + verify lock
    spec = yaml.safe_load(open(SPEC_PATH))
    lock = verify_lock(spec)

    # 2) Read geometry from spec
    # footprint_m is [long_side, short_side].
    # The 8 rows at 6 m pitch need ~43 m along North, so we treat
    # footprint as [north_extent, east_extent] = [60, 40].
    footprint = spec["block"]["footprint_m"]
    block_north = float(footprint[0])
    block_east  = float(footprint[1])

    arr     = spec["array"]
    panel_l = float(arr["panel"]["dims_m"][0])   # 2.28 m along East
    panel_w = float(arr["panel"]["dims_m"][1])   # 1.13 m along slope
    tilt    = float(arr["panel"]["tilt_deg"])    # 25 deg
    rows    = int(arr["rows"])
    ppr     = int(arr["panels_per_row"])
    pitch   = float(arr["row_pitch_m"])
    mount_h = float(arr["mount_height_m"])

    # 3) Geometry sanity: array must fit inside block
    array_width = ppr * panel_l                                  # East span
    array_depth = (rows - 1) * pitch + panel_w * math.cos(math.radians(tilt))
    if array_width > block_east or array_depth > block_north:
        raise SystemExit(
            f"❌ array does not fit block: array {array_width:.1f}×{array_depth:.1f} m "
            f"vs block east×north {block_east}×{block_north} m"
        )
    print(f"✔ block east={block_east} m, north={block_north} m; "
          f"array {array_width:.1f}×{array_depth:.1f} m fits")

    # 4) Build frames list
    frames = []

    # --- root chain: WGS84 → site ENU → block → array ---
    add_frame(frames, "wgs84", None, [0, 0, 0], [0, 0, 0], "geodetic")
    add_frame(frames, "site_enu", "wgs84", [0, 0, 0], [0, 0, 0], "local_enu")
    add_frame(frames, "block_origin", "site_enu",
              [block_east / 2, block_north / 2, 0], [0, 0, 0], "block")
    # array origin is at (6,4,0) in site ENU; translation is relative to block
    array_abs = [6.0, 4.0, 0.0]
    add_frame(frames, "array_origin", "block_origin",
              [array_abs[0] - block_east / 2, array_abs[1] - block_north / 2, 0],
              [0, 0, 0], "array")

    # --- rows + panels ---
    for r in range(1, rows + 1):
        row_name = f"R-{r:02d}"
        row_y_rel = (r - 1) * pitch
        add_frame(frames, row_name, "array_origin", [0, row_y_rel, 0],
                  [0, 0, 0], "row")
        for j in range(1, ppr + 1):
            pnum = (r - 1) * ppr + j
            pname = f"P-{pnum:04d}"
            # panel origin = south-west corner of panel plane at mount height
            add_frame(frames, pname, row_name,
                      [(j - 1) * panel_l, 0, mount_h],
                      [tilt, 0, 0], "panel")

    # --- perimeter poles: 6 poles (4 corners + south/north midpoints) ---
    pole_h = float(spec["sensors"]["pole_height_m"])
    poles = [
        (0.0, 0.0),
        (block_east / 2, 0.0),
        (block_east, 0.0),
        (block_east, block_north),
        (block_east / 2, block_north),
        (0.0, block_north),
    ]
    cx, cy = block_east / 2, block_north / 2
    for idx, (px, py) in enumerate(poles, start=1):
        yaw = math.degrees(math.atan2(cy - py, cx - px))
        rpy = [0, 15, yaw]   # pitch 15 = look 15 deg below horizon
        add_frame(frames, f"TH-{idx:02d}", "site_enu", [px, py, pole_h], rpy, "thermal_camera")
        add_frame(frames, f"RGB-{idx:02d}", "site_enu", [px, py, pole_h], rpy, "rgb_camera")

    # --- fixed sensors ---
    add_frame(frames, "LIDAR-01", "site_enu",
              [block_east - 4, block_north / 2, 2.0], [0, 0, 0], "lidar")
    add_frame(frames, "RADAR-01", "site_enu",
              [block_east / 2, -1.0, 2.0], [0, 0, 90], "radar")
    add_frame(frames, "WX-01", "site_enu",
              [block_east - 2, block_north - 2, 3.0], [0, 0, 0], "weather")

    # --- assets / electrical frames ---
    add_frame(frames, "CB-01", "site_enu",
              [block_east - 4, block_north / 2, 0.0], [0, 0, 0], "combiner_box")
    add_frame(frames, "INV-01", "site_enu",
              [block_east + 5, block_north / 2, 0.0], [0, 0, 0], "inverter_station")
    add_frame(frames, "DS-01", "CB-01", [0.0, 0, 0.5], [0, 0, 0], "disconnect")
    add_frame(frames, "DS-02", "CB-01", [0.8, 0, 0.5], [0, 0, 0], "disconnect")
    add_frame(frames, "SIREN-01", "CB-01", [0, 0, 2.0], [0, 0, 0], "siren")
    add_frame(frames, "WL-01", "site_enu",
              [block_east / 2, 0, 2.0], [0, 0, 0], "warning_light")
    add_frame(frames, "WL-02", "site_enu",
              [block_east - 4, block_north / 2, 2.0], [0, 0, 0], "warning_light")
    add_frame(frames, "GATE-01", "site_enu",
              [block_east / 2, 0, 0], [0, 0, 0], "gate")

    # --- robots ---
    add_frame(frames, "RV-01", "site_enu", [-3.0, 3.0, 0.0],
              [0, 0, 0], "rover_base_link")
    add_frame(frames, "DR-01", "site_enu",
              [block_east + 3, block_north + 2, 0.0], [0, 0, 0], "drone_base_link")

    # 5) Validate frame tree ---
    by_name = {}
    for f in frames:
        if f["name"] in by_name:
            raise SystemExit(f"❌ duplicate frame: {f['name']}")
        by_name[f["name"]] = f

    # every parent must exist
    for f in frames:
        if f["parent"] is not None and f["parent"] not in by_name:
            raise SystemExit(f"❌ frame {f['name']} has missing parent {f['parent']}")

    # detect cycles
    for f in frames:
        seen = set()
        cur = f["name"]
        while cur is not None:
            if cur in seen:
                raise SystemExit(f"❌ cycle detected at {cur}")
            seen.add(cur)
            cur = by_name[cur]["parent"]

    # required IDs all present
    required = {"wgs84", "site_enu", "block_origin", "array_origin"}
    required |= {f"R-{i:02d}" for i in range(1, rows + 1)}
    required |= {f"P-{i:04d}" for i in range(1, int(arr["panel_count"]) + 1)}
    for key in ("thermal", "rgb", "lidar", "radar", "weather"):
        required |= set(spec["sensors"][key])
    required |= set(spec["assets"].keys())
    required |= {spec["robots"]["rover"]["id"], spec["robots"]["drone"]["id"]}
    required |= {"GATE-01"}

    missing = required - set(by_name.keys())
    if missing:
        raise SystemExit(f"❌ missing required frames: {sorted(missing)}")

    # 6) Write config/frames.yaml
    doc = {
        "site_id": spec["site_id"],
        "spec_version": spec["version"],
        "spec_hash": lock["hash"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "units": "m, deg",
        "datum": "WGS84",
        "geodetic_origin": spec["origin_enu"],
        "axes": spec["axes"],
        "handedness": spec["handedness"],
        "rotation_convention": "R = Rz(yaw)*Ry(pitch)*Rx(roll) in site ENU; "
                               "panel tilt = +25 deg about x(East); "
                               "camera pitch 15 = 15 deg below horizon",
        "block_extent_m": {"north": block_north, "east": block_east},
        "frame_count": len(frames),
        "frames": frames,
    }
    with open(FRAMES_PATH, "w") as f:
        yaml.safe_dump(doc, f, sort_keys=False, default_flow_style=False)
    print(f"✔ wrote {FRAMES_PATH} ({len(frames)} frames)")

    # 7) Append build event to history
    with open(HISTORY_PATH, "a") as f:
        f.write(json.dumps({
            "event": "frames_built",
            "spec_hash": lock["hash"],
            "frame_count": len(frames),
            "at": datetime.now(timezone.utc).isoformat(),
        }) + "\n")

    # 8) Print a few sample transforms to eyeball
    print("\n── sample frame poses ──")
    for name in ["site_enu", "block_origin", "array_origin", "R-01", "P-0001",
                 "P-0020", "P-0021", "P-0040", "TH-01", "RV-01"]:
        fr = by_name[name]
        print(f"  {name:12s} parent={fr['parent']!s:12s} "
              f"t={fr['translation_m']} rpy={fr['rotation_rpy_deg']}")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()