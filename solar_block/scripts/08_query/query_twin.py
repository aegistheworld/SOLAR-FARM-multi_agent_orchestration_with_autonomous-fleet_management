#!/usr/bin/env python3
"""
query_twin.py

Micro-step 8 — the twin validation query.

Ask the twin a question and get the answer back from the locked, versioned
twin only. Every answer comes from the files in config/ and twin/ — nothing
about this site is hardcoded here.

Two things are checked before any answer is given:
  1. the spec still matches the lock (same fingerprint as lock_spec.py)
  2. every artifact on disk still matches the sha256 recorded in the current
     twin manifest (so the answer belongs to the published twin version)

Run:
  pixi run python3 scripts/query_twin.py --panel P-0021
  pixi run python3 scripts/query_twin.py --frame TH-01
  pixi run python3 scripts/query_twin.py --string S-01
  pixi run python3 scripts/query_twin.py --panel P-0021 --json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import yaml

# --------------------------------------------------------------------------
# paths — the project root is the parent of this scripts/ folder, so the
# script runs from anywhere
# --------------------------------------------------------------------------
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "config" / "site_spec.yaml").exists())

SPEC = ROOT / "config" / "site_spec.yaml"             # the locked source of truth
LOCK = ROOT / "config" / "site_spec.lock"             # hash + version recorded at lock time
FRAMES = ROOT / "config" / "frames.yaml"              # the 77-frame tree (with poses)
REGISTRY = ROOT / "config" / "panel_registry.yaml"    # the 40-panel registry
BASELINES = ROOT / "config" / "panel_baselines.json"  # expected temperature curves
TF2_TREE = ROOT / "twin" / "tf2_tree.json"            # tf2 view of the frame tree
MANIFEST = ROOT / "twin" / "twin_manifest.json"       # current twin version record


# --------------------------------------------------------------------------
# error type — a question the twin cannot answer honestly
# --------------------------------------------------------------------------
class QueryError(Exception):
    """Raised when a question cannot be answered from the locked twin."""


# --------------------------------------------------------------------------
# readers
# --------------------------------------------------------------------------
def load_yaml(path: Path) -> dict[str, Any]:
    """Read a YAML file into a dictionary."""
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_json(path: Path) -> dict[str, Any]:
    """Read a JSON file into a dictionary."""
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


# --------------------------------------------------------------------------
# lock check — identical fingerprint rule to lock_spec.py
# --------------------------------------------------------------------------
def compute_spec_hash(spec: dict[str, Any]) -> str:
    """Fingerprint of the spec: canonical JSON without the versioning block."""
    stable = {k: v for k, v in spec.items() if k != "versioning"}
    canonical = json.dumps(stable, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_lock() -> tuple[dict[str, Any], dict[str, Any], str]:
    """Check the spec file against the lock. Returns (lock, spec, spec_hash)."""
    if not SPEC.exists():
        raise QueryError(f"missing spec file: {SPEC}")
    if not LOCK.exists():
        raise QueryError(f"missing lock file: {LOCK}")

    lock = load_json(LOCK)
    spec = load_yaml(SPEC)
    actual_hash = compute_spec_hash(spec)
    locked_hash = lock.get("hash")
    if locked_hash != actual_hash:
        raise QueryError(
            "spec/lock mismatch — re-lock the spec before querying the twin "
            f"(lock {locked_hash}, spec {actual_hash})"
        )
    return lock, spec, actual_hash


# --------------------------------------------------------------------------
# rotation maths — same convention as frames.yaml / USD / tf2:
# R = Rz(yaw) * Ry(pitch) * Rx(roll), angles in degrees
# --------------------------------------------------------------------------
def rpy_deg_to_matrix(rpy_deg: list[float]) -> list[list[float]]:
    """Build the 3x3 rotation matrix for R = Rz(yaw)*Ry(pitch)*Rx(roll)."""
    r, p, y = (math.radians(a) for a in rpy_deg)
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    return [
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp,     cp * sr,                cp * cr],
    ]


def matmul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    """Multiply two 3x3 matrices."""
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def matvec(a: list[list[float]], v: list[float]) -> list[float]:
    """Rotate a 3-vector by a 3x3 matrix."""
    return [sum(a[i][k] * v[k] for k in range(3)) for i in range(3)]


def mat_to_rpy_deg(m: list[list[float]]) -> list[float]:
    """Recover roll/pitch/yaw in degrees from R = Rz*Ry*Rx."""
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, -m[2][0]))))
    yaw = math.degrees(math.atan2(m[1][0], m[0][0]))
    roll = math.degrees(math.atan2(m[2][1], m[2][2]))
    return [roll, pitch, yaw]


# --------------------------------------------------------------------------
# load the twin
# --------------------------------------------------------------------------
def load_twin() -> dict[str, Any]:
    """Load every artifact after checking they all belong to the locked,
    versioned twin."""
    lock, spec, spec_hash = verify_lock()

    # make sure every file we need exists before reading it
    for path in (FRAMES, REGISTRY, BASELINES, TF2_TREE, MANIFEST):
        if not path.exists():
            raise QueryError(f"missing twin artifact: {path}")

    frames_doc = load_yaml(FRAMES)
    registry_doc = load_yaml(REGISTRY)
    baselines_doc = load_json(BASELINES)
    tf2_doc = load_json(TF2_TREE)
    manifest = load_json(MANIFEST)

    # every artifact must have been built from the same spec as the lock
    for name, doc in (
        ("config/frames.yaml", frames_doc),
        ("config/panel_registry.yaml", registry_doc),
        ("config/panel_baselines.json", baselines_doc),
        ("twin/tf2_tree.json", tf2_doc),
    ):
        if doc.get("spec_hash") != spec_hash:
            raise QueryError(f"{name} was built from a different spec (spec_hash mismatch)")

    # the manifest must also belong to the same spec
    if manifest.get("spec_hash") != spec_hash:
        raise QueryError("twin manifest belongs to a different spec (spec_hash mismatch)")

    # the files on disk must still be exactly the files the manifest recorded
    for art in manifest.get("artifacts", []):
        path = ROOT / art["path"]
        if not path.exists():
            raise QueryError(f"twin artifact missing: {art['path']}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != art["sha256"]:
            raise QueryError(f"twin artifact drifted from {manifest['twin_version']}: {art['path']}")

    return {
        "lock": lock,
        "spec": spec,
        "spec_hash": spec_hash,
        "frames": frames_doc,
        "registry": registry_doc,
        "baselines": baselines_doc,
        "tf2": tf2_doc,
        "manifest": manifest,
    }


# --------------------------------------------------------------------------
# frame helpers
# --------------------------------------------------------------------------
def frames_by_name(twin: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Index the frame list by frame name."""
    return {f["name"]: f for f in twin["frames"]["frames"]}


