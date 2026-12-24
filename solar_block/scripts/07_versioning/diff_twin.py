#!/usr/bin/env python3
"""
diff_twin.py

Micro-step 7 — Twin versioning (diff).

Compares two twin versions and shows what changed between them.
Read-only: it never writes anything.

Usage:
    pixi run python3 scripts/diff_twin.py              # previous -> current
    pixi run python3 scripts/diff_twin.py v0.1 v0.2    # explicit pair
    pixi run python3 scripts/diff_twin.py --list       # list versions on disk
    pixi run python3 scripts/diff_twin.py --json       # machine-readable output
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------
# paths — root is the parent of the scripts folder, so this runs from anywhere
# --------------------------------------------------------------------------
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())
SNAPSHOTS = ROOT / "twin" / "manifests"      # one frozen manifest per version
MANIFEST = ROOT / "twin" / "twin_manifest.json"  # the current version


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def load_json(path: Path) -> dict[str, Any]:
    """Read a JSON file and return it as a dict; fail loudly if missing."""
    if not path.exists():
        raise SystemExit(f"FATAL: missing file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def short(value: str | None) -> str:
    """Shorten a sha256 hash so it fits on one line."""
    return (value[:12] + "…") if value else "-"


def artifact_map(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Turn a manifest's artifact list into a lookup by relative path."""
    return {item["path"]: item for item in manifest.get("artifacts", [])}


# --------------------------------------------------------------------------
# the actual diff
# --------------------------------------------------------------------------
def diff_manifests(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Return a structured description of everything that differs."""
    old_map = artifact_map(old)
    new_map = artifact_map(new)

    # artifacts added in the new version
    added = sorted(p for p in new_map if p not in old_map)
    # artifacts that existed before but are gone now
    removed = sorted(p for p in old_map if p not in new_map)
    # artifacts present in both but with a different hash
    changed = sorted(
        p for p in new_map
        if p in old_map and old_map[p]["sha256"] != new_map[p]["sha256"]
    )
    # artifacts present in both with the same hash
    unchanged = sorted(
        p for p in new_map
        if p in old_map and old_map[p]["sha256"] == new_map[p]["sha256"]
    )

    return {
        "from": old.get("twin_version"),
        "to": new.get("twin_version"),
        "spec": {
            "from_version": old.get("spec_version"),
            "to_version": new.get("spec_version"),
            "from_hash": old.get("spec_hash"),
            "to_hash": new.get("spec_hash"),
            "changed": old.get("spec_hash") != new.get("spec_hash"),
        },
        "artifact_count": {"from": len(old_map), "to": len(new_map)},
        "added": [
            {"path": p, "sha256": new_map[p]["sha256"],
             "size_bytes": new_map[p]["size_bytes"]}
            for p in added
        ],
        "removed": [
            {"path": p, "sha256": old_map[p]["sha256"],
             "size_bytes": old_map[p]["size_bytes"]}
            for p in removed
        ],
        "changed": [
            {"path": p,
             "from_sha256": old_map[p]["sha256"], "to_sha256": new_map[p]["sha256"],
             "from_size": old_map[p]["size_bytes"], "to_size": new_map[p]["size_bytes"]}
            for p in changed
        ],
        "unchanged": unchanged,
        "identical": (
            old.get("spec_hash") == new.get("spec_hash")
            and not added and not removed and not changed
        ),
    }


# --------------------------------------------------------------------------
# printing
# --------------------------------------------------------------------------
def print_human(result: dict[str, Any]) -> None:
    """Print the diff in a compact, readable form."""
    print(f"twin diff: {result['from']} → {result['to']}")

    spec = result["spec"]
    mark = "CHANGED" if spec["changed"] else "unchanged"
    print(f"  spec      : {spec['from_version']} ({short(spec['from_hash'])}) → "
          f"{spec['to_version']} ({short(spec['to_hash'])})  [{mark}]")
    print(f"  artifacts : {result['artifact_count']['from']} → "
          f"{result['artifact_count']['to']}")

    for label in ("changed", "added", "removed"):
        items = result[label]
        print(f"  {label:<10}: {len(items)}")
        for it in items:
            if label == "changed":
                print(f"      {it['path']}  {short(it['from_sha256'])} → "
                      f"{short(it['to_sha256'])}  "
                      f"({it['from_size']} → {it['to_size']} bytes)")
            else:
                print(f"      {it['path']}  {short(it['sha256'])}  "
                      f"({it['size_bytes']} bytes)")

    print(f"  verdict   : {'NO CHANGE' if result['identical'] else 'CHANGED'}")


def list_versions() -> None:
    """Show every snapshot version that exists on disk."""
    files = sorted(SNAPSHOTS.glob("*.json"))
    if not files:
        print("no twin versions yet — run build_twin_manifest.py first")
        return
    print("twin versions on disk:")
    for path in files:
        m = json.loads(path.read_text(encoding="utf-8"))
        print(f"  {m.get('twin_version'):<6}  spec {m.get('spec_version')}  "
              f"{short(m.get('spec_hash'))}  {m.get('generated_at')}  "
              f"({m.get('artifact_count')} artifacts)")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(description="Diff two twin versions")
    parser.add_argument("versions", nargs="*",
                        help="[old] [new] version strings, e.g. v0.1 v0.2")
    parser.add_argument("--list", action="store_true",
                        help="list available twin versions")
    parser.add_argument("--json", action="store_true",
                        help="print the result as JSON")
    args = parser.parse_args()

    if args.list:
        list_versions()
        return

    # the current manifest tells us what the latest version is
    if not MANIFEST.exists():
        raise SystemExit("FATAL: no twin manifest yet — run build_twin_manifest.py first")
    current = load_json(MANIFEST)

    # decide which two versions to compare
    if len(args.versions) == 2:
        old_version, new_version = args.versions
    elif len(args.versions) == 1:
        old_version, new_version = args.versions[0], current["twin_version"]
    else:
        old_version = current.get("previous_twin_version")
        new_version = current["twin_version"]
        if not old_version:
            raise SystemExit(
                f"FATAL: only one twin version exists ({new_version}) — nothing to diff yet.\n"
                "  Change the spec, rebuild, and a second version will exist."
            )

    # load both frozen snapshots and diff them
    old = load_json(SNAPSHOTS / f"{old_version}.json")
    new = load_json(SNAPSHOTS / f"{new_version}.json")
    result = diff_manifests(old, new)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print_human(result)


if __name__ == "__main__":
    main()