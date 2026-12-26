#!/usr/bin/env python3
"""query_sim.py — micro-step 2.8: the simulation's query interface.

Answers what the simulated block reported at a tick — read from the produced
stream files (never recomputed). Locks are verified first; drifted stream
headers are refused.

  query_sim.py --tick 300
  query_sim.py --camera TH-01 --panel P-0021 --tick 300
  ... add --json for machine-readable output
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

# --- make the shared modules importable ---
for sub in ("09_coverage", "10_sim_spec", "12_sim_thermal"):
    sys.path.insert(0, str(ROOT / "scripts" / sub))

import build_thermal_stream as th

OUT = ROOT / "sim" / "out"

STREAM_FILES = {
    "thermal": ("thermal", "index.jsonl"),
    "rgb": ("rgb", "index.jsonl"),
    "lidar": ("lidar", "index.jsonl"),
    "radar": ("radar", "detections.jsonl"),
    "weather": ("weather", "weather.jsonl"),
    "inverter_telemetry": ("inverter", "telemetry.jsonl"),
}


def abort(msg: str) -> None:
    """Print one error line and stop with a failure exit code."""
    print(f"❌ {msg}")
    sys.exit(1)


def _jsonl(path: Path) -> list:
    """Load a JSONL file into a list of dicts."""
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


class SimQuery:
    """Read-only query over the produced streams + truth, locks verified."""

    def __init__(self):
        self.ctx = th.load_inputs()
        self.sim_spec = self.ctx["sim_spec"]
        self.site_spec = self.ctx["site_spec"]
        self.clock = self.ctx["clock"]
        self.poses = self.ctx["poses"]
        self.sim_lock = self.ctx["sim_lock"]

        # --- load every stream file and refuse stale headers ---
        self.data = {}
        sc = self.sim_spec["stream_contract"]["streams"]
        stream_files = {fam: (c["dir"], c["index"]) for fam, c in sc.items()}
        for fam, (sub, fname) in stream_files.items():
            p = OUT / sub / fname
            if not p.exists():
                abort(f"missing stream file {p.relative_to(ROOT)} — build the streams first")
            objs = _jsonl(p)
            header, rows = objs[0], objs[1:]
            if header.get("sim_spec_hash") != self.sim_lock["hash"]:
                abort(f"{sub}/{fname}: header sim hash != lock (stale stream)")
            self.data[fam] = (header, rows)

        # --- the streams must encode the current truth file (truth_hash) ---
        self.truth_hash = th.truth_file_hash()
        for fam, (header, _rows) in self.data.items():
            if header.get("truth_hash") != self.truth_hash:
                abort(f"{fam}: header truth_hash != sim/truth/truth.jsonl (stale stream)")

        # --- per-tick lookups ---
        self.frames_by_tick = {}
        for fam in ("thermal", "rgb", "lidar"):
            d = {}
            for rec in self.data[fam][1]:
                d.setdefault(int(rec["tick"]), []).append(rec)
            self.frames_by_tick[fam] = d
        self.by_tick = {
            "radar": {int(r["tick"]): r for r in self.data["radar"][1]},
            "weather": {int(r["tick"]): r for r in self.data["weather"][1]},
            "inverter_telemetry": {int(r["tick"]): r for r in self.data["inverter_telemetry"][1]},
        }

    # ---------- helpers ----------
    def check_tick(self, tick: int) -> None:
        """A tick must be inside the sim window."""
        if not (0 <= tick < self.clock.n_ticks):
            abort(f"tick {tick} outside the sim window 0..{self.clock.n_ticks - 1}")

    def events_at(self, tick: int) -> list:
        """Truth events active at this tick (half-open windows)."""
        return [e for e in self.ctx["truth"][1:] if e["start_tick"] <= tick < e["end_tick"]]

    # ---------- query 1: cross-stream snapshot ----------
    def snapshot(self, tick: int) -> dict:
        """What exists at this tick: active truth events + what each stream reported."""
        self.check_tick(tick)
        hour = self.clock.hour_of_day(tick)
        streams = {}
        for fam in ("thermal", "rgb", "lidar"):
            if tick in self.frames_by_tick[fam]:
                recs = self.frames_by_tick[fam][tick]
                sensors = sorted(r.get("camera", r.get("sensor")) for r in recs)
                streams[fam] = {"samples": len(recs), "sensors": sensors}
        if tick in self.by_tick["radar"]:
            dets = self.by_tick["radar"][tick]["detections"]
            clutter = self.data["radar"][0]["clutter_count"]
            streams["radar"] = {"detections": len(dets), "intruder": len(dets) > clutter}
        if tick in self.by_tick["weather"]:
            streams["weather"] = self.by_tick["weather"][tick]["channels"]
        if tick in self.by_tick["inverter_telemetry"]:
            streams["inverter_telemetry"] = self.by_tick["inverter_telemetry"][tick]["channels"]
        return {
            "tick": tick,
            "t": self.clock.seconds(tick),
            "hour": round(hour, 6),
            "events": [{"event_id": e["event_id"], "class": e["class"],
                        "panel": e.get("panel"), "signature": e["signature"]}
                       for e in self.events_at(tick)],
            "streams": streams,
            "degradations": [d for d in self.sim_spec.get("degradations", [])
                    if int(d["start_s"]) <= tick * self.clock.tick_s
                    < int(d["start_s"]) + int(d["duration_s"])],
            "dataset_fingerprint": th.dataset_fingerprint(self.sim_spec, self.sim_lock["hash"]),
            "truth_hash": self.truth_hash,
        }

    # ---------- query 2: what one camera saw of one panel ----------
    def camera_panel(self, camera: str, panel: str, tick: int) -> dict:
        """What `camera` recorded for `panel`'s centre at `tick` (temperature or RGB)."""
        self.check_tick(tick)
        if camera in self.site_spec["sensors"]["thermal"]:
            fam = "thermal"
        elif camera in self.site_spec["sensors"]["rgb"]:
            fam = "rgb"
        else:
            abort(f"unknown camera {camera}")
        intr = self.site_spec["sensors"]["intrinsics"][fam]
        panels = self.ctx["baselines"]["baselines"]
        if panel not in panels:
            abort(f"unknown panel {panel}")
        frac = self.ctx["coverage"]["cameras"][camera]["coverage"].get(panel)
        if not frac:
            abort(f"{camera} does not see {panel} (not in the coverage map)")
        interval = int(self.sim_spec["sampling_interval_s"][fam])
        if tick % interval != 0:
            abort(f"{fam} is sampled every {interval} s — tick {tick} has no frame")
        rec = next((r for r in self.frames_by_tick[fam].get(tick, []) if r["camera"] == camera), None)
        if rec is None:
            abort(f"no {fam} frame for {camera} at tick {tick}")

        # --- project the panel centre and read that pixel ---
        L, Wd = [float(v) for v in self.site_spec["array"]["panel"]["dims_m"]]
        W, H = [int(v) for v in intr["resolution_px"]]
        t, r = self.poses[panel]
        centre = np.array(t) + np.array(r) @ np.array([L / 2.0, Wd / 2.0, 0.0])
        cam = th.camera_basis(self.poses[camera])
        proj = th.project(cam, intr, centre, W, H)
        px, py = proj
        if px is None or not (0 <= px < W and 0 <= py < H):
            abort(f"panel centre of {panel} projects outside the {camera} image")
        frame = np.load(OUT / rec["file"])
        val = frame[int(round(py)), int(round(px))]

        hour = self.clock.hour_of_day(tick)
        base = th.interp(panels[panel]["curve"], "expected_panel_c", hour)
        evs = [e["event_id"] for e in self.events_at(tick) if e.get("panel") == panel]
        out = {
            "camera": camera, "panel": panel, "tick": tick, "hour": round(hour, 6),
            "coverage": frac, "pixel": [int(round(px)), int(round(py))],
            "file": rec["file"], "baseline_c": round(base, 3), "events": evs,
        }
        if fam == "thermal":
            out["value_c"] = round(float(val), 3)
        else:
            out["value_rgb"] = [int(v) for v in val]
        return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tick", type=int, required=True)
    ap.add_argument("--camera", default=None)
    ap.add_argument("--panel", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if (args.camera is None) != (args.panel is None):
        abort("give both --camera and --panel, or neither")

    q = SimQuery()
    if args.camera:
        res = q.camera_panel(args.camera, args.panel, args.tick)
        if args.json:
            print(json.dumps(res, indent=2))
            return
        print(f"{res['camera']} sees {res['panel']} at tick {res['tick']}  ({res['hour']:.4f} h)")
        print(f"  coverage : {res['coverage']}")
        print(f"  pixel    : {res['pixel']}  ({res['file']})")
        print(f"  baseline : {res['baseline_c']} °C")
        if "value_c" in res:
            print(f"  value    : {res['value_c']} °C")
        else:
            print(f"  value    : rgb {res['value_rgb']}")
        print(f"  events   : {res['events'] or '— clean'}")
        return

    snap = q.snapshot(args.tick)
    if args.json:
        print(json.dumps(snap, indent=2))
        return
    print(f"tick {snap['tick']}  t={snap['t']} s  {snap['hour']:.4f} h")
    if snap["events"]:
        for e in snap["events"]:
            print(f"  event : {e['event_id']} {e['class']} {e.get('panel') or ''}")
    else:
        print("  events: clean")
    for fam, v in snap["streams"].items():
        print(f"  {fam}: {v}")


if __name__ == "__main__":
    main()