#!/usr/bin/env python3
# ============================================================
# VALIDATE + LOCK THE SITE SPEC
# Purpose: read site_spec.yaml, check its numbers make sense,
# compute a unique fingerprint (hash), write it back, and lock
# the file so downstream steps build from an exact snapshot.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> reads/writes YAML files
# hashlib  -> computes SHA-256 fingerprint
# json     -> converts a python dict to a stable string so the
#             hash is the same no matter how YAML is formatted
# sys      -> exit codes
# pathlib  -> simple file path handling
import yaml, hashlib, json, sys
from pathlib import Path

# --- PATHS --------------------------------------------------
# Where the spec lives and where we write the hash back.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SPEC_PATH = ROOT / "config/site_spec.yaml"

# --- REQUIRED TOP-LEVEL KEYS --------------------------------
# If any of these are missing, the spec is incomplete and we
# refuse to lock it.
REQUIRED_KEYS = [
    "site_id", "site_name", "site_type", "version",
    "units", "datum", "axes",
    "terrain", "block", "array", "strings", "assets",
    "zones", "sensors", "robots", "anchors",
    "naming", "versioning",
]

# --- FUNCTION: load the YAML --------------------------------
# Opens the file, reads YAML into a python dict, returns it.
def load_spec(path):
    with open(path, "r") as f:
        return yaml.safe_load(f)

# --- FUNCTION: check required keys exist --------------------
# Loops through REQUIRED_KEYS and errors if any is missing.
def check_required(spec):
    missing = [k for k in REQUIRED_KEYS if k not in spec]
    if missing:
        raise SystemExit(f"❌ Missing required keys: {missing}")

# --- FUNCTION: check the numbers match each other -----------
# These are internal consistency checks — the kind of mistake
# a human typo would create. If a count says one thing and the
# layout says another, we stop before locking.
def check_consistency(spec):

    # Panel math: rows × panels_per_row should equal panel_count
    arr = spec["array"]
    if arr["rows"] * arr["panels_per_row"] != arr["panel_count"]:
        raise SystemExit("❌ array: rows × panels_per_row ≠ panel_count")

    # String math: count × panels_per_string should equal panel_count
    s = spec["strings"]
    if s["count"] * s["panels_per_string"] != arr["panel_count"]:
        raise SystemExit("❌ strings: count × panels_per_string ≠ panel_count")

    # Each declared string must exist as S-01, S-02, …
    for i in range(1, s["count"] + 1):
        if f"S-{i:02d}" not in s:
            raise SystemExit(f"❌ strings: S-{i:02d} not defined")

    # Each string's panel range must not overlap
    # (quick check: S-01 ends at 20, S-02 starts at 21)
    ranges = []
    for i in range(1, s["count"] + 1):
        panels = s[f"S-{i:02d}"]["panels"]
        start = int(panels[0].split("-")[1])
        end = int(panels[1].split("-")[1])
        ranges.append((start, end))
    ranges.sort()
    for a, b in zip(ranges, ranges[1:]):
        if a[1] >= b[0]:
            raise SystemExit(f"❌ strings: panel ranges overlap between {a} and {b}")

# --- FUNCTION: compute the fingerprint ----------------------
# Converts the spec to a stable string (sorted keys, no spaces),
# then SHA-256 it. Same spec → same hash, no matter how it's
# formatted. We exclude the versioning block itself so writing
# the hash back doesn't change the hash it depends on.
def compute_hash(spec):
    stable_copy = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable_copy, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- MAIN ---------------------------------------------------
def main():
    # 1) load
    spec = load_spec(SPEC_PATH)
    print(f"✔ loaded {SPEC_PATH}")

    # 2) check structure
    check_required(spec)
    print("✔ required keys present")

    # 3) check numbers
    check_consistency(spec)
    print("✔ internal consistency checks passed")

    # 4) fingerprint
    h = compute_hash(spec)
    print(f"✔ spec_hash = {h}")

    # 5) write hash + lock back into the file
    spec["versioning"]["spec_hash"] = h
    spec["versioning"]["publish_state"] = "locked"
    spec["status"] = "locked"

    # Write YAML back (default_flow_style=False keeps it readable)
    with open(SPEC_PATH, "w") as f:
        yaml.safe_dump(spec, f, sort_keys=False, default_flow_style=False)

    print(f"✔ locked: status → locked, publish_state → locked, spec_hash written back")

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()