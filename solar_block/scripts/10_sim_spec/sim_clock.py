#!/usr/bin/env python3
"""Shared simulation clock — the single time base every stream uses.

Reads solar_block/sim/sim_spec.yaml: turns a tick into sim seconds and
hour-of-day, and lists the ticks at which a stream samples.
"""
from pathlib import Path

import yaml

# --- project root: walk up until we find solar_block/config/site_spec.yaml ---
ROOT = next(p for p in Path(__file__).resolve().parents
            if (p / "solar_block" / "config" / "site_spec.yaml").exists()) / "solar_block"

SIM_SPEC_PATH = ROOT / "sim" / "sim_spec.yaml"


def load_sim_spec() -> dict:
    """Load the sim spec from disk."""
    return yaml.safe_load(SIM_SPEC_PATH.read_text())


def parse_hour(text: str) -> float:
    """'09:00' -> 9.0 (hour-of-day as a float)."""
    hh, mm = str(text).split(":")
    return int(hh) + int(mm) / 60.0


class SimClock:
    """Tick <-> sim time, driven by the clock block of the sim spec."""

    def __init__(self, sim_spec: dict):
        c = sim_spec["clock"]
        self.tick_s = int(c["tick_s"])
        self.duration_s = int(c["duration_s"])
        self.start_hour = parse_hour(c["start_hour"])
        self.n_ticks = self.duration_s // self.tick_s

    def seconds(self, tick: int) -> float:
        """Sim seconds since start for a tick."""
        return tick * self.tick_s

    def hour_of_day(self, tick: int) -> float:
        """Hour-of-day on the baseline day for a tick."""
        return self.start_hour + self.seconds(tick) / 3600.0

    def sample_ticks(self, interval_s: int) -> list[int]:
        """Ticks where a stream samples: 0, interval, 2*interval, ..."""
        interval_s = int(interval_s)
        if interval_s % self.tick_s != 0:
            raise ValueError(f"interval {interval_s}s is not a multiple of tick_s {self.tick_s}s")
        step = interval_s // self.tick_s
        return list(range(0, self.n_ticks, step))