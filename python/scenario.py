"""Deterministic scenario construction: long fabric rolls with diagonal splice
seams, a narrow-then-wide forbidden band, and the 64 safety-margin test pieces.

All positions are millimetres. Every scenario is regenerated from a fixed seed
so the native kernel, the Python auditor and the UI see identical geometry.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass

from .geometry import Point, Polygon

ROLL_LENGTH_MM = 120_000.0
ROLL_WIDTH_MM = 1_600.0
DEFAULT_MARGIN_MM = 12.0
SEAM_ANGLE_DEG = 30.0


class DeterministicRng:
    """Tiny, dependency-free LCG so generated scenarios are reproducible."""

    def __init__(self, seed: int = 20261210) -> None:
        self._state = seed & 0xFFFFFFFF

    def next_u32(self) -> int:
        self._state = (self._state * 1_664_525 + 1_013_904_223) & 0xFFFFFFFF
        return self._state

    def uniform(self, lo: float, hi: float) -> float:
        return lo + (hi - lo) * (self.next_u32() / 0xFFFFFFFF)

    def choice(self, items):
        return items[self.next_u32() % len(items)]


def rect_polygon(x: float, y: float, w: float, h: float) -> Polygon:
    return [
        Point(x, y),
        Point(x + w, y),
        Point(x + w, y + h),
        Point(x, y + h),
    ]


def _normal_30deg() -> tuple[float, float]:
    # Seam direction (cos30, sin30); normal points up-left.
    a = math.radians(SEAM_ANGLE_DEG)
    dx, dy = math.cos(a), math.sin(a)
    return -dy, dx


def offset_point(p: Point, nx: float, ny: float, distance: float) -> Point:
    return Point(p.x + nx * distance, p.y + ny * distance)


def strip_polygon(
    center_x: float,
    half_width: float,
    half_length: float = ROLL_WIDTH_MM * 1.5,
) -> Polygon:
    """A diagonal strip centred on (center_x, ROLL_WIDTH/2), tilted 30 degrees.

    The strip polygon is the splice-seam forbidden zone; the piece safety
    margin is checked separately by the engines.
    """
    a = math.radians(SEAM_ANGLE_DEG)
    dx, dy = math.cos(a), math.sin(a)
    nx, ny = -dy, dx
    cy = ROLL_WIDTH_MM / 2.0
    center = Point(center_x, cy)
    p1 = offset_point(center, dx, dy, -half_length)
    p2 = offset_point(center, dx, dy, half_length)
    corners = [
        offset_point(p1, nx, ny, half_width),
        offset_point(p2, nx, ny, half_width),
        offset_point(p2, nx, ny, -half_width),
        offset_point(p1, nx, ny, -half_width),
    ]
    return corners


def narrow_wide_strip(
    center_x: float,
    narrow_half: float = 6.0,
    wide_half: float = 42.0,
    half_length: float = 260.0,
) -> Polygon:
    """A trapezoidal forbidden band that starts narrow and widens along the
    diagonal seam direction."""
    a = math.radians(SEAM_ANGLE_DEG)
    dx, dy = math.cos(a), math.sin(a)
    nx, ny = -dy, dx
    cy = ROLL_WIDTH_MM / 2.0
    center = Point(center_x, cy)
    near = offset_point(center, dx, dy, -half_length)
    far = offset_point(center, dx, dy, half_length)
    return [
        offset_point(near, nx, ny, narrow_half),
        offset_point(far, nx, ny, wide_half),
        offset_point(far, nx, ny, -wide_half),
        offset_point(near, nx, ny, -narrow_half),
    ]


def margin_outline(polygon: Polygon, margin: float) -> Polygon:
    """Polygon grown outward by `margin` mm. For the axis-aligned rectangles
    used by the test pieces this is exact; it is used only for drawing the
    dashed safety line."""
    xs = [p.x for p in polygon]
    ys = [p.y for p in polygon]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    return rect_polygon(x0 - margin, y0 - margin,
                        (x1 - x0) + 2 * margin, (y1 - y0) + 2 * margin)


@dataclass
class Scenario:
    name: str
    roll_length_mm: float
    roll_width_mm: float
    zones: list[Polygon]
    polygons: list[Polygon]
    margins: list[float]
    labels: list[str]

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "roll_length_mm": self.roll_length_mm,
            "roll_width_mm": self.roll_width_mm,
            "zones": [[[p.x, p.y] for p in z] for z in self.zones],
            "pieces": [
                {
                    "piece_id": i,
                    "label": self.labels[i],
                    "margin": self.margins[i],
                    "polygon": [[p.x, p.y] for p in self.polygons[i]],
                    "margin_outline": [
                        [p.x, p.y]
                        for p in margin_outline(self.polygons[i],
                                                self.margins[i])
                    ],
                }
                for i in range(len(self.polygons))
            ],
        }

    def save_json(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=1)


def _piece_crosses_seam(rng: DeterministicRng, seam_x: float) -> Polygon:
    """A narrow piece whose axis-parallel edge runs along/through the seam so
    its margin band visibly bites into the forbidden strip."""
    w = rng.uniform(40.0, 110.0)
    h = rng.uniform(18.0, 46.0)
    x = seam_x - w / 2.0 + rng.uniform(-4.0, 4.0)
    y = rng.uniform(120.0, ROLL_WIDTH_MM - 160.0)
    return rect_polygon(x, y, w, h)


def _piece_clean(rng: DeterministicRng, anchor_x: float) -> Polygon:
    """A piece placed between seams, well clear of every forbidden band."""
    w = rng.uniform(50.0, 140.0)
    h = rng.uniform(24.0, 70.0)
    x = anchor_x + rng.uniform(-60.0, 60.0)
    y = rng.uniform(140.0, ROLL_WIDTH_MM - 220.0)
    return rect_polygon(x, y, w, h)


def build_main_scenario(seed: int = 20261210) -> Scenario:
    """The 64-piece test deck on a 120 m roll with 29 diagonal splice seams."""
    rng = DeterministicRng(seed)
    seam_spacing = 4_000.0
    seam_xs = [seam_spacing * k for k in range(1, 30)]
    zones = [strip_polygon(x, half_width=10.0) for x in seam_xs]

    polygons: list[Polygon] = []
    margins: list[float] = []
    labels: list[str] = []
    midpoints = [seam_spacing * (k + 0.5) for k in range(29)]

    for i in range(64):
        margins.append(DEFAULT_MARGIN_MM)
        if i % 8 in (0, 3, 5):
            seam_x = rng.choice(seam_xs)
            polygons.append(_piece_crosses_seam(rng, seam_x))
            labels.append(f"S{i:02d}-seam-bite")
        else:
            anchor = rng.choice(midpoints)
            polygons.append(_piece_clean(rng, anchor))
            labels.append(f"S{i:02d}-clean")
    return Scenario(
        name="main-64",
        roll_length_mm=ROLL_LENGTH_MM,
        roll_width_mm=ROLL_WIDTH_MM,
        zones=zones,
        polygons=polygons,
        margins=margins,
        labels=labels,
    )


def build_narrow_wide_scenario(seed: int = 7701) -> Scenario:
    """One narrow-then-wide trapezoid band plus:
    - piece A: only one corner segment crosses the narrow end (must block);
    - piece B: a translated copy of A sitting fully inside the clear area.
    """
    rng = DeterministicRng(seed)
    band_center = 6_000.0
    zone = narrow_wide_strip(band_center)
    zones = [zone]

    a = math.radians(SEAM_ANGLE_DEG)
    dx, dy = math.cos(a), math.sin(a)
    nx, ny = -dy, dx
    center = Point(band_center, ROLL_WIDTH_MM / 2.0)
    near = Point(center.x + dx * -260.0, center.y + dy * -260.0)

    # Piece A: rectangle near the narrow mouth, shifted so a single corner
    # edge crosses the 6 mm half-width boundary while the rest stays outside.
    w, h = 90.0, 40.0
    inside_nudge = nx * 9.0 + ny * 0.0
    corner = Point(near.x - w / 2.0 + nx * 3.0,
                   near.y - h / 2.0 + ny * 3.0)
    piece_a = rect_polygon(corner.x, corner.y, w, h)

    # Piece B: same rectangle translated along the seam normal far enough that
    # the whole piece and its margin sit in the clear area.
    shift = 160.0
    piece_b = [
        Point(p.x - nx * shift, p.y - ny * shift) for p in piece_a
    ]
    return Scenario(
        name="narrow-wide",
        roll_length_mm=ROLL_LENGTH_MM,
        roll_width_mm=ROLL_WIDTH_MM,
        zones=zones,
        polygons=[piece_a, piece_b],
        margins=[DEFAULT_MARGIN_MM, DEFAULT_MARGIN_MM],
        labels=["NW-A-corner-cross", "NW-B-translated-clear"],
    )


def write_sample_svgs(scenario: Scenario, out_dir: str) -> list[str]:
    """Emit one SVG per piece (the 64 test sample drawings). Each shows the
    cut outline plus a dashed safety-margin line."""
    os.makedirs(out_dir, exist_ok=True)
    paths: list[str] = []
    for i, polygon in enumerate(scenario.polygons):
        outline = margin_outline(polygon, scenario.margins[i])
        xs = [p.x for p in outline] + [p.x for p in polygon]
        ys = [p.y for p in outline] + [p.y for p in polygon]
        x0, x1 = min(xs) - 6, max(xs) + 6
        y0, y1 = min(ys) - 6, max(ys) + 6
        width = x1 - x0
        height = y1 - y0

        def pts(poly: Polygon) -> str:
            return " ".join(f"{p.x - x0:.3f},{p.y - y0:.3f}" for p in poly)

        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'width="{width:.1f}" height="{height:.1f}" '
            f'viewBox="0 0 {width:.1f} {height:.1f}">\n'
            f'  <polygon points="{pts(outline)}" fill="none" '
            f'stroke="#2b7a3b" stroke-width="1.2" '
            f'stroke-dasharray="6 4"/>\n'
            f'  <polygon points="{pts(polygon)}" fill="#cfe3ff" '
            f'stroke="#1d4e89" stroke-width="1.6"/>\n'
            f'  <text x="4" y="14" font-family="monospace" font-size="10">'
            f'{scenario.labels[i]} m={scenario.margins[i]:.1f}mm</text>\n'
            f'</svg>\n'
        )
        path = os.path.join(out_dir, f"piece_{i:02d}.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(svg)
        paths.append(path)
    return paths
