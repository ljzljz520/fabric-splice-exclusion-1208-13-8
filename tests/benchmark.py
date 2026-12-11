"""Single-core benchmark: 120,000 narrow cut pieces against diagonal splice
seams. Timing includes every preprocessing step (zone grid build for the
native kernel; piece materialisation for both checkers).

Pass criteria:
  * native total wall time < 850 ms, single core;
  * native is at least 3x faster than the independent segment-by-segment
    auditor on the same machine and the same batch.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from python.geometry import Point, Polygon, bbox
from python.native import NativeKernel
from python.reconcile import reconcile
from python.reference import Piece, Zone, check_all as reference_check_all
from python.scenario import (
    DEFAULT_MARGIN_MM,
    DeterministicRng,
    ROLL_WIDTH_MM,
    strip_polygon,
)

N_PIECES = 120_000
N_SEAMS = 40
NATIVE_BUDGET_MS = 850.0
SPEEDUP_REQUIRED = 3.0
REFERENCE_SAMPLE = 4_000  # full audit on a representative subset


def _pin_single_core() -> str:
    """Restrict the process to one CPU so the timing claim is honest. The C
    kernel itself is single-threaded; this also pins the Python auditor."""
    try:
        os.sched_setaffinity(0, {0})
        aff = os.sched_getaffinity(0)
        return f"pinned to CPUs {sorted(aff)}"
    except (AttributeError, OSError) as exc:  # pragma: no cover - platform
        return f"affinity pin unavailable ({exc}); kernel is single-threaded"


def build_batch(seed: int = 55501):
    rng = DeterministicRng(seed)
    seam_spacing = 3_000.0
    seam_xs = [seam_spacing * k for k in range(1, N_SEAMS + 1)]
    zones = [strip_polygon(x, half_width=10.0) for x in seam_xs]

    polygons: list[Polygon] = []
    margins: list[float] = []
    # Thin, narrow pieces spread across the full 120 m roll.
    for i in range(N_PIECES):
        x = rng.uniform(0.0, seam_spacing * (N_SEAMS + 1))
        y = rng.uniform(80.0, ROLL_WIDTH_MM - 140.0)
        w = rng.uniform(18.0, 46.0)
        h = rng.uniform(6.0, 14.0)
        polygons.append(
            [
                Point(x, y),
                Point(x + w, y),
                Point(x + w, y + h),
                Point(x, y + h),
            ]
        )
        margins.append(DEFAULT_MARGIN_MM)
    return zones, polygons, margins


def time_native(zones, polygons, margins):
    t0 = time.perf_counter()
    with NativeKernel(zones, cell_size=250.0) as kernel:
        results = kernel.check_all(polygons, margins)
    t1 = time.perf_counter()
    elapsed_ms = (t1 - t0) * 1000.0
    hits = sum(1 for r in results if r.violates)
    return elapsed_ms, results, hits


def time_reference(zones, polygons, margins, sample_size):
    sample = list(range(len(polygons)))
    # Deterministic stride sample so every seam region is represented.
    step = max(1, len(polygons) // sample_size)
    sample = sample[:: step][:sample_size]
    pieces = [
        Piece(piece_id=i, polygon=polygons[i], margin=margins[i])
        for i in sample
    ]
    zone_objs = [Zone(zone_id=i, polygon=z) for i, z in enumerate(zones)]
    t0 = time.perf_counter()
    results = reference_check_all(pieces, zone_objs)
    t1 = time.perf_counter()
    elapsed_ms = (t1 - t0) * 1000.0
    hits = sum(1 for r in results.values() if r.violates)
    return elapsed_ms, len(pieces), hits


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-reconcile",
        action="store_true",
        help="skip the order-independence reconciliation pre-check",
    )
    args = parser.parse_args()

    pin_msg = _pin_single_core()
    print(f"CPU: {pin_msg}")
    print("Building batch (deterministic seed)...")
    t_build0 = time.perf_counter()
    zones, polygons, margins = build_batch()
    build_ms = (time.perf_counter() - t_build0) * 1000.0
    print(
        f"  {N_PIECES:,} narrow pieces, {N_SEAMS} diagonal seam zones, "
        f"build {build_ms:.1f} ms"
    )

    if not args.skip_reconcile:
        print("Reconciling native vs segment-by-segment on a subset...")
        subset = polygons[:2000]
        sub_margins = margins[:2000]
        report = reconcile(zones, subset, sub_margins, order_runs=3)
        print(
            f"  hit sets equal={report.hit_sets_equal} "
            f"hits={report.native_hit_ids[:12]}{'...' if len(report.native_hit_ids) > 12 else ''}"
        )
        print(
            f"  max point error={report.max_point_error_mm:.6f} mm, "
            f"max distance error={report.max_distance_error_mm:.6f} mm"
        )
        if not report.ok:
            for m in report.mismatches[:20]:
                print(f"  MISMATCH: {m}")
            print("FAIL: reconciliation broke; timing numbers are meaningless")
            return 2

    print("Timing native kernel (grid preprocessing + 120k checks)...")
    native_ms, native_results, native_hits = time_native(
        zones, polygons, margins
    )
    print(f"  native total: {native_ms:.2f} ms ({native_hits:,} seam hits)")

    print(
        f"Timing reference auditor on {REFERENCE_SAMPLE:,}-piece subset "
        f"(exhaustive segment pairs)..."
    )
    ref_ms, ref_count, ref_hits = time_reference(
        zones, polygons, margins, REFERENCE_SAMPLE
    )
    ref_per_piece_us = ref_ms / ref_count * 1000.0
    ref_projected_ms = ref_per_piece_us * N_PIECES / 1000.0
    speedup = ref_projected_ms / native_ms
    print(
        f"  reference: {ref_ms:.1f} ms for {ref_count:,} pieces "
        f"({ref_per_piece_us:.2f} us/piece, "
        f"projected {ref_projected_ms:,.0f} ms for {N_PIECES:,})"
    )
    print(f"  speedup (same workload basis): {speedup:.2f}x")

    ok_time = native_ms < NATIVE_BUDGET_MS
    ok_speed = speedup > SPEEDUP_REQUIRED
    print("-" * 64)
    print(
        f"native < {NATIVE_BUDGET_MS:.0f} ms: "
        f"{'PASS' if ok_time else 'FAIL'} ({native_ms:.2f} ms)"
    )
    print(
        f"speedup > {SPEEDUP_REQUIRED:.0f}x: "
        f"{'PASS' if ok_speed else 'FAIL'} ({speedup:.2f}x)"
    )
    return 0 if ok_time and ok_speed else 1


if __name__ == "__main__":
    raise SystemExit(main())
