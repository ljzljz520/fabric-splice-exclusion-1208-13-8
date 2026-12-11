"""Shared geometry primitives, kept bit-for-bit formula-compatible with the C
kernel (native/kernel.c). All coordinates and distances are in millimetres.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

EPS = 1e-9
PAR_EPS = 1e-12


@dataclass(frozen=True)
class Point:
    x: float
    y: float

    def lex(self, other: "Point") -> bool:
        """True when self is lexicographically smaller than other."""
        return (self.x, self.y) < (other.x, other.y)


Polygon = list[Point]


def dot(ax: float, ay: float, bx: float, by: float) -> float:
    return ax * bx + ay * by


def cross(ax: float, ay: float, bx: float, by: float) -> float:
    return ax * by - ay * bx


def clamp(v: float, lo: float, hi: float) -> float:
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def segment_intersect(
    a1: Point, a2: Point, b1: Point, b2: Point
) -> Point | None:
    """Closed-segment intersection.

    Proper crossings and endpoint touches return the geometric point;
    collinear overlaps return the lexicographically smallest overlap endpoint.
    Mirrors ck_seg_intersect() in the native kernel.
    """
    rx, ry = a2.x - a1.x, a2.y - a1.y
    sx, sy = b2.x - b1.x, b2.y - b1.y
    qx, qy = b1.x - a1.x, b1.y - a1.y
    rxs = cross(rx, ry, sx, sy)
    rlen2 = rx * rx + ry * ry
    slen2 = sx * sx + sy * sy
    scale = math.sqrt(rlen2) * math.sqrt(slen2)
    if scale == 0.0:
        return None

    if abs(rxs) <= PAR_EPS * scale:
        qlen = math.hypot(qx, qy)
        if abs(cross(qx, qy, rx, ry)) > PAR_EPS * math.sqrt(rlen2) * (
            qlen + EPS
        ):
            return None
        if rlen2 <= EPS:
            return None
        t1 = dot(qx, qy, rx, ry) / rlen2
        t2 = dot(b2.x - a1.x, b2.y - a1.y, rx, ry) / rlen2
        lo, hi = min(t1, t2), max(t1, t2)
        if lo > 1.0 + EPS or hi < -EPS:
            return None
        lo = clamp(lo, 0.0, 1.0)
        hi = clamp(hi, 0.0, 1.0)
        pa = Point(a1.x + lo * rx, a1.y + lo * ry)
        pb = Point(a1.x + hi * rx, a1.y + hi * ry)
        return pa if (pa.x, pa.y) <= (pb.x, pb.y) else pb

    t = cross(qx, qy, sx, sy) / rxs
    u = cross(qx, qy, rx, ry) / rxs
    if t < -EPS or t > 1.0 + EPS or u < -EPS or u > 1.0 + EPS:
        return None
    t = clamp(t, 0.0, 1.0)
    return Point(a1.x + t * rx, a1.y + t * ry)


def segment_segment_distance(
    a1: Point, a2: Point, b1: Point, b2: Point
) -> tuple[float, Point]:
    """Minimum distance between two closed segments and the closest point on
    the first (piece) segment. Mirrors ck_seg_seg_dist()."""
    ux, uy = a2.x - a1.x, a2.y - a1.y
    vx, vy = b2.x - b1.x, b2.y - b1.y
    wx, wy = a1.x - b1.x, a1.y - b1.y
    a = dot(ux, uy, ux, uy)
    b = dot(ux, uy, vx, vy)
    c = dot(vx, vy, vx, vy)
    d = dot(ux, uy, wx, wy)
    e = dot(vx, vy, wx, wy)
    if a <= EPS or c <= EPS:
        p = Point(a1.x, a1.y)
        return math.hypot(a1.x - b1.x, a1.y - b1.y), p
    denom = a * c - b * b
    if denom != 0.0:
        s = clamp((b * e - c * d) / denom, 0.0, 1.0)
    else:
        s = 0.0
    t = (b * s + e) / c
    if t < 0.0:
        t = 0.0
        s = clamp(-d / a, 0.0, 1.0)
    elif t > 1.0:
        t = 1.0
        s = clamp((b - d) / a, 0.0, 1.0)
    p1 = Point(a1.x + s * ux, a1.y + s * uy)
    p2 = Point(b1.x + t * vx, b1.y + t * vy)
    return math.hypot(p1.x - p2.x, p1.y - p2.y), p1


def point_in_polygon(p: Point, poly: Polygon) -> bool:
    """Ray-casting containment test, same branching as the C kernel."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i].x, poly[i].y
        xj, yj = poly[j].x, poly[j].y
        if ((yi > p.y) != (yj > p.y)) and (
            p.x < (xj - xi) * (p.y - yi) / (yj - yi) + xi
        ):
            inside = not inside
        j = i
    return inside


def polygon_edges(poly: Polygon):
    n = len(poly)
    for i in range(n):
        yield poly[i], poly[(i + 1) % n]


def bbox(poly: Polygon) -> tuple[float, float, float, float]:
    xs = [p.x for p in poly]
    ys = [p.y for p in poly]
    return min(xs), min(ys), max(xs), max(ys)
