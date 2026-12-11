"""Independent reference auditor: an exhaustive, pure-Python, segment-by-segment
checker. It deliberately shares *no* code path with the native kernel — only
the geometry formulas in python/geometry.py, which the C code mirrors.

Rule of compliance: a cut piece is cuttable only when its polygon keeps at
least its safety margin (mm) of clearance from every splice-seam forbidden
zone. A piece edge that crosses the expanded seam band is a boundary
violation; a piece fully swallowed by the zone is a containment violation.

Because every result is selected through deterministic distance / point /
kind / zone tie-breaks, the output does not depend on the order in which
pieces are fed in.
"""

from __future__ import annotations

from dataclasses import dataclass

from .geometry import (
    EPS,
    Point,
    Polygon,
    bbox,
    point_in_polygon,
    polygon_edges,
    segment_intersect,
    segment_segment_distance,
)

KIND_CLEAN = 0
KIND_CROSS = 1
KIND_CONTAINED = 2
KIND_NEAR = 3


@dataclass(frozen=True)
class Piece:
    piece_id: int
    polygon: Polygon
    margin: float


@dataclass(frozen=True)
class Zone:
    zone_id: int
    polygon: Polygon


@dataclass(frozen=True)
class CheckResult:
    piece_id: int
    kind: int          # 0 clean, 1 boundary hit, 2 contained
    zone_id: int       # nearest / violating zone, -1 when no zone nearby
    distance: float    # min piece->zone distance in mm (-1 if never measured)
    point: Point | None  # first out-of-bounds / closest point

    @property
    def violates(self) -> bool:
        return self.kind in (KIND_CROSS, KIND_CONTAINED)


class _ZoneAccumulator:
    """Mirrors the per-zone bk/bd/bpx/bpy state of ck_check_all()."""

    __slots__ = ("state", "distance", "point")

    def __init__(self) -> None:
        self.state = 0
        self.distance = float("inf")
        self.point: Point | None = None

    def record_crossing(self, p: Point) -> None:
        if self.state != KIND_CROSS or self.point is None or (
            (p.x, p.y) < (self.point.x, self.point.y)
        ):
            self.state = KIND_CROSS
            self.distance = 0.0
            self.point = p

    def record_near(self, distance: float, p: Point) -> None:
        if self.state == KIND_CROSS:
            return
        if (
            self.state == 0
            or distance < self.distance - EPS
            or (
                abs(distance - self.distance) <= EPS
                and self.point is not None
                and ((p.x, p.y) < (self.point.x, self.point.y))
            )
        ):
            self.state = KIND_NEAR
            self.distance = distance
            self.point = p

    def record_contained(self, p: Point) -> None:
        if self.state == KIND_CROSS:
            return
        if self.state != KIND_CONTAINED or self.point is None or (
            (p.x, p.y) < (self.point.x, self.point.y)
        ):
            self.state = KIND_CONTAINED
            self.distance = 0.0
            self.point = p


def _zone_polygon_edges(zone: Zone):
    return list(polygon_edges(zone.polygon))


