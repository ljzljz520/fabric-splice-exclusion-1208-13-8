"""Inventory review for remnant rolls: native occupancy -> commit table.

Every roll is audited through the native occupancy query (zones clipped to
the roll rectangle, actual swept intervals and areas). Usable spans at or
above the minimum committable length may be promised to new orders; shorter
spans are rejected with an explicit reason naming the bounding features.
The first review table summarises the full requisition ledger with a
dual-core worker pool.
"""

from __future__ import annotations

import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

from . import native
from .remnant import (
    LEDGER_RECORDS,
    MIN_COMMITTABLE_MM,
    N_MEASURED_ROLLS,
    REVIEW_SEED,
    RemnantRoll,
    apply_records,
    build_measured_remnants,
    build_roll_records,
    ledger_counts,
)


@dataclass(frozen=True)
class RejectedSpan:
    x0: float
    x1: float
    reason: str


@dataclass
class RollReview:
    roll_id: str
    book_length_mm: float
    measured_length_mm: float
    width_mm: float
    n_seams: int
    n_gaps: int
    n_records: int
    occupied_area_mm2: float        # actual swept material, native query
    ideal_rect_area_mm2: float      # naive ideal-rectangle figure (audit)
    usable: list[tuple[float, float]]
    committable: list[tuple[float, float]]
    rejected: list[RejectedSpan]
    note: str = ""

    @property
    def committable_total_mm(self) -> float:
        return sum(x1 - x0 for x0, x1 in self.committable)

    @property
    def utilisation(self) -> float:
        if self.measured_length_mm <= 0.0:
            return 0.0
        return self.committable_total_mm / self.measured_length_mm

    def to_row(self) -> dict:
        return {
            "roll_id": self.roll_id,
            "book_length_mm": round(self.book_length_mm, 1),
            "measured_length_mm": round(self.measured_length_mm, 1),
            "width_mm": round(self.width_mm, 1),
            "seams": self.n_seams,
            "gaps": self.n_gaps,
            "records": self.n_records,
            "occupied_area_mm2": round(self.occupied_area_mm2, 1),
            "ideal_rect_area_mm2": round(self.ideal_rect_area_mm2, 1),
            "committable": [
                [round(a, 2), round(b, 2)] for a, b in self.committable
            ],
            "committable_total_mm": round(self.committable_total_mm, 1),
            "utilisation": round(self.utilisation, 4),
            "rejected": [
                {"x0": round(r.x0, 2), "x1": round(r.x1, 2),
                 "reason": r.reason}
                for r in self.rejected
            ],
            "note": self.note,
        }


def review_roll(
    roll: RemnantRoll, min_committable: float = MIN_COMMITTABLE_MM
) -> RollReview:
    """Audit one remnant roll through the native occupancy query."""
    xy, offsets = roll.flat_zone_arrays()
    usable, blocked, occupied_area = native.roll_review(
        xy, offsets, roll.measured_length_mm, roll.width_mm
    )
    ideal_area = sum(
        2.0 * s.half_width * roll.width_mm for s in roll.seams
    ) + sum((g.x1 - g.x0) * (g.y1 - g.y0) for g in roll.gaps)

    left_of = {b.x1: b for b in blocked}
    right_of = {b.x0: b for b in blocked}
    committable: list[tuple[float, float]] = []
    rejected: list[RejectedSpan] = []
    for x0, x1 in usable:
        span = x1 - x0
        if span >= min_committable:
            committable.append((x0, x1))
            continue
        if x0 == 0.0:
            left = "卷首"
        else:
            left = f"{roll.zone_label(left_of[x0].z1)}占用区"
        if x1 == roll.measured_length_mm:
            right = "卷尾"
        else:
            right = f"{roll.zone_label(right_of[x1].z0)}占用区"
        rejected.append(
            RejectedSpan(
                x0,
                x1,
                f"连续可用长 {span:.1f}mm 低于最小可承诺 "
                f"{min_committable:.0f}mm；左邻{left}，右邻{right}",
            )
        )

    note = ""
    if not committable:
        note = (
            f"整卷无可承诺区间（实测卷长 {roll.measured_length_mm:.0f}mm，"
            f"最小可承诺 {min_committable:.0f}mm）"
        )
    return RollReview(
        roll_id=roll.roll_id,
        book_length_mm=roll.book_length_mm,
        measured_length_mm=roll.measured_length_mm,
        width_mm=roll.width_mm,
        n_seams=len(roll.seams),
        n_gaps=len(roll.gaps),
        n_records=roll.n_records,
        occupied_area_mm2=occupied_area,
        ideal_rect_area_mm2=ideal_area,
        usable=usable,
        committable=committable,
        rejected=rejected,
        note=note,
    )


# ------------------------------------------------------- ledger summary
def _partition(n_items: int, n_parts: int) -> list[list[int]]:
    base, rem = divmod(n_items, n_parts)
    parts: list[list[int]] = []
    start = 0
    for p in range(n_parts):
        size = base + (1 if p < rem else 0)
        if size:
            parts.append(list(range(start, start + size)))
        start += size
    return parts


def _summarize_partition(
    task: tuple[int, int, list[int], list[int]]
) -> list[tuple[int, dict]]:
    """Worker: rebuild its rolls and their ledger records from the shared
    seed (streams are per-roll deterministic), review them natively."""
    seed, n_rolls, indices, counts = task
    rolls = build_measured_remnants(seed=seed, n_rolls=n_rolls)
    rows: list[tuple[int, dict]] = []
    for idx in indices:
        roll = rolls[idx]
        apply_records(roll, build_roll_records(seed, idx, roll, counts[idx]))
        rows.append((idx, review_roll(roll).to_row()))
    return rows


def summarize_review_table(
    seed: int = REVIEW_SEED,
    n_rolls: int = N_MEASURED_ROLLS,
    total_records: int = LEDGER_RECORDS,
    workers: int = 2,
) -> dict:
    """Summarise the full requisition ledger into the first inventory
    review table. With workers=2 the rolls are split across a dual-core
    process pool; falls back to sequential when a pool cannot start."""
    t0 = time.perf_counter()
    counts = ledger_counts(total_records, n_rolls)
    tasks = [
        (seed, n_rolls, part, counts)
        for part in _partition(n_rolls, max(1, workers))
    ]

    rows_by_idx: dict[int, dict] = {}
    if len(tasks) > 1:
        try:
            with ProcessPoolExecutor(max_workers=len(tasks)) as pool:
                for part_rows in pool.map(_summarize_partition, tasks):
                    rows_by_idx.update(part_rows)
        except (OSError, RuntimeError):
            rows_by_idx = {}
    if not rows_by_idx:
        for task in tasks:
            rows_by_idx.update(_summarize_partition(task))

    rows = [rows_by_idx[i] for i in range(n_rolls)]
    build_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "name": "remnant-review",
        "roll_count": n_rolls,
        "records_total": sum(counts),
        "min_committable_mm": MIN_COMMITTABLE_MM,
        "workers": len(tasks),
        "build_ms": round(build_ms, 1),
        "rolls": rows,
    }
