#!/usr/bin/env python3
# ============================================================
# LOCK THE SITE SPEC — production version
# Reads site_spec.yaml, checks it, computes a SHA-256 hash,
# and stores that hash in a SEPARATE lock file. Never rewrites
# the YAML (so your comments stay). Detects drift automatically.
# ============================================================

# --- IMPORTS ------------------------------------------------
# yaml     -> read the site spec
# hashlib  -> compute SHA-256 fingerprint
# json     -> stable string for hashing + write lock/history
# sys      -> exit codes for CI
# pathlib  -> file paths
# argparse -> --check / --relock flags
# datetime -> timestamps for history
import yaml, hashlib, json, sys, argparse
from pathlib import Path
from datetime import datetime, timezone

# --- PATHS --------------------------------------------------
# Where everything lives. Config folder holds the spec,
# lock file, and history log.
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SPEC_PATH    = ROOT / "config/site_spec.yaml"   # the source of truth (never rewritten)
LOCK_PATH    = ROOT / "config/site_spec.lock"   # current hash + version
HISTORY_PATH = ROOT / "config/spec_history.jsonl"  # one JSON line per accepted change

# --- REQUIRED TOP-LEVEL KEYS --------------------------------
# If any is missing, we refuse to lock.
REQUIRED_KEYS = [
    "site_id", "site_name", "site_type", "version",
    "units", "datum", "axes",
    "terrain", "block", "array", "strings", "assets",
    "zones", "sensors", "robots", "anchors",
    "naming", "versioning",
]

# --- LOAD THE YAML ------------------------------------------
# Read the site spec into a python dict.
def load_spec():
    with open(SPEC_PATH, "r") as f:
        return yaml.safe_load(f)

# --- CHECK STRUCTURE ----------------------------------------
# Every required key must exist, otherwise the spec is incomplete.
def check_required(spec):
    missing = [k for k in REQUIRED_KEYS if k not in spec]
    if missing:
        raise SystemExit(f"❌ missing required keys: {missing}")

# --- CHECK CONSISTENCY --------------------------------------
# These catch typo bugs that would silently break the world.
def check_consistency(spec):
    arr = spec["array"]

    # panels = rows × panels_per_row
    if arr["rows"] * arr["panels_per_row"] != arr["panel_count"]:
        raise SystemExit("❌ array: rows × panels_per_row ≠ panel_count")

    # panels = strings × panels_per_string
    s = spec["strings"]
    if s["count"] * s["panels_per_string"] != arr["panel_count"]:
        raise SystemExit("❌ strings: count × panels_per_string ≠ panel_count")

    # each string S-01..S-0N must exist
    for i in range(1, s["count"] + 1):
        if f"S-{i:02d}" not in s:
            raise SystemExit(f"❌ strings: S-{i:02d} not defined")

    # string panel ranges must not overlap
    ranges = []
    for i in range(1, s["count"] + 1):
        p = s[f"S-{i:02d}"]["panels"]
        start = int(p[0].split("-")[1])
        end   = int(p[1].split("-")[1])
        ranges.append((start, end))
    ranges.sort()
    for a, b in zip(ranges, ranges[1:]):
        if a[1] >= b[0]:
            raise SystemExit(f"❌ strings: overlap between {a} and {b}")

# --- COMPUTE THE FINGERPRINT --------------------------------
# Same content → same hash, always. We exclude `versioning`
# so writing the hash back does NOT change the hash.
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

# --- READ EXISTING LOCK (if any) ----------------------------
# Returns the lock dict, or None if no lock exists yet.
def read_lock():
    if not LOCK_PATH.exists():
        return None
    with open(LOCK_PATH, "r") as f:
        return json.load(f)

# --- WRITE THE LOCK FILE ------------------------------------
# Saves {site_id, version, hash, locked_at} as JSON.
def write_lock(spec, h):
    lock = {
        "site_id":   spec["site_id"],
        "version":   spec["version"],
        "hash":      h,
        "locked_at": datetime.now(timezone.utc).isoformat(),
    }
    with open(LOCK_PATH, "w") as f:
        json.dump(lock, f, indent=2)
    return lock

# --- APPEND TO HISTORY --------------------------------------
# One JSON line per accepted change — a full audit trail.
def append_history(entry):
    with open(HISTORY_PATH, "a") as f:
        f.write(json.dumps(entry) + "\n")

# --- MAIN ---------------------------------------------------
def main():
    # Parse CLI flags
    ap = argparse.ArgumentParser()
    ap.add_argument("--check",  action="store_true", help="validate + verify only, no writes")
    ap.add_argument("--relock", action="store_true", help="accept a changed spec, bump version")
    args = ap.parse_args()

    # 1) Load + validate
    spec = load_spec()
    check_required(spec)
    check_consistency(spec)
    h = compute_hash(spec)

    # 2) Read current lock (if any)
    current = read_lock()

    # 3) Decide what mode we're in
    # CASE A: no lock yet → first lock
    if current is None:
        if args.check:
            print(f"ℹ️  no lock yet. would lock hash = {h}")
            return
        lock = write_lock(spec, h)
        append_history({"event": "initial_lock", "hash": h, "version": spec["version"],
                        "at": lock["locked_at"]})
        print(f"✔ locked (initial): version={spec['version']} hash={h}")
        return

    # CASE B: locked and hash matches → all good
    if current["hash"] == h:
        print(f"✔ verified: hash matches lock ({h[:12]}…)")
        return

    # CASE C: locked but hash differs → DRIFT
    # If --check, just report. If --relock, accept the new world.
    if not args.relock:
        print("❌ DRIFT DETECTED — spec changed after lock.")
        print(f"   stored hash : {current['hash']}")
        print(f"   current hash: {h}")
        print("   → run with --relock to accept the new version")
        sys.exit(2)

    # CASE C + --relock: bump version, write new lock, log the change
    old_version = current["version"]
    new_version = spec["version"] if spec["version"] != old_version else _bump(spec["version"])
    spec["version"] = new_version
    lock = write_lock(spec, h)
    append_history({
        "event": "relock",
        "from_version": old_version,
        "to_version": new_version,
        "from_hash": current["hash"],
        "to_hash": h,
        "at": lock["locked_at"],
    })
    print(f"✔ relocked: {old_version} → {new_version} hash={h}")

# --- VERSION BUMP HELPER ------------------------------------
# v0.1 → v0.2
def _bump(v):
    parts = v.lstrip("v").split(".")
    parts[-1] = str(int(parts[-1]) + 1)
    return "v" + ".".join(parts)

# --- ENTRY POINT --------------------------------------------
if __name__ == "__main__":
    main()