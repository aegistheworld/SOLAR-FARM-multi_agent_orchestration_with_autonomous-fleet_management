#!/usr/bin/env python3
"""
verify_twin_query.py

Micro-step 8 — verification for the twin validation query (query_twin.py).

What this proves:
  1. the gate works — the query refuses a changed spec and a drifted artifact
  2. all 40 panels answer correctly: frame, chain, world pose, string, assets,
     expected-temperature curve — every answer compared with the locked files
  3. all 77 frames answer correctly: parent, local pose, world pose, tf2 flag
  4. all strings answer correctly: their panels, rows, assets
  5. unknown panel / frame / string are refused cleanly (exit 1 + FATAL line)
  6. the --json CLI output equals the in-process answer
  7. the same question twice gives the same answer (deterministic)

Read-only: nothing in the repo is written.

Run:
  pixi run python3 scripts/verify_twin_query.py
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

# --------------------------------------------------------------------------
# paths — the project root is the parent of the scripts/ folder, so this
# runs from anywhere
# --------------------------------------------------------------------------
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"
SCRIPTS_DIR = ROOT / "scripts" / "08_query"

SPEC = ROOT / "config" / "site_spec.yaml"
LOCK = ROOT / "config" / "site_spec.lock"
FRAMES = ROOT / "config" / "frames.yaml"
REGISTRY = ROOT / "config" / "panel_registry.yaml"
BASELINES = ROOT / "config" / "panel_baselines.json"
TF2_TREE = ROOT / "twin" / "tf2_tree.json"
MANIFEST = ROOT / "twin" / "twin_manifest.json"
QUERY = SCRIPTS_DIR / "query_twin.py"

# make `import query_twin` work from anywhere (same folder as this script)
sys.path.insert(0, str(SCRIPTS_DIR))
import query_twin as qt  # noqa: E402


# --------------------------------------------------------------------------
# tiny check helpers
# --------------------------------------------------------------------------
def check(condition: bool, message: str) -> None:
    """Stop the whole run when one check fails."""
    if not condition:
        raise SystemExit(f"❌ FAIL: {message}")


def ok(message: str) -> None:
    """Print one passing check line."""
    print(f"✓ {message}")


def close(a: list[float], b: list[float], tol: float) -> bool:
    """True when two same-length vectors agree element-by-element within tol."""
    return len(a) == len(b) and all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))


# --------------------------------------------------------------------------
# independent pose maths — a second implementation used only by this checker,
# so a bug in query_twin's composition cannot hide behind itself
# --------------------------------------------------------------------------
def _rpy_matrix(rpy_deg: list[float]) -> list[list[float]]:
    """Build R = Rz(yaw) · Ry(pitch) · Rx(roll) from degrees."""
    r, p, y = (math.radians(a) for a in rpy_deg)
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    return [
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp,     cp * sr,                cp * cr],
    ]


def _mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    """3x3 matrix multiply."""
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _apply(a: list[list[float]], v: list[float]) -> list[float]:
    """3x3 matrix times 3-vector."""
    return [sum(a[i][k] * v[k] for k in range(3)) for i in range(3)]


def _rpy_from_matrix(m: list[list[float]]) -> list[float]:
    """Recover roll/pitch/yaw in degrees from R = Rz·Ry·Rx."""
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, -m[2][0]))))
    yaw = math.degrees(math.atan2(m[1][0], m[0][0]))
    roll = math.degrees(math.atan2(m[2][1], m[2][2]))
    return [roll, pitch, yaw]


def compose_pose(frames_index: dict[str, dict], name: str) -> tuple[list[float], list[float]]:
    """Walk the parent chain root→leaf and compose world position + rpy (independent)."""
    # collect the chain leaf → root by following parent links
    chain: list[dict] = []
    cur: str | None = name
    while cur is not None:
        f = frames_index[cur]
        chain.append(f)
        cur = f.get("parent")

    # start at the root: zero translation, identity rotation
    pos = [0.0, 0.0, 0.0]
    rot = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]

    # then walk down from root to leaf: p_world = p_parent + R_parent · t_local
    for f in reversed(chain):
        t = [float(x) for x in f["translation_m"]]
        d = _apply(rot, t)
        pos = [pos[0] + d[0], pos[1] + d[1], pos[2] + d[2]]
        rot = _mul(rot, _rpy_matrix(f["rotation_rpy_deg"]))

    return pos, _rpy_from_matrix(rot)


# --------------------------------------------------------------------------
# main verification
# --------------------------------------------------------------------------
def main() -> None:
    # 1) every file the query needs must be present
    for path in (SPEC, LOCK, FRAMES, REGISTRY, BASELINES, TF2_TREE, MANIFEST, QUERY):
        check(path.exists(), f"missing file: {path}")
    ok("all files present")

    # 2) load the twin through the query's own gate (lock + manifest + hashes)
    try:
        twin = qt.load_twin()
    except qt.QueryError as exc:
        raise SystemExit(f"❌ FAIL: query_twin refused to load the twin: {exc}")

    manifest = twin["manifest"]
    spec = twin["spec"]
    frames_list = twin["frames"]["frames"]
    frames_index = {f["name"]: f for f in frames_list}
    tf2_index = {f["frame_id"]: f for f in twin["tf2"].get("frames", [])}
    registry_panels = twin["registry"]["panels"]

    ok(
        f"twin loaded through the gate (twin {manifest['twin_version']}, "
        f"spec {manifest['spec_version']}, {twin['spec_hash'][:12]}…)"
    )

    # 3) every panel in the registry must answer correctly
    expected_panel_count = int(spec["array"]["panel_count"])
    check(
        len(registry_panels) == expected_panel_count,
        f"registry has {len(registry_panels)} panels, spec says {expected_panel_count}",
    )
    panel_ids = [p["panel_id"] for p in registry_panels]
    check(len(set(panel_ids)) == len(panel_ids), "duplicate panel ids in the registry")

    for p in registry_panels:
        pid = p["panel_id"]
        try:
            q = qt.query_panel(twin, pid)
        except qt.QueryError as exc:
            raise SystemExit(f"❌ FAIL: query panel {pid}: {exc}")

        # fields straight from the registry
        check(q["row"] == p["row"], f"{pid}: row mismatch")
        check(q["position_in_row"] == p["position_in_row"], f"{pid}: position_in_row mismatch")
        check(q["string"] == p["string"], f"{pid}: string mismatch")
        check(q["combiner"] == p["combiner"], f"{pid}: combiner mismatch")
        check(q["disconnect"] == p["disconnect"], f"{pid}: disconnect mismatch")
        check(q["inverter"] == p["inverter"], f"{pid}: inverter mismatch")
        check(q["frame_anchor"] == p.get("frame_anchor"), f"{pid}: frame_anchor mismatch")
        check(q["frame"] == pid, f"{pid}: frame should be named after the panel")

        # frame chain must go panel → row → array_origin → block_origin → site_enu → wgs84
        chain = q["frame_chain"]
        check(chain[0] == pid, f"{pid}: chain must start at the panel frame")
        check(chain[-1] == "wgs84", f"{pid}: chain must end at wgs84")
        for ancestor in ("site_enu", "block_origin", "array_origin", p["row"]):
            check(ancestor in chain, f"{pid}: chain is missing {ancestor}")

        # world pose must match an independent composition of frames.yaml
        wpos, wrpy = compose_pose(frames_index, pid)
        check(close(q["world_position_m"], wpos, 1e-3), f"{pid}: world position does not match frames.yaml")
        check(close(q["world_rpy_deg"], wrpy, 1e-3), f"{pid}: world rotation does not match frames.yaml")

        # expected-temperature curve must be exactly the baseline entry
        baseline = twin["baselines"]["baselines"][pid]
        check(q["expected_temperature"] == baseline["curve"], f"{pid}: temperature curve mismatch")
        check(q["baseline_model"] == twin["baselines"].get("model"), f"{pid}: baseline model mismatch")
        check(q["twin_version"] == manifest["twin_version"], f"{pid}: twin_version mismatch")
        check(q["spec_hash"] == twin["spec_hash"], f"{pid}: spec_hash mismatch")

    ok(f"all {len(registry_panels)} panels answer correctly (frame, chain, pose, string, assets, curve)")

    # 4) every frame in frames.yaml must answer correctly
    for f in frames_list:
        name = f["name"]
        try:
            q = qt.query_frame(twin, name)
        except qt.QueryError as exc:
            raise SystemExit(f"❌ FAIL: query frame {name}: {exc}")

        check(q["kind"] == f.get("kind"), f"{name}: kind mismatch")
        check(q["parent"] == f.get("parent"), f"{name}: parent mismatch")
        check(close(q["translation_m"], f["translation_m"], 1e-9), f"{name}: local translation mismatch")
        check(close(q["rotation_rpy_deg"], f["rotation_rpy_deg"], 1e-9), f"{name}: local rpy mismatch")
        check(q["frame_chain"][0] == name, f"{name}: chain must start at the frame")
        check(q["frame_chain"][-1] == "wgs84", f"{name}: chain must end at wgs84")

        # world pose vs the independent composition
        wpos, wrpy = compose_pose(frames_index, name)
        check(close(q["world_position_m"], wpos, 1e-3), f"{name}: world position mismatch")
        check(close(q["world_rpy_deg"], wrpy, 1e-3), f"{name}: world rotation mismatch")

        # tf2 flag must agree with tf2_tree.json
        if name in tf2_index:
            check(
                q["tf2_static"] == bool(tf2_index[name].get("is_static")),
                f"{name}: tf2 static/dynamic flag mismatch",
            )
        else:
            check(q["tf2_static"] is None, f"{name}: expected no tf2 entry, got {q['tf2_static']}")

        check(q["twin_version"] == manifest["twin_version"], f"{name}: twin_version mismatch")
        check(q["spec_hash"] == twin["spec_hash"], f"{name}: spec_hash mismatch")

    ok(f"all {len(frames_list)} frames answer correctly (parent, local + world pose, tf2 flag)")

    # 5) every string must answer correctly
    registry_strings = sorted({p["string"] for p in registry_panels})
    check(
        len(registry_strings) == int(spec["strings"]["count"]),
        f"registry has {len(registry_strings)} strings, spec says {spec['strings']['count']}",
    )

    for sid in registry_strings:
        try:
            q = qt.query_string(twin, sid)
        except qt.QueryError as exc:
            raise SystemExit(f"❌ FAIL: query string {sid}: {exc}")

        subset = [p for p in registry_panels if p["string"] == sid]
        rows: list[str] = []
        for p in subset:
            if p["row"] not in rows:
                rows.append(p["row"])
        first = subset[0]

        check(q["panels"] == [p["panel_id"] for p in subset], f"{sid}: panel list mismatch")
        check(q["panel_count"] == len(subset), f"{sid}: panel count mismatch")
        check(q["rows"] == rows, f"{sid}: row list mismatch")
        check(q["combiner"] == first["combiner"], f"{sid}: combiner mismatch")
        check(q["disconnect"] == first["disconnect"], f"{sid}: disconnect mismatch")
        check(q["inverter"] == first["inverter"], f"{sid}: inverter mismatch")
        check(q["twin_version"] == manifest["twin_version"], f"{sid}: twin_version mismatch")
        check(q["spec_hash"] == twin["spec_hash"], f"{sid}: spec_hash mismatch")

    ok(f"all {len(registry_strings)} strings answer correctly ({', '.join(registry_strings)})")

    # 6) unknown ids must be refused, never answered
    for fn, bad in (
        (qt.query_panel, "P-9999"),
        (qt.query_frame, "NO-SUCH-FRAME"),
        (qt.query_string, "S-99"),
    ):
        try:
            fn(twin, bad)
            check(False, f"unknown {bad!r} was answered instead of refused")
        except qt.QueryError:
            pass
    ok("unknown panel / frame / string are refused cleanly")

    # 7) the CLI: --json must equal the in-process answer, bad ids exit 1
    def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
        """Run query_twin.py with these arguments and capture stdout/stderr."""
        return subprocess.run(
            [sys.executable, str(QUERY), *args],
            capture_output=True,
            text=True,
        )

    r = run_cli("--panel", "P-0021", "--json")
    check(r.returncode == 0, f"--panel P-0021 --json failed: {r.stdout}{r.stderr}")
    check(
        json.loads(r.stdout) == qt.query_panel(twin, "P-0021"),
        "--json panel answer differs from the in-process answer",
    )

    r = run_cli("--frame", "TH-01", "--json")
    check(r.returncode == 0, f"--frame TH-01 --json failed: {r.stdout}{r.stderr}")
    check(
        json.loads(r.stdout) == qt.query_frame(twin, "TH-01"),
        "--json frame answer differs from the in-process answer",
    )

    r = run_cli("--string", "S-01", "--json")
    check(r.returncode == 0, f"--string S-01 --json failed: {r.stdout}{r.stderr}")
    check(
        json.loads(r.stdout) == qt.query_string(twin, "S-01"),
        "--json string answer differs from the in-process answer",
    )

    r = run_cli("--panel", "P-9999")
    check(r.returncode == 1, f"unknown panel should exit 1, got {r.returncode}")
    check(r.stdout.startswith("FATAL:"), f"unknown panel should print a FATAL line, got: {r.stdout!r}")

    ok("CLI works: --json matches the in-process answer, unknown id exits 1 with FATAL")

    # 8) determinism — the same question twice must give the same answer
    check(
        qt.query_panel(twin, "P-0001") == qt.query_panel(twin, "P-0001"),
        "query_panel is not deterministic",
    )
    ok("same query twice gives the same answer (deterministic)")

    # 9) the gate: a changed spec and a drifted artifact must both be refused
    # --- 9a: fake a manifest whose sha256 for frames.yaml is wrong ---
    bad_manifest = json.loads(json.dumps(manifest))
    for art in bad_manifest["artifacts"]:
        if art["path"] == "config/frames.yaml":
            art["sha256"] = "0" * 64
    with tempfile.TemporaryDirectory() as td:
        bogus = Path(td) / "twin_manifest.json"
        bogus.write_text(json.dumps(bad_manifest), encoding="utf-8")
        original_manifest = qt.MANIFEST
        qt.MANIFEST = bogus
        try:
            qt.load_twin()
            check(False, "a drifted artifact was not refused")
        except qt.QueryError as exc:
            check("drifted" in str(exc).lower(), f"unexpected drift error: {exc}")
        finally:
            qt.MANIFEST = original_manifest

    # --- 9b: fake a spec with one extra key, so the fingerprint changes ---
    with tempfile.TemporaryDirectory() as td:
        changed = dict(spec)
        changed["tampered_for_test"] = True
        bogus = Path(td) / "site_spec.yaml"
        bogus.write_text(yaml.safe_dump(changed), encoding="utf-8")
        original_spec = qt.SPEC
        qt.SPEC = bogus
        try:
            qt.load_twin()
            check(False, "a changed spec was not refused")
        except qt.QueryError as exc:
            check("spec/lock mismatch" in str(exc), f"unexpected lock error: {exc}")
        finally:
            qt.SPEC = original_spec

    ok("query refuses a changed spec and a drifted artifact")

    # 10) summary
    print()
    print(
        f"✔ TWIN QUERY VERIFIED — twin {manifest['twin_version']} "
        f"(spec {manifest['spec_version']}, {len(registry_panels)} panels, "
        f"{len(frames_list)} frames, {len(registry_strings)} strings)"
    )


if __name__ == "__main__":
    main()