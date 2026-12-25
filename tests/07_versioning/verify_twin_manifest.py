#!/usr/bin/env python3
"""
verify_twin_manifest.py

Micro-step 7 — Twin versioning (verify).

Checks the twin manifest against the locked spec and against the artifacts
that are actually on disk. Fails on the first problem it finds.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import yaml

# --------------------------------------------------------------------------
# paths — root is the parent of the scripts folder, so this works from anywhere
# --------------------------------------------------------------------------
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

SPEC = ROOT / "config" / "site_spec.yaml"
LOCK = ROOT / "config" / "site_spec.lock"
MANIFEST = ROOT / "twin" / "twin_manifest.json"
HISTORY = ROOT / "twin" / "twin_history.jsonl"
SNAPSHOTS = ROOT / "twin" / "manifests"

# --------------------------------------------------------------------------
# share the artifact list with the build script so the two can never disagree
# about which files make up one twin version
# --------------------------------------------------------------------------
sys.path.insert(0, str(ROOT / "scripts" / "07_versioning"))
import build_twin_manifest as btm  # noqa: E402

# twin versions look like v0.1, v0.2, v0.10 …
VERSION_RE = re.compile(r"^v\d+\.\d+$")


# --------------------------------------------------------------------------
# tiny helpers
# --------------------------------------------------------------------------
def fail(msg: str) -> None:
    """Stop immediately with a readable error."""
    raise SystemExit(f"✗ FAIL: {msg}")


def ok(msg: str) -> None:
    """Print one passed check."""
    print(f"✓ {msg}")


def sha256_file(path: Path) -> str:
    """sha256 hex digest of the raw bytes of a file on disk."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compute_spec_hash(spec: dict) -> str:
    """Same fingerprint as lock_spec.py: canonical JSON without `versioning`."""
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_json(path: Path) -> dict:
    """Read a JSON file; fail nicely if it is unreadable or invalid."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        fail(f"{path.name} is not valid JSON: {exc}")


def read_structured(path: Path):
    """Read a .json/.yaml/.yml file into Python; None for anything else."""
    try:
        if path.suffix == ".json":
            return json.loads(path.read_text(encoding="utf-8"))
        if path.suffix in (".yaml", ".yml"):
            return yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return None


# --------------------------------------------------------------------------
# main verification
# --------------------------------------------------------------------------
def main() -> None:
    # ----------------------------------------------------------------
    # 1) every file must exist before we can verify anything
    # ----------------------------------------------------------------
    for label, path in (("spec", SPEC), ("lock", LOCK), ("manifest", MANIFEST), ("history", HISTORY)):
        if not path.exists():
            fail(f"missing {label}: {path.relative_to(ROOT)}")
    ok("spec, lock, manifest and history files are present")

    # ----------------------------------------------------------------
    # 2) the spec must still match the lock (same canonical-JSON hash)
    # ----------------------------------------------------------------
    lock = load_json(LOCK)
    spec = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
    spec_hash = compute_spec_hash(spec)
    if lock.get("hash") != spec_hash:
        fail("spec/lock mismatch — the spec changed after it was locked")
    ok(f"spec matches the lock ({spec_hash[:12]}…)")

    # ----------------------------------------------------------------
    # 3) the manifest's own fields must make sense
    # ----------------------------------------------------------------
    manifest = load_json(MANIFEST)

    required = ("manifest_version", "site_id", "twin_version", "previous_twin_version",
                "spec_version", "spec_hash", "generated_at", "artifact_count", "artifacts")
    missing = [k for k in required if k not in manifest]
    if missing:
        fail(f"manifest is missing fields: {missing}")

    if not VERSION_RE.match(str(manifest["twin_version"])):
        fail(f"bad twin_version: {manifest['twin_version']}")

    if manifest["spec_hash"] != spec_hash:
        fail("manifest spec_hash does not match the locked spec")

    if manifest["site_id"] != lock.get("site_id"):
        fail("manifest site_id does not match the lock")

    lock_version = lock.get("version") or spec.get("version")
    if manifest["spec_version"] != lock_version:
        fail("manifest spec_version does not match the lock")

    if manifest["artifact_count"] != len(manifest["artifacts"]):
        fail("manifest artifact_count does not match the artifacts list")

    ok(f"manifest fields valid (site {manifest['site_id']}, twin {manifest['twin_version']}, "
       f"spec {manifest['spec_version']})")

    # ----------------------------------------------------------------
    # 4) the artifacts on disk must match the manifest exactly
    # ----------------------------------------------------------------
    paths = [a["path"] for a in manifest["artifacts"]]
    if len(paths) != len(set(paths)):
        fail("duplicate artifact paths in the manifest")
    if paths != list(btm.ARTIFACTS):
        fail("manifest artifact list differs from the build's fixed artifact list")

    hash_checked = 0
    for entry in manifest["artifacts"]:
        rel = entry["path"]
        path = ROOT / rel
        if not path.exists():
            fail(f"missing artifact: {rel}")

        if not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", ""))):
            fail(f"bad sha256 in manifest for {rel}")

        actual_hash = sha256_file(path)
        if actual_hash != entry["sha256"]:
            fail(f"artifact hash drift: {rel}")
        if path.stat().st_size != entry["size_bytes"]:
            fail(f"artifact size drift: {rel}")
        hash_checked += 1
    ok(f"all {hash_checked} artifact hashes and sizes match the manifest")

    # ----------------------------------------------------------------
    # 5) any artifact that stores a spec_hash must store the current one
    # ----------------------------------------------------------------
    checked = 0
    for entry in manifest["artifacts"]:
        data = read_structured(ROOT / entry["path"])
        if isinstance(data, dict) and "spec_hash" in data:
            if data["spec_hash"] != spec_hash:
                fail(f"spec_hash inside {entry['path']} does not match the lock")
            checked += 1
    if checked:
        ok(f"spec_hash inside {checked} artifacts agrees with the lock")

    # ----------------------------------------------------------------
    # 6) the frozen snapshot for this version must equal the manifest
    # ----------------------------------------------------------------
    snapshot = SNAPSHOTS / f"{manifest['twin_version']}.json"
    if not snapshot.exists():
        fail(f"missing snapshot for {manifest['twin_version']}")
    if load_json(snapshot) != manifest:
        fail(f"snapshot {snapshot.name} differs from the current manifest")
    ok(f"snapshot for {manifest['twin_version']} matches the manifest")

    # ----------------------------------------------------------------
    # 7) the history log must be valid, chained, and truthful
    # ----------------------------------------------------------------
    lines = [ln for ln in HISTORY.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        fail("twin_history.jsonl is empty")

    events = []
    for i, line in enumerate(lines, start=1):
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as exc:
            fail(f"history line {i} is not valid JSON: {exc}")

    versions = [e for e in events if e.get("event") == "twin_versioned"]
    if not versions:
        fail("no twin_versioned event found in the history")

    seen = set()
    expected_from = None
    prev_snapshot = None

    for ev in versions:
        v = ev.get("twin_version")
        if v in seen:
            fail(f"duplicate twin version in history: {v}")
        seen.add(v)

        if ev.get("site_id") != manifest["site_id"]:
            fail(f"history event {v} has the wrong site_id")

        if ev.get("from_version") != expected_from:
            fail(f"history chain broken at {v}: expected from_version {expected_from}")
        expected_from = v

        snap_path = SNAPSHOTS / f"{v}.json"
        if not snap_path.exists():
            fail(f"history references {v} but its snapshot is missing")
        snapshot_obj = load_json(snap_path)

        new_map = {a["path"]: a["sha256"] for a in snapshot_obj["artifacts"]}
        old_map = {a["path"]: a["sha256"] for a in (prev_snapshot["artifacts"] if prev_snapshot else [])}
        want_changed = sorted(p for p in set(old_map) & set(new_map) if old_map[p] != new_map[p])
        want_added = sorted(set(new_map) - set(old_map))
        want_removed = sorted(set(old_map) - set(new_map))

        if sorted(ev.get("changed", [])) != want_changed:
            fail(f"history 'changed' for {v} does not match the snapshot diff")
        if sorted(ev.get("added", [])) != want_added:
            fail(f"history 'added' for {v} does not match the snapshot diff")
        if sorted(ev.get("removed", [])) != want_removed:
            fail(f"history 'removed' for {v} does not match the snapshot diff")

        prev_snapshot = snapshot_obj

    last = versions[-1]
    if last["twin_version"] != manifest["twin_version"]:
        fail("last history event is not the current twin version")
    if last.get("spec_hash") != spec_hash:
        fail("last history event has the wrong spec_hash")
    if last.get("from_version") != manifest["previous_twin_version"]:
        fail("last history event has the wrong from_version")

    ok(f"history is valid: {len(versions)} version event(s), chain intact, diffs truthful")

    # ----------------------------------------------------------------
    # done
    # ----------------------------------------------------------------
    print(f"\n✔ TWIN MANIFEST VERIFIED — {manifest['twin_version']} "
          f"(spec {manifest['spec_version']}, {manifest['artifact_count']} artifacts)")


if __name__ == "__main__":
    main()