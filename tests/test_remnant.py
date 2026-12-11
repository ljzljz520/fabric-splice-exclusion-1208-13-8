"""End-to-end tests for the remnant-roll usability review."""

from __future__ import annotations

import json
import math
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from python import native, remnant, remnant_reference, review
from python.remnant import (
    LEDGER_RECORDS,
    MIN_COMMITTABLE_MM,
    N_MEASURED_ROLLS,
    Gap,
    RemnantRoll,
    Seam,
    apply_records,
    build_measured_remnants,
    build_roll_records,
    ledger_counts,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")

ENDPOINT_TOL_MM = 1.0      # contract: both interval ends within 1 mm
AREA_TOL_MM2 = 0.01
NATIVE_TIME_SHARE = 0.25   # native recompute <= 1/4 of the reference
TABLE_BUDGET_MS = 900.0    # first review table on two cores


def _native_usable(roll):
    xy, offsets = roll.flat_zone_arrays()
    usable, blocked, area = native.roll_review(
        xy, offsets, roll.measured_length_mm, roll.width_mm
    )
    return usable, blocked, area


def _reference_usable(roll):
    return remnant_reference.usable_spans(
        roll.zones(), roll.measured_length_mm, roll.width_mm
    )


class MeasuredRollBoundaryTests(unittest.TestCase):
    """The 20 measured remnant rolls calibrate interval boundaries: every
    usable span's start and end must each agree within 1 mm."""

    def test_twenty_measured_rolls_exist(self) -> None:
        rolls = build_measured_remnants()
        self.assertEqual(len(rolls), N_MEASURED_ROLLS)
        ids = [r.roll_id for r in rolls]
        self.assertEqual(len(set(ids)), N_MEASURED_ROLLS)
        for r in rolls:
            self.assertGreater(r.measured_length_mm, 0.0)
            self.assertGreaterEqual(len(r.seams), 2)
            self.assertGreaterEqual(len(r.gaps), 1)

    def test_interval_ends_under_1mm_on_all_20_rolls(self) -> None:
        max_start_err = 0.0
        max_end_err = 0.0
        n_spans = 0
        for roll in build_measured_remnants():
            usable_n, _, _ = _native_usable(roll)
            usable_r, _ = _reference_usable(roll)
            self.assertEqual(
                len(usable_n), len(usable_r),
                f"{roll.roll_id}: span count differs",
            )
            n_spans += len(usable_n)
            for (a, b), (c, d) in zip(usable_n, usable_r):
                max_start_err = max(max_start_err, abs(a - c))
                max_end_err = max(max_end_err, abs(b - d))
        self.assertGreater(n_spans, 0)
        self.assertLess(max_start_err, ENDPOINT_TOL_MM)
        self.assertLess(max_end_err, ENDPOINT_TOL_MM)

    def test_occupancy_area_and_footprint_match_reference(self) -> None:
        for roll in build_measured_remnants():
            zones = roll.zones()
            occs = native.roll_occupancy(
                zones, roll.measured_length_mm, roll.width_mm
            )
            ref_occs = remnant_reference.zone_occupancy(
                zones, roll.measured_length_mm, roll.width_mm
            )
            self.assertEqual(len(occs), len(ref_occs))
            for occ, (zid, rx0, rx1, rarea) in zip(occs, ref_occs):
                self.assertEqual(occ.zone_id, zid)
                self.assertAlmostEqual(occ.area, rarea, delta=AREA_TOL_MM2)
                if rarea > 0.0:
                    self.assertLess(abs(occ.x0 - rx0), ENDPOINT_TOL_MM)
                    self.assertLess(abs(occ.x1 - rx1), ENDPOINT_TOL_MM)

    def test_saved_dataset_matches_generator(self) -> None:
        path = os.path.join(DATA_DIR, "remnant20.json")
        self.assertTrue(os.path.isfile(path))
        with open(path, encoding="utf-8") as fh:
            saved = json.load(fh)
        generated = remnant.dataset_dict(build_measured_remnants())
        self.assertEqual(saved["name"], generated["name"])
        self.assertEqual(saved["seed"], generated["seed"])
        self.assertEqual(saved["rolls"], generated["rolls"])


class SweptWidthBillingTests(unittest.TestCase):
    """Billing follows the material width the diagonal seam actually sweeps,
    never an idealised straight rectangle."""

    def test_single_seam_billed_by_actual_swept_width(self) -> None:
        length, width = 40_000.0, 1_600.0
        half_width = 10.0
        roll = RemnantRoll(
            roll_id="RB-T",
            measured_length_mm=length,
            width_mm=width,
            seams=[Seam(center_x=20_000.0, half_width=half_width)],
        )
        zones = roll.zones()
        (occ,) = native.roll_occupancy(zones, length, width)
        angle = math.radians(30.0)
        expected_area = 2.0 * half_width * (width / math.sin(angle))
        expected_span = (
            width / math.tan(angle) + 2.0 * half_width / math.sin(angle)
        )
        ideal_rect_area = 2.0 * half_width * width
        self.assertAlmostEqual(occ.area, expected_area, delta=1e-6)
        self.assertAlmostEqual(occ.x1 - occ.x0, expected_span, delta=1e-6)
        # The actual swept area is 1/sin(30°) = 2x the ideal rectangle.
        self.assertAlmostEqual(occ.area / ideal_rect_area, 2.0, places=9)

        usable, blocked, swept = _native_usable(roll)
        self.assertAlmostEqual(swept, expected_area, delta=1e-6)
        self.assertEqual(len(blocked), 1)
        self.assertAlmostEqual(
            blocked[0].x1 - blocked[0].x0, expected_span, delta=1e-6
        )

    def test_seam_clipped_by_measured_length(self) -> None:
        # A seam centred near the roll head: the re-measured length clips
        # its footprint, and billing must follow the clipped material.
        length, width = 2_000.0, 1_600.0
        roll = RemnantRoll(
            roll_id="RB-C",
            measured_length_mm=length,
            width_mm=width,
            seams=[Seam(center_x=100.0)],
        )
        zones = roll.zones()
        (occ_n,) = native.roll_occupancy(zones, length, width)
        (occ_r,) = remnant_reference.zone_occupancy(zones, length, width)
        self.assertAlmostEqual(occ_n.area, occ_r[3], delta=AREA_TOL_MM2)
        self.assertGreaterEqual(occ_n.x0, 0.0)
        self.assertLessEqual(occ_n.x1, length)


class RejectionReasonTests(unittest.TestCase):
    """Sub-standard returned segments carry explicit rejection reasons."""

    def _crafted_roll(self) -> RemnantRoll:
        return RemnantRoll(
            roll_id="RB-R",
            measured_length_mm=10_000.0,
            width_mm=1_600.0,
            seams=[Seam(center_x=3_000.0), Seam(center_x=6_111.0)],
            gaps=[Gap(8_000.0, 0.0, 8_600.0, 1_600.0)],
        )

    def test_short_spans_rejected_with_explicit_reasons(self) -> None:
        rv = review.review_roll(self._crafted_roll())
        self.assertEqual(len(rv.rejected), 2)
        first, second = rv.rejected
        self.assertAlmostEqual(first.x1 - first.x0, 299.8, delta=0.2)
        self.assertAlmostEqual(second.x1 - second.x0, 483.4, delta=0.2)
        for span, left, right in (
            (first, "接缝#1", "接缝#2"),
            (second, "接缝#2", "缺口#1"),
        ):
            self.assertIn(f"{span.x1 - span.x0:.1f}mm", span.reason)
            self.assertIn(f"{MIN_COMMITTABLE_MM:.0f}mm", span.reason)
            self.assertIn(left, span.reason)
            self.assertIn(right, span.reason)

    def test_committable_spans_clear_minimum(self) -> None:
        rv = review.review_roll(self._crafted_roll())
        self.assertEqual(len(rv.committable), 2)
        for a, b in rv.committable:
            self.assertGreaterEqual(b - a, MIN_COMMITTABLE_MM)

    def test_roll_without_committable_gets_note(self) -> None:
        roll = RemnantRoll(
            roll_id="RB-Z",
            measured_length_mm=500.0,
            width_mm=1_600.0,
            seams=[],
            gaps=[],
        )
        rv = review.review_roll(roll)
        self.assertEqual(rv.committable, [])
        self.assertTrue(rv.note)


class LedgerReconciliationTests(unittest.TestCase):
    """With 100k change records stacked in, every committable interval is
    cross-checked against the segment-by-segment reference, and the native
    recompute stays within a quarter of the reference's time."""

    def _build_post_ledger_rolls(self):
        rolls = build_measured_remnants()
        counts = ledger_counts(LEDGER_RECORDS, len(rolls))
        self.assertEqual(sum(counts), LEDGER_RECORDS)
        for i, roll in enumerate(rolls):
            apply_records(
                roll, build_roll_records(remnant.REVIEW_SEED, i, roll, counts[i])
            )
        return rolls

    def test_committable_intervals_reconciled_after_100k_records(self) -> None:
        rolls = self._build_post_ledger_rolls()
        total_records = sum(r.n_records for r in rolls)
        self.assertEqual(total_records, LEDGER_RECORDS)

        max_start_err = 0.0
        max_end_err = 0.0
        n_committable = 0
        t0 = time.perf_counter()
        native_out = [_native_usable(roll) for roll in rolls]
        native_ms = (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        ref_out = [_reference_usable(roll) for roll in rolls]
        ref_ms = (time.perf_counter() - t0) * 1000.0

        for roll, (usable_n, _, _), (usable_r, _) in zip(
            rolls, native_out, ref_out
        ):
            self.assertEqual(
                len(usable_n), len(usable_r),
                f"{roll.roll_id}: usable span count differs after ledger",
            )
            comm_n = [
                s for s in usable_n
                if s[1] - s[0] >= MIN_COMMITTABLE_MM
            ]
            comm_r = [
                s for s in usable_r
                if s[1] - s[0] >= MIN_COMMITTABLE_MM
            ]
            self.assertEqual(
                len(comm_n), len(comm_r),
                f"{roll.roll_id}: committable count differs",
            )
            n_committable += len(comm_n)
            for (a, b), (c, d) in zip(comm_n, comm_r):
                max_start_err = max(max_start_err, abs(a - c))
                max_end_err = max(max_end_err, abs(b - d))

        self.assertGreater(n_committable, 0)
        self.assertLess(max_start_err, ENDPOINT_TOL_MM)
        self.assertLess(max_end_err, ENDPOINT_TOL_MM)
        self.assertLessEqual(
            native_ms,
            ref_ms * NATIVE_TIME_SHARE,
            f"native recompute {native_ms:.1f} ms exceeds a quarter of the "
            f"reference {ref_ms:.1f} ms",
        )


class FirstTableLatencyTests(unittest.TestCase):
    """Dual-core summary of 100k requisition records: the first inventory
    review table must be readable within 900 ms."""

    def test_first_review_table_under_900ms(self) -> None:
        saved_affinity = None
        try:
            saved_affinity = os.sched_getaffinity(0)
            os.sched_setaffinity(0, {0, 1})
        except (AttributeError, OSError):
            pass
        try:
            t0 = time.perf_counter()
            table = review.summarize_review_table()
            wall_ms = (time.perf_counter() - t0) * 1000.0
        finally:
            if saved_affinity is not None:
                os.sched_setaffinity(0, saved_affinity)

        self.assertLess(wall_ms, TABLE_BUDGET_MS)
        self.assertLess(table["build_ms"], TABLE_BUDGET_MS)
        self.assertEqual(table["roll_count"], N_MEASURED_ROLLS)
        self.assertEqual(table["records_total"], LEDGER_RECORDS)
        self.assertEqual(len(table["rolls"]), N_MEASURED_ROLLS)
        total_records = sum(r["records"] for r in table["rolls"])
        self.assertEqual(total_records, LEDGER_RECORDS)
        # The table is readable: every row carries committable intervals
        # and rejected segments with explicit reasons.
        for row in table["rolls"]:
            for span in row["committable"]:
                self.assertEqual(len(span), 2)
                self.assertGreaterEqual(
                    span[1] - span[0], MIN_COMMITTABLE_MM - 0.01
                )
            for rej in row["rejected"]:
                self.assertTrue(rej["reason"])
        self.assertGreater(
            sum(len(r["committable"]) for r in table["rolls"]), 0
        )
        self.assertGreater(
            sum(len(r["rejected"]) for r in table["rolls"]), 0
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