def frame_chain(twin: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """Walk the parent links from a frame up to the root. Returns [leaf, ..., root]."""
    frames = frames_by_name(twin)
    if name not in frames:
        raise QueryError(f"unknown frame: {name}")

    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    cur = name
    while True:
        if cur in seen:
            raise QueryError(f"frame tree has a cycle at: {cur}")
        seen.add(cur)
        f = frames[cur]
        chain.append(f)
        parent = f.get("parent")
        if parent is None:
            break
        if parent not in frames:
            raise QueryError(f"frame {cur} has a missing parent: {parent}")
        cur = parent
    return chain


def frame_world_pose(twin: dict[str, Any], name: str) -> tuple[list[float], list[float], list[str]]:
    """Compose the parent chain and return (world position, world rpy deg, chain names)."""
    chain = frame_chain(twin, name)  # leaf -> root

    # start at the root with no translation and no rotation
    pos = [0.0, 0.0, 0.0]
    rot = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]

    # walk from the root down to the leaf: p_world = p_parent + R_parent * t_local
    for f in reversed(chain):
        t = f["translation_m"]
        d = matvec(rot, [float(t[0]), float(t[1]), float(t[2])])
        pos = [pos[0] + d[0], pos[1] + d[1], pos[2] + d[2]]
        rot = matmul(rot, rpy_deg_to_matrix(f["rotation_rpy_deg"]))

    world_rpy = mat_to_rpy_deg(rot)
    return (
        [round(v, 6) for v in pos],
        [round(a, 6) for a in world_rpy],
        [f["name"] for f in chain],
    )


