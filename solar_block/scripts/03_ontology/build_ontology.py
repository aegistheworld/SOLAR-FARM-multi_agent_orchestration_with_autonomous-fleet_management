#!/usr/bin/env python3
# ============================================================
# BUILD ONTOLOGY — generate config/ontology.yaml from the
# locked site spec, panel registry, and frames.
# Defines:
#   1) Semantic classes (infrastructure, environmental, threats)
#   2) Zone definitions linked to spec zones
#   3) Fault / state / severity / action vocabularies
#   4) Relationships (knowledge graph edges) across real assets
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read spec/registry/frames, write ontology.yaml
# json     -> read lock, verify hash, log history
# hashlib  -> recompute spec hash
# sys      -> exit codes
# pathlib  -> project-root-relative paths
# datetime -> timestamps
import yaml, json, hashlib, sys
from pathlib import Path
from datetime import datetime, timezone

# --- PATHS --------------------------------------------------
# ROOT = project root (one level above scripts/).
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SPEC_PATH     = ROOT / "config/site_spec.yaml"
LOCK_PATH     = ROOT / "config/site_spec.lock"
REGISTRY_PATH = ROOT / "config/panel_registry.yaml"
FRAMES_PATH   = ROOT / "config/frames.yaml"
ONTOLOGY_PATH = ROOT / "config/ontology.yaml"
HISTORY_PATH  = ROOT / "config/spec_history.jsonl"

# --- HASH FUNCTION (must match lock_spec.py) ----------------
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- VERIFY LOCK BEFORE BUILDING ----------------------------
def verify_inputs(spec):
    for p in (LOCK_PATH, REGISTRY_PATH, FRAMES_PATH):
        if not p.exists():
            raise SystemExit(f"❌ missing upstream file: {p} — run prior build scripts first")

    lock = json.load(open(LOCK_PATH))
    h = compute_hash(spec)
    if h != lock["hash"]:
        raise SystemExit(f"❌ DRIFT: spec hash {h[:12]}… ≠ lock {lock['hash'][:12]}…")

    reg = yaml.safe_load(open(REGISTRY_PATH))
    fr  = yaml.safe_load(open(FRAMES_PATH))
    if reg.get("spec_hash") != lock["hash"]:
        raise SystemExit("❌ panel_registry.yaml does not match lock")
    if fr.get("spec_hash") != lock["hash"]:
        raise SystemExit("❌ frames.yaml does not match lock")

    print(f"✔ lock + registry + frames verified ({lock['hash'][:12]}…)")
    return lock, reg, fr