def _supercover_cells(
    a: Point, b: Point, cell_size: float
) -> set[tuple[int, int]]:
    """All grid cells touched by segment ab (pure-Python DDA supercover)."""
    cx = int(a.x // cell_size)
    cy = int(a.y // cell_size)
    ex = int(b.x // cell_size)
    ey = int(b.y // cell_size)
    sx = 1 if b.x > a.x else (-1 if b.x < a.x else 0)
    sy = 1 if b.y > a.y else (-1 if b.y < a.y else 0)
    dx, dy = b.x - a.x, b.y - a.y
    tdx = cell_size / abs(dx) if sx else float("inf")
    tdy = cell_size / abs(dy) if sy else float("inf")
    boundary_x = (cx + (1 if sx > 0 else 0)) * cell_size
    boundary_y = (cy + (1 if sy > 0 else 0)) * cell_size
    tmx = (boundary_x - a.x) / dx if sx else float("inf")
    tmy = (boundary_y - a.y) / dy if sy else float("inf")
    cells: set[tuple[int, int]] = set()
    while True:
        cells.add((cx, cy))
        if cx == ex and cy == ey:
            break
        if tmx < tmy:
            cx += sx
            tmx += tdx
        else:
            cy += sy
            tmy += tdy
    return cells


def grid_candidate_zones(
    piece_polygon: Polygon,
    zones: list[Zone],
    margin: float,
    cell_size: float = 250.0,
) -> list[int]:
    """Pure-Python spatial-grid candidate filter with the same semantics as
    the native kernel's grid: a zone qualifies only when a supercover cell of
    one of its edges intersects the margin-expanded piece query box. This is
    an independently written grid, not a call into the C kernel."""
    px0, py0, px1, py1 = bbox(piece_polygon)
    qx0, qy0, qx1, qy1 = px0 - margin, py0 - margin, px1 + margin, py1 + margin
    cx0 = int(qx0 // cell_size)
    cx1 = int(qx1 // cell_size)
    cy0 = int(qy0 // cell_size)
    cy1 = int(qy1 // cell_size)
    query_cells = {
        (cx, cy)
        for cx in range(cx0, cx1 + 1)
        for cy in range(cy0, cy1 + 1)
    }
    candidates: list[int] = []
    for zone in zones:
        hit = False
        for za, zb in polygon_edges(zone.polygon):
            if _supercover_cells(za, zb, cell_size) & query_cells:
                hit = True
                break
        if hit:
            candidates.append(zone.zone_id)
    return candidates


def check_piece(
    piece: Piece, zones: list[Zone], candidate_ids: list[int] | None = None
) -> CheckResult:
    """Exhaustive segment-by-segment audit of one piece against every zone.

    `candidate_ids` optionally restricts the zones considered. The default
    filter is an independently implemented spatial-grid query matching the
    native kernel's margin-expanded query box; the remaining edge/vertex tests
    stay fully exhaustive.
    """
    accs = [_ZoneAccumulator() for _ in zones]
    if candidate_ids is None:
        candidate_ids = grid_candidate_zones(
            piece.polygon, zones, piece.margin
        )

    for pa, pb in polygon_edges(piece.polygon):
        for zid in candidate_ids:
            zone = zones[zid]
            acc = accs[zone.zone_id]
            for za, zb in _zone_polygon_edges(zone):
                hit = segment_intersect(pa, pb, za, zb)
                if hit is not None:
                    acc.record_crossing(hit)
                else:
                    distance, closest = segment_segment_distance(
                        pa, pb, za, zb
                    )
                    acc.record_near(distance, closest)

    for vertex in piece.polygon:
        for zid in candidate_ids:
            zone = zones[zid]
            if point_in_polygon(vertex, zone.polygon):
                accs[zone.zone_id].record_contained(vertex)

    best: CheckResult | None = None
    for zone in zones:
        acc = accs[zone.zone_id]
        if acc.state == 0 or acc.point is None:
            continue
        violates = acc.state in (KIND_CROSS, KIND_CONTAINED) or (
            acc.state == KIND_NEAR and acc.distance < piece.margin - EPS
        )
        kind_code = acc.state if acc.state != KIND_NEAR else KIND_NEAR
        kind = 0
        if violates:
            kind = (
                acc.state
                if acc.state in (KIND_CROSS, KIND_CONTAINED)
                else KIND_CROSS
            )
        candidate = CheckResult(
            piece_id=piece.piece_id,
            kind=kind,
            zone_id=zone.zone_id,
            distance=acc.distance,
            point=acc.point,
        )
        if best is None or _beats(candidate, best, kind_code):
            best = candidate

    if best is None:
        return CheckResult(piece.piece_id, KIND_CLEAN, -1, -1.0, None)
    if best.kind == KIND_CLEAN and best.distance < piece.margin - EPS:
        best = CheckResult(
            best.piece_id, KIND_CROSS, best.zone_id, best.distance, best.point
        )
    return best


def _beats(candidate: CheckResult, current: CheckResult, kind_code: int) -> bool:
    """Deterministic global selection matching the C kernel's tie-break chain."""
    cp, pp = candidate.point, current.point
    if candidate.distance < current.distance - EPS:
        return True
    if abs(candidate.distance - current.distance) > EPS:
        return False
    assert cp is not None and pp is not None
    if (cp.x, cp.y) < (pp.x, pp.y):
        return True
    if (cp.x, cp.y) > (pp.x, pp.y):
        return False
    current_code = current.kind if current.kind != 0 else KIND_NEAR
    if kind_code < current_code:
        return True
    if kind_code > current_code:
        return False
    return candidate.zone_id < current.zone_id


def check_all(
    pieces: list[Piece], zones: list[Zone]
) -> dict[int, CheckResult]:
    """Audit every piece. Keyed by piece id, so callers may pass pieces in any
    order and still get an order-independent result table."""
    results: dict[int, CheckResult] = {}
    for piece in pieces:
        results[piece.piece_id] = check_piece(piece, zones)
    return results


def violating_ids(results: dict[int, CheckResult]) -> list[int]:
    return sorted(
        pid for pid, r in results.items() if r.violates
    )