# --------------------------------------------------------------------------
# queries — the actual answers
# --------------------------------------------------------------------------
def query_panel(twin: dict[str, Any], panel_id: str) -> dict[str, Any]:
    """Answer the plan's question: frame, string, expected temperature (+ pose)."""
    panels = {p["panel_id"]: p for p in twin["registry"]["panels"]}
    if panel_id not in panels:
        raise QueryError(f"unknown panel: {panel_id}")
    panel = panels[panel_id]

    # the panel's frame is named after the panel — resolve it up the chain
    world_pos, world_rpy, chain = frame_world_pose(twin, panel_id)

    # the expected temperature curve for this panel
    baseline = twin["baselines"]["baselines"].get(panel_id)
    if baseline is None:
        raise QueryError(f"no baseline for panel: {panel_id}")

    return {
        "panel_id": panel_id,
        "row": panel["row"],
        "position_in_row": panel["position_in_row"],
        "string": panel["string"],
        "combiner": panel["combiner"],
        "disconnect": panel["disconnect"],
        "inverter": panel["inverter"],
        "frame_anchor": panel.get("frame_anchor"),
        "frame": panel_id,
        "frame_chain": chain,
        "world_position_m": world_pos,
        "world_rpy_deg": world_rpy,
        "current_state": panel.get("current_state"),
        "last_confirmed": panel.get("last_confirmed"),
        "maintenance_log": panel.get("maintenance_log", []),
        "expected_temperature": baseline["curve"],
        "baseline_source": baseline.get("source"),
        "baseline_confidence": baseline.get("confidence"),
        "baseline_model": twin["baselines"].get("model"),
        "twin_version": twin["manifest"]["twin_version"],
        "spec_version": twin["manifest"]["spec_version"],
        "spec_hash": twin["spec_hash"],
    }


def query_frame(twin: dict[str, Any], name: str) -> dict[str, Any]:
    """Answer where any frame sits, what it hangs from, and static/dynamic in tf2."""
    frames = frames_by_name(twin)
    if name not in frames:
        raise QueryError(f"unknown frame: {name}")
    f = frames[name]

    world_pos, world_rpy, chain = frame_world_pose(twin, name)

    # look the frame up in the tf2 tree to say whether it is static or dynamic
    tf2_static: bool | None = None
    for item in twin["tf2"].get("frames", []):
        if item.get("frame_id") == name:
            tf2_static = bool(item.get("is_static"))
            break

    return {
        "frame": name,
        "kind": f.get("kind"),
        "parent": f.get("parent"),
        "translation_m": f["translation_m"],
        "rotation_rpy_deg": f["rotation_rpy_deg"],
        "frame_chain": chain,
        "world_position_m": world_pos,
        "world_rpy_deg": world_rpy,
        "tf2_static": tf2_static,
        "twin_version": twin["manifest"]["twin_version"],
        "spec_hash": twin["spec_hash"],
    }


def query_string(twin: dict[str, Any], string_id: str) -> dict[str, Any]:
    """List every panel on a string plus the assets that string connects to."""
    panels = [p for p in twin["registry"]["panels"] if p["string"] == string_id]
    if not panels:
        raise QueryError(f"unknown string: {string_id}")

    rows: list[str] = []
    for p in panels:
        if p["row"] not in rows:
            rows.append(p["row"])

    first = panels[0]
    return {
        "string": string_id,
        "panel_count": len(panels),
        "panels": [p["panel_id"] for p in panels],
        "rows": rows,
        "combiner": first["combiner"],
        "disconnect": first["disconnect"],
        "inverter": first["inverter"],
        "twin_version": twin["manifest"]["twin_version"],
        "spec_hash": twin["spec_hash"],
    }


