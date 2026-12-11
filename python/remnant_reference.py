"""Independent segment-by-segment reference for the remnant-roll review.

Deliberately shares no code path with the native kernel: every zone polygon
is clipped against the roll rectangle by walking its segments one by one
and computing the exact intersection with each clip boundary in pure
Python. The merged usable spans and swept areas are the ground truth the
native occupancy query is reconciled against - both ends of every
committable interval must agree within 1 mm.
"""

from __future__ import annotations

from .geometry import Point, Polygon


def _clip_half_plane(
    poly: Polygon, axis: int, bound: float, keep_le: bool
) -> Polygon:
    """Clip `poly` against one boundary, segment by segment. axis 0 clips on
    x, axis 1 on y; keep_le keeps coord <= bound, otherwise coord >= bound."""
    out: list[Point] = []
    n = len(poly)
    for i in range(n):
        a = poly[i]
        b = poly[(i + 1) % n]
        ac = a.x if axis == 0 else a.y
        bc = b.x if axis == 0 else b.y
        a_in = ac <= bound if keep_le else ac >= bound
        b_in = bc <= bound if keep_le else bc >= bound
        if a_in != b_in:
            t = (bound - ac) / (bc - ac)
            out.append(Point(a.x + t * (b.x - a.x), a.y + t * (b.y - a.y)))
        if b_in:
            out.append(b)
    return out


def clip_to_roll(poly: Polygon, roll_length: float, roll_width: float) -> Polygon:
    """Exact intersection of a zone polygon with the roll rectangle."""
    p = _clip_half_plane(poly, 0, 0.0, False)
    p = _clip_half_plane(p, 0, roll_length, True)
    p = _clip_half_plane(p, 1, 0.0, False)
    p = _clip_half_plane(p, 1, roll_width, True)
    return p


def zone_occupancy(
    zones: list[Polygon], roll_length: float, roll_width: float
) -> list[tuple[int, float, float, float]]:
    """Per-zone (zone_id, x0, x1, area) of zone intersect roll. Empty clips
    report x0 > x1 and zero area, mirroring the native kernel's marker."""
    occs: list[tuple[int, float, float, float]] = []
    for zid, poly in enumerate(zones):
        clipped = clip_to_roll(poly, roll_length, roll_width)
        if len(clipped) < 3:
            occs.append((zid, 1e300, -1e300, 0.0))
            continue
        area2 = 0.0
        x0 = float("inf")
        x1 = float("-inf")
        n = len(clipped)
        for i in range(n):
            j = (i + 1) % n
            xi, yi = clipped[i].x, clipped[i].y
            area2 += xi * clipped[j].y - clipped[j].x * yi
            if xi < x0:
                x0 = xi
            if xi > x1:
                x1 = xi
        occs.append((zid, x0, x1, abs(area2) * 0.5))
    return occs


def merge_spans(
    occs: list[tuple[int, float, float, float]], roll_length: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float, int, int]]]:
    """Merge occupied footprints into (usable spans, tagged blocked spans).

    Blocked spans carry (x0, x1, z0, z1): the zones whose footprints set
    the start and the end of the merged span."""
    blocking = sorted(
        (
            (x0, x1, zid)
            for zid, x0, x1, area in occs
            if area > 0.0 and x1 > x0
        ),
        key=lambda s: (s[0], s[1], s[2]),
    )
    usable: list[tuple[float, float]] = []
    blocked: list[tuple[float, float, int, int]] = []
    cursor = 0.0
    i = 0
    nb = len(blocking)
    while i < nb:
        b0, b1, z0 = blocking[i]
        z1 = z0
        i += 1
        while i < nb and blocking[i][0] <= b1:
            if blocking[i][1] > b1:
                b1 = blocking[i][1]
                z1 = blocking[i][2]
            i += 1
        if b0 > cursor:
            usable.append((cursor, b0))
        blocked.append((b0, b1, z0, z1))
        if b1 > cursor:
            cursor = b1
    if roll_length > cursor:
        usable.append((cursor, roll_length))
    return usable, blocked


def usable_spans(
    zones: list[Polygon], roll_length: float, roll_width: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float, int, int]]]:
    """Full reference recompute: clip every zone, merge every footprint."""
    return merge_spans(
        zone_occupancy(zones, roll_length, roll_width), roll_length
    )
