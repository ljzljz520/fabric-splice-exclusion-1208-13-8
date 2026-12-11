"""Remnant-roll usability review: domain model and deterministic datasets.

A remnant roll returned from the workshop carries three kinds of occupancy:
  * historical splice-seam positions (diagonal seams, each sweeping its own
    actual material width along the roll, never an idealised rectangle);
  * gaps cut out by earlier orders (rectangular, full- or partial-width);
  * the re-measured roll length taken at return (change records may only
    shorten it, never extend it).

The review combines all three through the native occupancy query: every
forbidden zone is clipped against the roll rectangle [0, measured] x
[0, width], yielding its actual occupied interval and swept area. Merging
the occupied intervals gives the continuous usable spans that may still be
committed to new orders.
"""

from __future__ import annotations

import array
import json
import math
import os
from dataclasses import dataclass, field

from .geometry import Point, Polygon
from .scenario import DeterministicRng

ROLL_WIDTH_MM = 1_600.0
SEAM_ANGLE_DEG = 30.0
SEAM_HALF_WIDTH_MM = 10.0
MIN_COMMITTABLE_MM = 800.0
N_MEASURED_ROLLS = 20
LEDGER_RECORDS = 100_000
REVIEW_SEED = 20261211

KIND_CUT = 0
KIND_REMEASURE = 1
KIND_SEAM = 2


def seam_strip_xy(
    center_x: float, width_mm: float, angle_deg: float, half_width: float
) -> list[float]:
    """Interleaved xy of the diagonal seam forbidden strip.

    The strip runs at `angle_deg` across the roll with the given
    perpendicular half-width; its intersection with the roll is the material
    the seam actually sweeps (wider than any idealised straight rectangle).
    """
    a = math.radians(angle_deg)
    dx, dy = math.cos(a), math.sin(a)
    nx, ny = -dy, dx
    cy = width_mm * 0.5
    half_length = width_mm * 1.5
    p1x, p1y = center_x - dx * half_length, cy - dy * half_length
    p2x, p2y = center_x + dx * half_length, cy + dy * half_length
    return [
        p1x + nx * half_width, p1y + ny * half_width,
        p2x + nx * half_width, p2y + ny * half_width,
        p2x - nx * half_width, p2y - ny * half_width,
        p1x - nx * half_width, p1y - ny * half_width,
    ]


def seam_strip_polygon(
    center_x: float, width_mm: float, angle_deg: float, half_width: float
) -> Polygon:
    v = seam_strip_xy(center_x, width_mm, angle_deg, half_width)
    return [Point(v[0], v[1]), Point(v[2], v[3]),
            Point(v[4], v[5]), Point(v[6], v[7])]


@dataclass(frozen=True)
class Seam:
    center_x: float
    angle_deg: float = SEAM_ANGLE_DEG
    half_width: float = SEAM_HALF_WIDTH_MM