# --- STEP 1: CLASS DEFINITIONS ------------------------------
# Defines the vocabulary of every object type the twin knows.
# Split into 3 groups:
#   - infrastructure / fixed assets
#   - mobile robots
#   - dynamic / threat / environmental entities
def build_classes(spec):
    return {
        # Fixed infrastructure classes
        "infrastructure": {
            "panel": {
                "description": "Photovoltaic module mounted on a row",
                "states": ["unknown", "normal", "hotspot", "dust", "shadow", "defect", "shutdown", "maintenance"],
                "attributes": ["panel_id", "row", "string", "combiner", "disconnect", "inverter", "frame_anchor"],
            },
            "row": {
                "description": "East-West line of 5 panels at fixed pitch",
                "attributes": ["row_id", "pitch_m", "tilt_deg", "azimuth_deg"],
            },
            "string": {
                "description": "Electrical chain of 20 panels feeding one disconnect",
                "states": ["normal", "fault", "shutdown"],
                "attributes": ["string_id", "panels", "disconnect", "combiner"],
            },
            "combiner_box": {
                "description": "Junction box where strings meet DC bus",
                "attributes": ["asset_id", "location"],
            },
            "inverter_station": {
                "description": "Converts DC string power to AC export",
                "states": ["normal", "derated", "fault", "offline"],
                "attributes": ["asset_id", "location", "telemetry_stream"],
            },
            "disconnect": {
                "description": "Physical breaker isolating one string at combiner",
                "states": ["closed", "open", "fault", "unknown"],
                "attributes": ["asset_id", "string", "location"],
            },
            "fence": {
                "description": "Perimeter enclosure (chain-link, 2.4 m)",
                "attributes": ["height_m", "corners", "midpoints"],
            },
            "gate": {
                "description": "South vehicle access gate",
                "states": ["closed", "open", "forced"],
                "attributes": ["gate_id", "side", "width_m"],
            },
            "siren": {
                "description": "Audible warning device at combiner area",
                "states": ["off", "on"],
            },
            "warning_light": {
                "description": "Visual warning beacon at gate/combiner",
                "states": ["off", "on"],
            },
            "weather_station": {
                "description": "Site irradiance, temp, wind, dust sensor",
                "attributes": ["asset_id"],
            },
            "sensor_thermal": {
                "description": "Pole-mounted radiometric thermal camera",
                "states": ["online", "degraded", "offline"],
                "attributes": ["sensor_id", "pole_height_m", "pose"],
            },
            "sensor_rgb": {
                "description": "Pole-mounted visible-spectrum camera",
                "states": ["online", "degraded", "offline"],
                "attributes": ["sensor_id", "pole_height_m", "pose"],
            },
            "sensor_lidar": {
                "description": "Static 3D LiDAR at combiner zone",
                "states": ["online", "degraded", "offline"],
            },
            "sensor_radar": {
                "description": "Static perimeter radar at gate",
                "states": ["online", "degraded", "offline"],
            },
        },

        # Mobile robots
        "mobile_robots": {
            "rover": {
                "description": "Ground UGV with brush + arm for dust cleaning and disconnect trips",
                "states": ["idle", "docked", "charging", "navigating", "confirming", "brushing", "tripping", "fault"],
                "attributes": ["robot_id", "dock", "max_speed_mps", "payload"],
            },
            "drone": {
                "description": "Aerial drone-in-a-box for close-up thermal confirmation",
                "states": ["idle", "docked", "charging", "takeoff", "flying", "confirming", "returning", "fault"],
                "attributes": ["robot_id", "dock", "agl_m", "max_speed_mps"],
            },
        },

        # Dynamic / threat / environmental entities
        "dynamic_entities": {
            "person": {
                "description": "Unauthorized or authorized human detected in site",
                "attributes": ["track_id", "velocity", "carried_object", "zone"],
            },
            "vehicle": {
                "description": "Ground vehicle approaching or inside block",
                "attributes": ["track_id", "velocity", "plate", "zone"],
            },
            "animal": {
                "description": "Stray animal / bird inside perimeter",
            },
            "dust": {
                "description": "Dust/soiling layer on panel causing elevated temp without cell defect",
                "fault_class": True,
            },
            "shadow": {
                "description": "Temporary shadow (cloud/object) causing temp difference — not a fault",
                "fault_class": True,
            },
            "hotspot": {
                "description": "Localized elevated thermal signature on panel",
                "fault_class": True,
            },
            "cell_defect": {
                "description": "Confirmed physical PV cell/module defect",
                "fault_class": True,
            },
            "smoke": {
                "description": "Smoke or thermal plume indicating early fire",
                "fault_class": True,
            },
            "fire": {
                "description": "Active fire hazard",
                "fault_class": True,
            },
        },
    }

# --- STEP 2: ZONES ------------------------------------------
# Pull the 7 zone names from the spec and attach semantic
# rules (which actors are allowed inside, purpose).
def build_zones(spec):
    z = spec["zones"]
    return {
        "zone_block": {
            "source": z["zone_block"],
            "purpose": "Entire solar block footprint inside perimeter fence",
            "allowed_actors": ["rover", "drone", "authorized_person", "vehicle_at_gate"],
        },
        "zone_array": {
            "source": z["zone_array"],
            "purpose": "Region containing the 8 panel rows",
            "allowed_actors": ["drone", "rover_in_aisles", "authorized_person"],
        },
        "zone_restricted": {
            "source": z["zone_restricted"],
            "purpose": "Combiner box + inverter footprint — unauthorized entry forbidden",
            "allowed_actors": ["authorized_person", "rover_for_disconnect"],
        },
        "zone_no_fly": {
            "source": z["zone_no_fly"],
            "purpose": "10 m buffer around electrical gear — drone flight prohibited",
            "allowed_actors": [],
        },
        "zone_rover_keepout": {
            "source": z["zone_rover_keepout"],
            "purpose": "Panel rows footprint — rover drives aisles only, not panel beds",
            "allowed_actors": [],
        },
        "zone_drone_corridor": {
            "source": z["zone_drone_corridor"],
            "purpose": "Allowed drone flight altitude band",
            "allowed_actors": ["drone"],
        },
        "zone_gate": {
            "source": z["zone_gate"],
            "purpose": "South vehicle gate approach",
            "allowed_actors": ["vehicle", "person", "rover"],
        },
    }

