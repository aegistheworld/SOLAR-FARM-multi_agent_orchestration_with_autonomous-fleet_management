#!/usr/bin/env python3
"""
build_twin_manifest.py

Micro-step 7 — Twin versioning (build).

What this does:
  1. verifies the spec lock (the lock is the only truth)
  2. hashes every generated twin artifact (frames, ontology, panel registry,
     panel baselines, USD, MuJoCo, tf2 tree, tf2 transforms jsonl)
  3. compares those hashes with the previous twin manifest
       - nothing changed  -> exits, no version bump, nothing written
       - something changed (or first run) -> bumps the twin version, writes
         twin/twin_manifest.json, saves a frozen snapshot in twin/manifests/,
         and appends one audit line to twin/twin_history.jsonl

Run:
  pixi run python3 scripts/build_twin_manifest.py
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

# --------------------------------------------------------------------------
# paths (always room to run from anywhere) — project root is the parent of
# the scripts folder
# --------------------------------------------------------------------------
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())

SPEC = ROOT / "config" / "site_spec.yaml"   # the locked spec = the only truth
LOCK = ROOT / "config" / "site_spec.lock"   # hash + version recorded at lock time

# The complete set of generated twin artifacts that make up one twin version.
# Order is fixed so manifests diff cleanly.
ARTIFACTS = [
    "config/frames.yaml",
    "config/ontology.yaml",
    "config/panel_registry.yaml",
    "config/panel_baselines.json",
    "assets/solar_block.usda",
    "assets/solar_block.xml",
    "twin/tf2_tree.json",
    "twin/tf2_transforms.jsonl",
]

MANIFEST = ROOT / "twin" / "twin_manifest.json"      # current version record
HISTORY = ROOT / "twin" / "twin_history.jsonl"       # append-only audit log
SNAPSHOTS = ROOT / "twin" / "manifests"             # frozen copy per version


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def sha256_bytes(data: bytes) -> str:
    """Return the sha256 hex digest of some raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Return the sha256 hex digest of a file on disk."""
    return sha256_bytes(path.read_bytes())


def now_iso() -> str:
    """Current UTC time in ISO-8601 (same style used by the other artifacts)."""
    return datetime.now(timezone.utc).isoformat()


def load_json(path: Path) -> dict[str, Any] | None:
    """Read a JSON file, or return None when it does not exist yet."""
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def load_lock() -> dict[str, Any]:
    """Read the lock file (JSON written by lock_spec.py)."""
    return json.loads(LOCK.read_text(encoding="utf-8"))


def bump_version(version: str) -> str:
    """Bump the number after the dot: v0.1 -> v0.2, v0.9 -> v0.10."""
    parts = str(version).lstrip("v").split(".")
    parts[-1] = str(int(parts[-1]) + 1)
    return "v" + ".".join(parts)


# --------------------------------------------------------------------------
# spec fingerprint — byte-for-byte the same rule as lock_spec.py:
# canonical JSON with the `versioning` block left out.
# --------------------------------------------------------------------------
def compute_spec_hash(spec: dict[str, Any]) -> str:
    """Same fingerprint as lock_spec.py (canonical JSON, minus `versioning`)."""
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# lock check
# --------------------------------------------------------------------------
def verify_lock() -> tuple[dict[str, Any], dict[str, Any], str]:
    """Check the spec file against the lock. Returns (lock, spec, spec_hash)."""
    if not SPEC.exists():
        raise SystemExit(f"FATAL: missing spec file: {SPEC}")
    if not LOCK.exists():
        raise SystemExit(f"FATAL: missing lock file: {LOCK} — lock the spec first")

    lock = load_lock()
    spec = yaml.safe_load(SPEC.read_text(encoding="utf-8"))

    # compute the fingerprint the same way lock_spec.py does
    actual_hash = compute_spec_hash(spec)
    locked_hash = lock.get("hash")
    if locked_hash != actual_hash:
        raise SystemExit(
            "FATAL: spec/lock mismatch — the spec changed after it was locked.\n"
            f"  lock says : {locked_hash}\n"
            f"  file hash : {actual_hash}\n"
            "  Re-lock the spec before building the twin manifest."
        )
    return lock, spec, actual_hash


# --------------------------------------------------------------------------
# artifact hashing + diff
# --------------------------------------------------------------------------
def hash_artifacts() -> list[dict[str, Any]]:
    """Hash every twin artifact in the fixed list; fail if any is missing."""
    out: list[dict[str, Any]] = []
    for rel in ARTIFACTS:
        path = ROOT / rel
        if not path.exists():
            raise SystemExit(f"FATAL: missing twin artifact: {rel}")
        out.append({
            "path": rel,
            "sha256": sha256_file(path),
            "size_bytes": path.stat().st_size,
        })
    return out


def diff_artifacts(
    old: list[dict[str, Any]] | None,
    new: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """Return added / removed / changed artifact paths compared to the old list."""
    old_map = {a["path"]: a["sha256"] for a in (old or [])}
    new_map = {a["path"]: a["sha256"] for a in new}
    return {
        "added": sorted(set(new_map) - set(old_map)),
        "removed": sorted(set(old_map) - set(new_map)),
        "changed": sorted(p for p in set(old_map) & set(new_map) if old_map[p] != new_map[p]),
    }


# --------------------------------------------------------------------------
# main build
# --------------------------------------------------------------------------
def main() -> None:
    # 1) lock check first — nothing is built from an unlocked spec
    lock, spec, spec_hash = verify_lock()

    site_id = spec.get("site_id") or lock.get("site_id")
    if not site_id:
        raise SystemExit("FATAL: no site_id found in the locked spec")
    spec_version = spec.get("version") or lock.get("version")

    # 2) hash the current artifacts and diff them against the previous manifest
    previous = load_json(MANIFEST)
    artifacts = hash_artifacts()
    changes = diff_artifacts(previous["artifacts"] if previous else None, artifacts)
    spec_changed = (previous or {}).get("spec_hash") != spec_hash

    # 3) no change at all -> no-op (no bump, nothing written)
    if previous is not None and not spec_changed and not any(changes.values()):
        print(f"twin unchanged — still {previous['twin_version']} (spec {spec_version}). Nothing written.")
        return

    # 4) decide the twin version: first build = v0.1, later = bumped previous
    previous_version = previous["twin_version"] if previous else None
    twin_version = "v0.1" if previous_version is None else bump_version(previous_version)

    # 5) the manifest: what this twin version is, and what it was built from
    manifest: dict[str, Any] = {
        "manifest_version": "1.0",
        "site_id": site_id,
        "twin_version": twin_version,
        "previous_twin_version": previous_version,
        "spec_version": spec_version,
        "spec_hash": spec_hash,
        "generated_at": now_iso(),
        "artifact_count": len(artifacts),
        "artifacts": artifacts,
    }

    # 6) write the current manifest + a frozen snapshot for this version
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOTS.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, indent=2) + "\n"
    MANIFEST.write_text(text, encoding="utf-8")
    (SNAPSHOTS / f"{twin_version}.json").write_text(text, encoding="utf-8")

    # 7) append the audit line to history
    event = {
        "event": "twin_versioned",
        "at": manifest["generated_at"],
        "site_id": site_id,
        "twin_version": twin_version,
        "from_version": previous_version,
        "spec_version": spec_version,
        "spec_hash": spec_hash,
        "spec_changed": bool(spec_changed),
        "changed": changes["changed"],
        "added": changes["added"],
        "removed": changes["removed"],
    }
    with HISTORY.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event) + "\n")

    # 8) report
    print(f"twin versioned: {twin_version}" + (f" (from {previous_version})" if previous_version else " (first version)"))
    print(f"  spec     : {spec_version}  {spec_hash}")
    print(f"  artifacts: {len(artifacts)}")
    print(f"  changed  : {changes['changed'] or '-'}")
    print(f"  added    : {changes['added'] or '-'}")
    print(f"  removed  : {changes['removed'] or '-'}")
    print(f"  manifest : {MANIFEST.relative_to(ROOT)}")


if __name__ == "__main__":
    main()