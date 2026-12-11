"""Reconciliation between the native kernel and the independent segment-by-
segment Python auditor.

The contract checked here:
  * the set of seam-hit piece ids is identical, no matter the submission order;
  * violation kinds and zone ids agree;
  * the first out-of-bounds point matches within 0.1 mm;
  * minimum distances match within a small floating-point tolerance.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from .geometry import EPS, Point, Polygon
from .native import NativeKernel
from .reference import (
    CheckResult,
    Piece,
    Zone,
    check_all as reference_check_all,
)

POINT_TOL_MM = 0.1
DIST_TOL_MM = 1e-6


@dataclass
class ReconciliationReport:
    piece_count: int
    order_runs: int
    hit_sets_equal: bool
    native_hit_ids: list[int]
    reference_hit_ids: list[int]
    mismatches: list[str]
    max_point_error_mm: float
    max_distance_error_mm: float

    @property
    def ok(self) -> bool:
        return (
            self.hit_sets_equal
            and not self.mismatches
            and self.max_point_error_mm < POINT_TOL_MM - EPS
        )


def _as_reference_pieces(
    polygons: list[Polygon], margins: list[float]
) -> list[Piece]:
    return [
        Piece(piece_id=i, polygon=list(poly), margin=m)
        for i, (poly, m) in enumerate(zip(polygons, margins))
    ]


def _as_zones(zones: list[Polygon]) -> list[Zone]:
    return [Zone(zone_id=i, polygon=list(z)) for i, z in enumerate(zones)]


def _point_error(a: Point | None, b: Point | None) -> float:
    if a is None or b is None:
        return 0.0 if a is b else float("inf")
    return max(abs(a.x - b.x), abs(a.y - b.y))


def compare_results(
    native_results: dict[int, object],
    reference_results: dict[int, CheckResult],
) -> tuple[list[str], float, float]:
    mismatches: list[str] = []
    max_point_error = 0.0
    max_dist_error = 0.0
    for pid, ref in sorted(reference_results.items()):
        nat = native_results[pid]
        if nat.violates != ref.violates:
            mismatches.append(
                f"piece {pid}: violation flag differs "
                f"(native={nat.violates}, reference={ref.violates})"
            )
            continue
        if nat.violates:
            # Violating pieces must agree on every detail: kind, seam and the
            # first out-of-bounds point within the 0.1 mm contract.
            if nat.kind != ref.kind:
                mismatches.append(
                    f"piece {pid}: kind differs "
                    f"(native={nat.kind}, reference={ref.kind})"
                )
            if nat.zone_id != ref.zone_id:
                mismatches.append(
                    f"piece {pid}: zone id differs "
                    f"(native={nat.zone_id}, reference={ref.zone_id})"
                )
            if ref.point is None and nat.point is not None:
                mismatches.append(
                    f"piece {pid}: reference has no point, native does"
                )
            else:
                perr = _point_error(nat.point, ref.point)
                max_point_error = max(max_point_error, perr)
                if perr >= POINT_TOL_MM:
                    mismatches.append(
                        f"piece {pid}: first out-of-bounds point differs by "
                        f"{perr:.6f} mm "
                        f"(native={nat.point}, reference={ref.point})"
                    )
            if nat.distance >= 0 and ref.distance >= 0:
                derr = abs(nat.distance - ref.distance)
                max_dist_error = max(max_dist_error, derr)
                if derr > DIST_TOL_MM:
                    mismatches.append(
                        f"piece {pid}: distance differs by {derr:.9f} mm"
                    )
        else:
            # Clean pieces: when both auditors measured a nearby zone, the
            # clearance numbers must agree. A native zone_id of -1 means the
            # zone sat outside the margin-expanded grid query box, in which
            # case there is nothing to reconcile.
            if nat.zone_id >= 0 and ref.zone_id >= 0:
                if nat.zone_id != ref.zone_id:
                    mismatches.append(
                        f"piece {pid}: clean-piece zone id differs "
                        f"(native={nat.zone_id}, reference={ref.zone_id})"
                    )
                derr = abs(nat.distance - ref.distance)
                max_dist_error = max(max_dist_error, derr)
                if derr > DIST_TOL_MM:
                    mismatches.append(
                        f"piece {pid}: clearance differs by {derr:.9f} mm"
                    )
    return mismatches, max_point_error, max_dist_error


def reconcile(
    zones: list[Polygon],
    polygons: list[Polygon],
    margins: list[float],
    order_runs: int = 3,
    seed: int = 9917,
    cell_size: float = 250.0,
) -> ReconciliationReport:
    ref_pieces = _as_reference_pieces(polygons, margins)
    ref_zones = _as_zones(zones)

    # Reference auditor: canonical order.
    reference_results = reference_check_all(ref_pieces, ref_zones)
    reference_hits = sorted(
        pid for pid, r in reference_results.items() if r.violates
    )

    rng = random.Random(seed)
    native_hit_sets: list[set[int]] = []
    all_mismatches: list[str] = []
    max_point_error = 0.0
    max_dist_error = 0.0

    for run in range(order_runs):
        order = list(range(len(polygons)))
        if run > 0:
            rng.shuffle(order)
        ordered_polys = [polygons[i] for i in order]
        ordered_margins = [margins[i] for i in order]

        # A fresh kernel per run counts preprocessing (grid build) every time.
        with NativeKernel(zones, cell_size=cell_size) as kernel:
            native_out = kernel.check_all(ordered_polys, ordered_margins)
        # Re-key back to logical piece ids; submission index must not matter.
        native_by_id = {
            order[idx]: result for idx, result in enumerate(native_out)
        }
        native_hits = {
            pid for pid, r in native_by_id.items() if r.violates
        }
        native_hit_sets.append(native_hits)

        mismatches, perr, derr = compare_results(
            native_by_id, reference_results
        )
        all_mismatches.extend(f"[run {run}] {m}" for m in mismatches)
        max_point_error = max(max_point_error, perr)
        max_dist_error = max(max_dist_error, derr)

    canonical_hits = set(reference_hits)
    hit_sets_equal = all(s == canonical_hits for s in native_hit_sets)
    return ReconciliationReport(
        piece_count=len(polygons),
        order_runs=order_runs,
        hit_sets_equal=hit_sets_equal,
        native_hit_ids=sorted(native_hit_sets[0]),
        reference_hit_ids=reference_hits,
        mismatches=all_mismatches,
        max_point_error_mm=max_point_error,
        max_distance_error_mm=max_dist_error,
    )