# --- STEP 3: FAULT / EVENT / ACTION VOCABULARIES ------------
# Shared controlled vocabularies used by VLM_classifier,
# event_generator, world model, and agent tools.
def build_vocabularies():
    return {
        "fault_classes": ["hotspot", "dust", "shadow", "cell_defect", "smoke", "fire", "unknown"],
        "severity_levels": ["info", "low", "medium", "high", "critical"],
        "verification_status": ["suspected", "confirmed", "cleared", "resolved"],
        "entity_states": {
            "panel": ["unknown", "normal", "hotspot", "dust", "shadow", "defect", "shutdown", "maintenance"],
            "disconnect": ["closed", "open", "fault", "unknown"],
            "inverter": ["normal", "derated", "fault", "offline"],
            "robot": ["idle", "docked", "charging", "navigating", "confirming", "brushing", "tripping", "fault"],
        },
        "autonomy_levels": {
            "L0": "notify_only",
            "L1": "recommend_human_confirm",
            "L2": "supervised_auto_with_audit",
            "L3": "autonomous_with_audit",
        },
        "actions": {
            "non_robot": [
                "open_work_order",
                "schedule_cleaning_crew",
                "flag_string_shutdown",
                "update_panel_record",
                "notify_human",
                "log_evidence",
            ],
            "robot": [
                "rover_drive_to_panel",
                "rover_closeup_confirm",
                "rover_brush_dust",
                "rover_rescan",
                "rover_drive_to_combiner",
                "rover_trip_disconnect",
                "drone_closeup_thermal",
                "trigger_siren",
                "record_video_evidence",
            ],
        },
    }

# --- STEP 4: RELATIONSHIPS (KNOWLEDGE GRAPH EDGES) ----------
# Generates concrete instance-level triples (subject, predicate, object)
# for every real asset, panel, row, string, zone, sensor, and robot.
def build_relationships(spec, registry, frames_doc):
    rels = []

    # helper to append a relationship cleanly
    def rel(s, p, o):
        rels.append({"subject": s, "predicate": p, "object": o})

    # 1) Panel -> Row -> Array -> Block hierarchy
    for panel in registry["panels"]:
        pid = panel["panel_id"]
        rel(pid, "part_of_row", panel["row"])
        rel(pid, "belongs_to_string", panel["string"])
        rel(pid, "wired_to_combiner", panel["combiner"])
        rel(pid, "protected_by_disconnect", panel["disconnect"])
        rel(pid, "feeds_inverter", panel["inverter"])
        rel(pid, "has_frame", pid)  # frame name matches panel_id

    # 2) String -> Combiner / Disconnect / Inverter
    for i in range(1, int(spec["strings"]["count"]) + 1):
        sid = f"S-{i:02d}"
        sconf = spec["strings"][sid]
        ds = None
        for asset_id, asset in spec["assets"].items():
            if asset.get("type") == "disconnect" and asset.get("string") == sid:
                ds = asset_id
        rel(sid, "contains_panels", f"{sconf['panels'][0]}..{sconf['panels'][1]}")
        rel(sid, "wired_to_combiner", "CB-01")
        if ds:
            rel(sid, "isolated_by", ds)
        rel(sid, "feeds_inverter", "INV-01")

    # 3) Electrical chain assets
    rel("CB-01", "feeds_inverter", "INV-01")
    rel("DS-01", "located_at", "CB-01")
    rel("DS-02", "located_at", "CB-01")
    rel("SIREN-01", "located_at", "CB-01")
    rel("INV-01", "exports_to", "grid_off_block")

    # 4) Zone containment & constraints
    rel("zone_array", "inside", "zone_block")
    rel("zone_restricted", "inside", "zone_block")
    rel("zone_gate", "inside", "zone_block")
    rel("zone_no_fly", "protects", "INV-01")
    rel("zone_no_fly", "protects", "CB-01")
    rel("zone_rover_keepout", "restricts", "RV-01")
    rel("zone_drone_corridor", "governs", "DR-01")

    # 5) Sensors observe zones/assets
    for s in spec["sensors"]["thermal"]:
        rel(s, "observes", "zone_array")
    for s in spec["sensors"]["rgb"]:
        rel(s, "observes", "zone_array")
    rel("LIDAR-01", "observes", "zone_restricted")
    rel("RADAR-01", "observes", "zone_gate")
    rel("WX-01", "measures", "site_environment")
    rel("INV-01", "emits_telemetry", "inverter_telemetry")

    # 6) Robots & docks / operating zones
    rel("RV-01", "docked_at", "rover_dock_south_west")
    rel("RV-01", "operates_in", "zone_block")
    rel("RV-01", "uses_aisles", "array_aisles")
    rel("RV-01", "can_act_on", "DS-01")
    rel("RV-01", "can_act_on", "DS-02")
    rel("DR-01", "docked_at", "drone_dock_north_east")
    rel("DR-01", "operates_in", "zone_drone_corridor")
    rel("DR-01", "cannot_enter", "zone_no_fly")

    # 7) Verify every referenced frame actually exists
    frame_names = {f["name"] for f in frames_doc["frames"]}
    missing_frames = set()
    for r in rels:
        if r["predicate"] == "has_frame" and r["object"] not in frame_names:
            missing_frames.add(r["object"])
    if missing_frames:
        raise SystemExit(f"❌ relationships reference missing frames: {sorted(missing_frames)[:5]}")

    return rels