@dataclass(frozen=True)
class Gap:
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class RemnantRoll:
    roll_id: str
    measured_length_mm: float
    width_mm: float
    seams: list[Seam] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)
    book_length_mm: float = 0.0   # recorded length before remeasure records
    n_records: int = 0            # change records applied so far

    def __post_init__(self) -> None:
        if not self.book_length_mm:
            self.book_length_mm = self.measured_length_mm

    def zones(self) -> list[Polygon]:
        polys: list[Polygon] = [
            seam_strip_polygon(
                s.center_x, self.width_mm, s.angle_deg, s.half_width
            )
            for s in self.seams
        ]
        polys.extend(
            [Point(g.x0, g.y0), Point(g.x1, g.y0),
             Point(g.x1, g.y1), Point(g.x0, g.y1)]
            for g in self.gaps
        )
        return polys

    def flat_zone_arrays(self) -> tuple[array.array, array.array]:
        """Zone geometry marshalled straight into array.array buffers, ready
        for the zero-copy ctypes crossing of the native occupancy query."""
        xy = array.array("d")
        offsets = array.array("i", [0])
        extend = xy.extend
        for s in self.seams:
            extend(seam_strip_xy(
                s.center_x, self.width_mm, s.angle_deg, s.half_width
            ))
            offsets.append(len(xy) // 2)
        for g in self.gaps:
            extend((g.x0, g.y0, g.x1, g.y0, g.x1, g.y1, g.x0, g.y1))
            offsets.append(len(xy) // 2)
        return xy, offsets

    def zone_label(self, index: int) -> str:
        """Label of the zone at `index` in seams-then-gaps order, computed
        without materialising the whole label list."""
        if index < len(self.seams):
            return f"接缝#{index + 1}"
        return f"缺口#{index - len(self.seams) + 1}"


# ------------------------------------------------------------- datasets
def build_measured_remnants(
    seed: int = REVIEW_SEED, n_rolls: int = N_MEASURED_ROLLS
) -> list[RemnantRoll]:
    """The 20 measured remnant rolls used to calibrate interval boundaries.

    Regenerated from a fixed seed so the native kernel, the reference and
    the UI all see identical geometry.
    """
    rng = DeterministicRng(seed)
    rolls: list[RemnantRoll] = []
    for k in range(n_rolls):
        length = rng.uniform(8_000.0, 42_000.0)
        n_seams = 2 + rng.next_u32() % 6
        n_gaps = 1 + rng.next_u32() % 6
        seam_xs = sorted(
            rng.uniform(0.05 * length, 0.95 * length) for _ in range(n_seams)
        )
        seams = [Seam(center_x=x) for x in seam_xs]
        gaps: list[Gap] = []
        for _ in range(n_gaps):
            x0 = rng.uniform(0.0, length * 0.97)
            x1 = min(length, x0 + rng.uniform(100.0, 900.0))
            y0 = rng.uniform(0.0, ROLL_WIDTH_MM * 0.75)
            y1 = min(ROLL_WIDTH_MM, y0 + rng.uniform(150.0, ROLL_WIDTH_MM))
            gaps.append(Gap(x0, y0, x1, y1))
        rolls.append(
            RemnantRoll(
                roll_id=f"RB-{k + 1:02d}",
                measured_length_mm=length,
                width_mm=ROLL_WIDTH_MM,
                seams=seams,
                gaps=gaps,
            )
        )
    return rolls


# -------------------------------------------------------------- ledger
def ledger_counts(total: int, n_rolls: int) -> list[int]:
    """Deterministic per-roll record counts summing exactly to `total`."""
    base, rem = divmod(total, n_rolls)
    return [base + (1 if i < rem else 0) for i in range(n_rolls)]


def build_roll_records(
    seed: int, roll_index: int, roll: RemnantRoll, count: int
) -> list[tuple[int, float, float, float, float]]:
    """Change/requisition records for one roll.

    The stream depends only on (seed, roll_index), so any partition of the
    rolls reproduces identical records - this is what lets the dual-core
    summariser split rolls across workers without shipping the ledger.

    Record kinds: KIND_CUT(a=x0, b=x1, c=y0, d=y1) is a requisition cutout,
    KIND_REMEASURE(a=new length) only ever shortens the measured length,
    KIND_SEAM(a=center x) records a newly found historical splice seam.

    Requisitions arrive in time-ordered bursts: same-period cuts nibble
    consecutively at one hot region of the roll, so the ledger leaves a mix
    of long committable runs and sub-standard slivers instead of uniformly
    confetti-covered stock.
    """
    rng = DeterministicRng((seed + 7_919 * (roll_index + 1)) & 0xFFFFFFFF)
    length = roll.book_length_mm
    width = roll.width_mm
    records: list[tuple[int, float, float, float, float]] = []

    def cut_at(x0: float) -> None:
        w = rng.uniform(0.5, 3.0)
        y0 = rng.uniform(0.0, width * 0.7)
        y1 = min(width, y0 + rng.uniform(200.0, width))
        records.append((KIND_CUT, x0, min(length, x0 + w), y0, y1))

    n_cuts = int(count * 0.964)
    n_remeasure = int(count * 0.035)
    n_bursts = 3 + int(rng.uniform(0.0, 4.0))
    per_burst = n_cuts // n_bursts
    for _ in range(n_bursts):
        cursor = rng.uniform(0.02, 0.9) * length
        for _ in range(per_burst):
            cut_at(cursor)
            cursor = records[-1][2]
            if cursor >= length * 0.995:
                cursor = rng.uniform(0.02, 0.5) * length
            elif rng.uniform(0.0, 1.0) < 0.03:
                cursor += rng.uniform(0.0, 3.0)
    for _ in range(n_remeasure):
        records.append(
            (KIND_REMEASURE, rng.uniform(0.72, 0.995) * length, 0.0, 0.0, 0.0)
        )
    while len(records) < count:
        records.append(
            (KIND_SEAM, rng.uniform(0.02, 0.98) * length, 0.0, 0.0, 0.0)
        )
    return records


def apply_records(
    roll: RemnantRoll, records: list[tuple[int, float, float, float, float]]
) -> None:
    """Apply change records: cuts become gaps, remeasures only shorten the
    measured length, seam records add historical splice seams."""
    for kind, a, b, c, d in records:
        if kind == KIND_CUT:
            roll.gaps.append(Gap(a, c, b, d))
        elif kind == KIND_REMEASURE:
            if a < roll.measured_length_mm:
                roll.measured_length_mm = a
        else:
            roll.seams.append(Seam(a))
    roll.n_records += len(records)


# ------------------------------------------------------------- artifact
def dataset_dict(rolls: list[RemnantRoll]) -> dict:
    return {
        "name": "remnant-20",
        "seed": REVIEW_SEED,
        "rolls": [
            {
                "roll_id": r.roll_id,
                "measured_length_mm": r.measured_length_mm,
                "width_mm": r.width_mm,
                "seams": [
                    {
                        "center_x": s.center_x,
                        "angle_deg": s.angle_deg,
                        "half_width": s.half_width,
                    }
                    for s in r.seams
                ],
                "gaps": [
                    {"x0": g.x0, "y0": g.y0, "x1": g.x1, "y1": g.y1}
                    for g in r.gaps
                ],
            }
            for r in rolls
        ],
    }


def save_measured_dataset(path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(
            dataset_dict(build_measured_remnants()),
            fh,
            ensure_ascii=False,
            indent=1,
        )


if __name__ == "__main__":
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = os.path.join(root, "data", "remnant20.json")
    save_measured_dataset(out)
    print(f"wrote {out}")