# --------------------------------------------------------------------------
# text formatting
# --------------------------------------------------------------------------
def format_panel(q: dict[str, Any]) -> str:
    """Turn a panel answer into human-readable text."""
    chain = " → ".join(q["frame_chain"])
    pos = ", ".join(f"{c:.3f}" for c in q["world_position_m"])
    rpy = ", ".join(f"{a:.3f}" for a in q["world_rpy_deg"])
    curve = " | ".join(
        f"{pt['hour']} {pt['expected_panel_c']:.1f}°C" for pt in q["expected_temperature"]
    )
    return "\n".join([
        f"panel {q['panel_id']}    (twin {q['twin_version']} · spec {q['spec_version']} · {q['spec_hash'][:12]}…)",
        f"  row            : {q['row']} (position {q['position_in_row']})",
        f"  string         : {q['string']}",
        f"  combiner       : {q['combiner']} → disconnect {q['disconnect']} → inverter {q['inverter']}",
        f"  frame          : {q['frame']}  (anchor: {q['frame_anchor']})",
        f"  chain          : {chain}",
        f"  world position : ({pos}) m in site_enu",
        f"  world rotation : rpy ({rpy}) deg",
        f"  expected temp  : {curve}",
        f"  baseline       : {q['baseline_source']} (confidence {q['baseline_confidence']})",
        f"  model          : {q['baseline_model']}",
        f"  state          : {q['current_state']}  (last confirmed: {q['last_confirmed']})",
    ])


def format_frame(q: dict[str, Any]) -> str:
    """Turn a frame answer into human-readable text."""
    t = ", ".join(f"{c:.3f}" for c in q["translation_m"])
    r = ", ".join(f"{a:.3f}" for a in q["rotation_rpy_deg"])
    pos = ", ".join(f"{c:.3f}" for c in q["world_position_m"])
    rpy = ", ".join(f"{a:.3f}" for a in q["world_rpy_deg"])
    lines = [
        f"frame {q['frame']}    (twin {q['twin_version']} · {q['spec_hash'][:12]}…)",
        f"  kind           : {q['kind']}",
        f"  parent         : {q['parent'] if q['parent'] is not None else '(root)'}",
        f"  local pose     : t=({t}) m, rpy=({r}) deg",
        f"  world pose     : t=({pos}) m, rpy=({rpy}) deg  in site_enu",
        f"  chain          : {' → '.join(q['frame_chain'])}",
    ]
    if q.get("tf2_static") is not None:
        lines.append(f"  tf2            : {'static' if q['tf2_static'] else 'dynamic'}")
    return "\n".join(lines)


def format_string(q: dict[str, Any]) -> str:
    """Turn a string answer into human-readable text."""
    return "\n".join([
        f"string {q['string']}    (twin {q['twin_version']} · {q['spec_hash'][:12]}…)",
        f"  panels         : {q['panel_count']}  ({q['panels'][0]} → {q['panels'][-1]})",
        f"  row(s)         : {', '.join(q['rows'])}",
        f"  combiner       : {q['combiner']} → disconnect {q['disconnect']} → inverter {q['inverter']}",
    ])


# --------------------------------------------------------------------------
# main — parse the question, ask the twin, print the answer
# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="Ask the locked twin a question.")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--panel", metavar="ID", help="ask about one panel, e.g. P-0021")
    group.add_argument("--frame", metavar="NAME", help="ask about one frame, e.g. TH-01")
    group.add_argument("--string", metavar="ID", help="ask about one string, e.g. S-01")
    ap.add_argument("--json", action="store_true", help="print the answer as JSON")
    args = ap.parse_args()

    try:
        twin = load_twin()
        if args.panel:
            answer = query_panel(twin, args.panel)
            text = format_panel(answer)
        elif args.frame:
            answer = query_frame(twin, args.frame)
            text = format_frame(answer)
        else:
            answer = query_string(twin, args.string)
            text = format_string(answer)
    except QueryError as exc:
        print(f"FATAL: {exc}")
        return 1

    print(json.dumps(answer, indent=2) if args.json else text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())