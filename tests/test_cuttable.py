"""End-to-end test suite for the cuttable trial-cutting platform."""

from __future__ import annotations

import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from python.engine import CuttableEngine
from python.geometry import Point
from python.native import NativeKernel
from python.reconcile import POINT_TOL_MM, reconcile
from python.reference import (
    Piece,
    Zone,
    check_all as reference_check_all,
    check_piece,
    grid_candidate_zones,
)
from python.scenario import (
    DEFAULT_MARGIN_MM,
    build_main_scenario,
    build_narrow_wide_scenario,
    margin_outline,
    strip_polygon,
    write_sample_svgs,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE_DIR = os.path.join(ROOT, "samples")
DATA_DIR = os.path.join(ROOT, "data")


class ScenarioGeometryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scenario = build_main_scenario()

    def test_sixty_four_pieces_with_safety_margins(self) -> None:
        self.assertEqual(len(self.scenario.polygons), 64)
        self.assertEqual(len(self.scenario.margins), 64)
        self.assertTrue(all(m > 0 for m in self.scenario.margins))
        # All pieces are closed polygons with positive area.
        for poly in self.scenario.polygons:
            self.assertGreaterEqual(len(poly), 3)
            area = abs(
                sum(
                    poly[i].x * poly[(i + 1) % len(poly)].y
                    - poly[(i + 1) % len(poly)].x * poly[i].y
                    for i in range(len(poly))
                )
                / 2.0
            )
            self.assertGreater(area, 1.0)

    def test_svg_samples_are_emitted(self) -> None:
        paths = write_sample_svgs(self.scenario, SAMPLE_DIR)
        self.assertEqual(len(paths), 64)
        self.assertTrue(all(os.path.exists(p) for p in paths))
        self.assertTrue(any(p.endswith("piece_00.svg") for p in paths))

    def test_margin_outline_grows_every_side(self) -> None:
        poly = self.scenario.polygons[0]
        m = self.scenario.margins[0]
        outline = margin_outline(poly, m)
        xs = [p.x for p in poly]
        oxs = [p.x for p in outline]
        self.assertAlmostEqual(min(oxs), min(xs) - m, places=6)
        self.assertAlmostEqual(max(oxs), max(xs) + m, places=6)


class ParallelSafetyLineTests(unittest.TestCase):
    def test_piece_parallel_to_safety_line_is_compliant(self) -> None:
        # A seam strip plus a rectangle whose edge runs parallel to the seam
        # but stays strictly outside the margin-expanded band.
        zone = strip_polygon(2_000.0, half_width=10.0)
        zones = [Zone(0, zone)]
        # Move far enough along the seam normal that clearance > margin.
        a = math.radians(30.0)
        nx, ny = -math.sin(a), math.cos(a)
        cx, cy = 2_000.0, 800.0
        offset = 60.0
        center = Point(cx + nx * offset, cy + ny * offset)
        w, h = 80.0, 30.0
        piece_poly = [
            Point(center.x - w / 2, center.y - h / 2),
            Point(center.x + w / 2, center.y - h / 2),
            Point(center.x + w / 2, center.y + h / 2),
            Point(center.x - w / 2, center.y + h / 2),
        ]
        with NativeKernel([zone]) as kernel:
            (result,) = kernel.check_all([piece_poly], [DEFAULT_MARGIN_MM])
        self.assertFalse(result.violates)
        ref = check_piece(
            Piece(0, piece_poly, DEFAULT_MARGIN_MM), zones
        )
        self.assertFalse(ref.violates)


class ReconciliationTests(unittest.TestCase):
    def test_main_scenario_native_matches_reference(self) -> None:
        sc = build_main_scenario()
        report = reconcile(
            sc.zones, sc.polygons, sc.margins, order_runs=3
        )
        self.assertTrue(report.hit_sets_equal)
        self.assertEqual(
            report.native_hit_ids, report.reference_hit_ids
        )
        self.assertLess(report.max_point_error_mm, POINT_TOL_MM)
        self.assertEqual(report.mismatches, [])

    def test_shuffled_orders_keep_identical_hit_ids(self) -> None:
        sc = build_main_scenario()
        rng = random.Random(424242)
        reference = reference_check_all(
            [
                Piece(i, sc.polygons[i], sc.margins[i])
                for i in range(len(sc.polygons))
            ],
            [Zone(i, z) for i, z in enumerate(sc.zones)],
        )
        expected = sorted(
            pid for pid, r in reference.items() if r.violates
        )
        for _ in range(5):
            order = list(range(len(sc.polygons)))
            rng.shuffle(order)
            polys = [sc.polygons[i] for i in order]
            margins = [sc.margins[i] for i in order]
            with NativeKernel(sc.zones) as kernel:
                out = kernel.check_all(polys, margins)
            hits = sorted(
                order[idx]
                for idx, r in enumerate(out)
                if r.violates
            )
            self.assertEqual(hits, expected)

    def test_first_out_of_bounds_point_under_tenth_mm(self) -> None:
        sc = build_main_scenario()
        report = reconcile(
            sc.zones, sc.polygons, sc.margins, order_runs=2
        )
        self.assertLess(report.max_point_error_mm, 0.1)

    def test_narrow_wide_scenario(self) -> None:
        sc = build_narrow_wide_scenario()
        report = reconcile(
            sc.zones, sc.polygons, sc.margins, order_runs=3
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.native_hit_ids, [0])
        # Piece A: single corner segment over the line.
        self.assertEqual(report.reference_hit_ids, [0])


class ReleaseGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scenario = build_narrow_wide_scenario()
        self.engine = CuttableEngine(zones=self.scenario.zones)
        self.engine.load_pieces(
            self.scenario.polygons, self.scenario.margins
        )

    def tearDown(self) -> None:
        self.engine.close()

    def test_initial_release_table(self) -> None:
        self.assertEqual(self.engine.blocked_ids(), [0])
        self.assertEqual(self.engine.releasable_ids(), [1])
        self.assertEqual(self.engine.pending_ids(), [])

    def test_staged_move_is_never_released_against_stale_cache(self) -> None:
        a = math.radians(30.0)
        nx, ny = -math.sin(a), math.cos(a)
        shift = 160.0
        self.engine.stage_translation(0, -nx * shift, -ny * shift)
        # Cache still describes the old, violating position.
        self.assertTrue(self.engine.records[0].violates)
        self.assertEqual(self.engine.pending_ids(), [0])
        self.assertNotIn(0, self.engine.releasable_ids())
        self.assertNotIn(0, self.engine.selected_cuttable_version())

    def test_commit_reaudits_and_releases(self) -> None:
        a = math.radians(30.0)
        nx, ny = -math.sin(a), math.cos(a)
        shift = 160.0
        self.engine.stage_translation(0, -nx * shift, -ny * shift)
        committed = self.engine.commit_moves()
        self.assertEqual(committed, [0])
        self.assertEqual(sorted(self.engine.releasable_ids()), [0, 1])
        self.assertEqual(self.engine.blocked_ids(), [])
        self.assertIn(0, self.engine.selected_cuttable_version())

    def test_discard_staged_keeps_old_blocking_result(self) -> None:
        self.engine.stage_translation(0, 10.0, 0.0)
        self.engine.discard_staged(0)
        self.assertEqual(self.engine.pending_ids(), [])
        self.assertEqual(self.engine.blocked_ids(), [0])


class GridCandidateTests(unittest.TestCase):
    def test_python_grid_matches_native_candidate_semantics(self) -> None:
        sc = build_main_scenario()
        zones = [Zone(i, z) for i, z in enumerate(sc.zones)]
        with NativeKernel(sc.zones) as kernel:
            native = kernel.check_all(sc.polygons, sc.margins)
        for i, poly in enumerate(sc.polygons):
            candidates = set(
                grid_candidate_zones(poly, zones, sc.margins[i])
            )
            if native[i].zone_id >= 0:
                self.assertIn(native[i].zone_id, candidates)


if __name__ == "__main__":
    unittest.main(verbosity=2)
