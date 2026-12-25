#!/usr/bin/env python3
# ============================================================
# VERIFY LOCK — a tiny CI gate.
# Every downstream build (USD, tf2, panel registry, robot)
# runs this BEFORE building. Exit 0 = spec matches lock,
# exit 2 = drift, exit 1 = missing files.
# ============================================================

import json, yaml, hashlib, sys
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"
SPEC_PATH = ROOT / "config/site_spec.yaml"
LOCK_PATH = ROOT / "config/site_spec.lock"

# Same hashing function as lock_spec.py — must stay identical,
# otherwise verify and lock will disagree. (Duplicated on purpose
# to keep verify.py zero-dependency on the lock script.)
def compute_hash(spec):
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

def main():
    # Both files must exist
    if not SPEC_PATH.exists() or not LOCK_PATH.exists():
        print("❌ spec or lock file missing")
        sys.exit(1)

    spec = yaml.safe_load(open(SPEC_PATH))
    lock = json.load(open(LOCK_PATH))
    h = compute_hash(spec)

    # Match? → all good
    if h == lock["hash"]:
        print(f"✔ lock verified: version={lock['version']} hash={h[:12]}…")
        sys.exit(0)

    # Mismatch? → drift, fail loudly
    print(f"❌ DRIFT: spec changed since lock was taken")
    print(f"   lock  : {lock['hash']}")
    print(f"   spec  : {h}")
    sys.exit(2)

if __name__ == "__main__":
    main()