# --- MAIN ---------------------------------------------------
def main():
    # 1) Load + verify upstream lock/spec/registry/frames
    spec = yaml.safe_load(open(SPEC_PATH))
    lock, registry, frames_doc = verify_inputs(spec)

    # 2) Build ontology sections
    classes     = build_classes(spec)
    zones       = build_zones(spec)
    vocab       = build_vocabularies()
    relationships = build_relationships(spec, registry, frames_doc)

    # 3) Collect concrete instances summary (IDs known to twin)
    instances = {
        "panels": [p["panel_id"] for p in registry["panels"]],
        "rows": [f"R-{i:02d}" for i in range(1, int(spec["array"]["rows"]) + 1)],
        "strings": [f"S-{i:02d}" for i in range(1, int(spec["strings"]["count"]) + 1)],
        "assets": sorted(spec["assets"].keys()) + [spec["block"]["gate"]["id"]],
        "sensors": {
            "thermal": spec["sensors"]["thermal"],
            "rgb": spec["sensors"]["rgb"],
            "lidar": spec["sensors"]["lidar"],
            "radar": spec["sensors"]["radar"],
            "weather": spec["sensors"]["weather"],
        },
        "robots": [spec["robots"]["rover"]["id"], spec["robots"]["drone"]["id"]],
        "zones": sorted(spec["zones"].keys()),
    }

    # 4) Assemble final ontology document
    doc = {
        "site_id": spec["site_id"],
        "spec_version": spec["version"],
        "spec_hash": lock["hash"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "ontology_version": "v0.1",
        "classes": classes,
        "zones": zones,
        "vocabularies": vocab,
        "instances": instances,
        "relationship_count": len(relationships),
        "relationships": relationships,
    }

    # 5) Write config/ontology.yaml
    with open(ONTOLOGY_PATH, "w") as f:
        yaml.safe_dump(doc, f, sort_keys=False, default_flow_style=False)
    print(f"✔ wrote {ONTOLOGY_PATH}")

    # 6) Log build event to history
    with open(HISTORY_PATH, "a") as f:
        f.write(json.dumps({
            "event": "ontology_built",
            "spec_hash": lock["hash"],
            "relationship_count": len(relationships),
            "zone_count": len(zones),
            "at": datetime.now(timezone.utc).isoformat(),
        }) + "\n")
    print("✔ logged to history")

    # 7) Print concise summary + sample edges
    print(f"✔ classes: {sum(len(v) for v in classes.values())} "
          f"({len(classes['infrastructure'])} infra, "
          f"{len(classes['mobile_robots'])} robots, "
          f"{len(classes['dynamic_entities'])} dynamic/threat)")
    print(f"✔ zones: {len(zones)}")
    print(f"✔ relationships: {len(relationships)}")
    print("\n── sample knowledge-graph edges ──")
    for r in relationships[:10]:
        print(f"  ({r['subject']}) --[{r['predicate']}]--> ({r['object']})")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()