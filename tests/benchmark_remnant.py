"""Remnant-roll review benchmark, on a deterministic 20-roll / 100,000-change
-record workload.

Checks:
  * reconciliation: after the full ledger is applied, every committable
    interval's start and end agree between the native occupancy query and
    the segment-by-segment reference within 1 mm;
  * native recompute total time <= 1/4 of the segment-by-segment reference
    (timed single-core, both engines single-threaded);
  * the first inventory review table (100k requisition records summarised
    across a dual-core worker pool) is readable within 900 ms.
"""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from python import native, remnant, remnant_reference, review
from python.remnant import (
    LEDGER_RECORDS,
    MIN_COMMITTABLE_MM,
    N_MEASURED_ROLLS,
    REVIEW_SEED,
    apply_records,
    build_measured_remnants,
    build_roll_records,
    ledger_counts,
)

ENDPOINT_TOL_MM = 1.0
NATIVE_TIME_SHARE = 0.25
TABLE_BUDGET_MS = 900.0


def _pin(cpus: set[int]) -> str:
    try:
        os.sched_setaffinity(0, cpus)
        return f"pinned to CPUs {sorted(os.sched_getaffinity(0))}"
    except (AttributeError, OSError) as exc:  # pragma: no cover - platform
        return f"affinity pin unavailable ({exc})"


def build_post_ledger_rolls():
    rolls = build_measured_remnants(seed=REVIEW_SEED, n_rolls=N_MEASURED_ROLLS)
    counts = ledger_counts(LEDGER_RECORDS, N_MEASURED_ROLLS)
    for i, roll in enumerate(rolls):
        apply_records(
            roll, build_roll_records(REVIEW_SEED, i, roll, counts[i])
        )
    return rolls, sum(counts)


def main() -> int:
    print("Building 20 measured remnant rolls + 100,000-record ledger "
          "(deterministic seed)...")
    t0 = time.perf_counter()
    rolls, n_records = build_post_ledger_rolls()
    build_ms = (time.perf_counter() - t0) * 1000.0
    n_zones = sum(len(r.seams) + len(r.gaps) for r in rolls)
    print(f"  {len(rolls)} rolls, {n_records:,} change records applied, "
          f"{n_zones:,} forbidden zones, build {build_ms:.1f} ms")

    # ---- reconciliation: every committable interval, both ends < 1 mm ----
    print("Reconciling all committable intervals against the "
          "segment-by-segment reference...")
    native_out = []
    for roll in rolls:
        xy, offsets = roll.flat_zone_arrays()
        native_out.append(
            native.roll_review(
                xy, offsets, roll.measured_length_mm, roll.width_mm
            )
        )
    ref_out = [
        remnant_reference.usable_spans(
            roll.zones(), roll.measured_length_mm, roll.width_mm
        )
        for roll in rolls
    ]
    max_start_err = 0.0
    max_end_err = 0.0
    n_committable = 0
    n_rejected = 0
    ok_reconcile = True
    for roll, (usable_n, _, _), (usable_r, _) in zip(
        rolls, native_out, ref_out
    ):
        if len(usable_n) != len(usable_r):
            print(f"  MISMATCH {roll.roll_id}: usable span count "
                  f"{len(usable_n)} != {len(usable_r)}")
            ok_reconcile = False
            continue
        comm_n = [s for s in usable_n
                  if s[1] - s[0] >= MIN_COMMITTABLE_MM]
        comm_r = [s for s in usable_r
                  if s[1] - s[0] >= MIN_COMMITTABLE_MM]
        n_committable += len(comm_n)
        n_rejected += len(usable_n) - len(comm_n)
        for (a, b), (c, d) in zip(comm_n, comm_r):
            max_start_err = max(max_start_err, abs(a - c))
            max_end_err = max(max_end_err, abs(b - d))
    print(f"  committable intervals: {n_committable}, "
          f"rejected segments: {n_rejected}")
    print(f"  max start error {max_start_err:.6f} mm, "
          f"max end error {max_end_err:.6f} mm")
    ok_reconcile = (
        ok_reconcile
        and max_start_err < ENDPOINT_TOL_MM
        and max_end_err < ENDPOINT_TOL_MM
    )
    if not ok_reconcile:
        print("FAIL: reconciliation broke; timing numbers are meaningless")
        return 2

    # ---- native recompute <= 1/4 of the segment-by-segment reference ----
    print(_pin({0}))
    print("Timing native recompute (all rolls, occupancy + spans)...")
    t0 = time.perf_counter()
    for roll in rolls:
        xy, offsets = roll.flat_zone_arrays()
        native.roll_review(
            xy, offsets, roll.measured_length_mm, roll.width_mm
        )
    native_ms = (time.perf_counter() - t0) * 1000.0
    print(f"  native total: {native_ms:.2f} ms")

    print("Timing segment-by-segment reference recompute (same workload)...")
    t0 = time.perf_counter()
    for roll in rolls:
        remnant_reference.usable_spans(
            roll.zones(), roll.measured_length_mm, roll.width_mm
        )
    ref_ms = (time.perf_counter() - t0) * 1000.0
    share = native_ms / ref_ms
    print(f"  reference total: {ref_ms:.2f} ms")
    print(f"  native share of reference: {share:.3f} "
          f"(budget <= {NATIVE_TIME_SHARE:.2f})")

    # ---- first review table within 900 ms on two cores ----
    print(_pin({0, 1}))
    print("Summarising 100,000 requisition records (dual-core pool) and "
          "rendering the first inventory review table...")
    t0 = time.perf_counter()
    table = review.summarize_review_table()
    wall_ms = (time.perf_counter() - t0) * 1000.0
    print(f"  first table: {wall_ms:.1f} ms wall "
          f"(reported build {table['build_ms']} ms, "
          f"{table['workers']} workers, "
          f"{table['records_total']:,} records, "
          f"{table['roll_count']} rolls)")

    ok_share = share <= NATIVE_TIME_SHARE
    ok_table = wall_ms < TABLE_BUDGET_MS
    print("-" * 64)
    print(f"interval ends < {ENDPOINT_TOL_MM:.0f} mm: "
          f"{'PASS' if ok_reconcile else 'FAIL'} "
          f"(start {max_start_err:.2e}, end {max_end_err:.2e} mm)")
    print(f"native <= 1/4 of reference: "
          f"{'PASS' if ok_share else 'FAIL'} "
          f"({native_ms:.1f} ms vs {ref_ms:.1f} ms, share {share:.3f})")
    print(f"first table < {TABLE_BUDGET_MS:.0f} ms dual-core: "
          f"{'PASS' if ok_table else 'FAIL'} ({wall_ms:.1f} ms)")
    return 0 if ok_reconcile and ok_share and ok_table else 1


if __name__ == "__main__":
    raise SystemExit(main())
