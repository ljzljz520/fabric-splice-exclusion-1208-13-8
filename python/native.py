"""ctypes binding to the native C kernel (build/libcuttable.so).

The kernel receives flat double/int32 arrays exactly like a batch numeric
workload; no per-piece Python objects cross the boundary during a check.
"""

from __future__ import annotations

import array
import ctypes
import os
from dataclasses import dataclass

from .geometry import EPS, Point, Polygon

_LIB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "build",
    "libcuttable.so",
)


class _CkResult(ctypes.Structure):
    _fields_ = [
        ("piece_id", ctypes.c_int32),
        ("kind", ctypes.c_int32),
        ("zone_id", ctypes.c_int32),
        ("dist", ctypes.c_double),
        ("vx", ctypes.c_double),
        ("vy", ctypes.c_double),
    ]


class _CkOcc(ctypes.Structure):
    _fields_ = [
        ("zone_id", ctypes.c_int32),
        ("x0", ctypes.c_double),
        ("x1", ctypes.c_double),
        ("area", ctypes.c_double),
    ]


class _CkSpan(ctypes.Structure):
    _fields_ = [
        ("x0", ctypes.c_double),
        ("x1", ctypes.c_double),
    ]


class _CkBSpan(ctypes.Structure):
    _fields_ = [
        ("x0", ctypes.c_double),
        ("x1", ctypes.c_double),
        ("z0", ctypes.c_int32),
        ("z1", ctypes.c_int32),
    ]


_lib: ctypes.CDLL | None = None


def _load() -> ctypes.CDLL:
    global _lib
    if _lib is None:
        if not os.path.exists(_LIB_PATH):
            raise RuntimeError(
                f"native kernel missing at {_LIB_PATH}; run `make` first"
            )
        lib = ctypes.CDLL(_LIB_PATH)
        lib.ck_scene_new.restype = ctypes.c_void_p
        lib.ck_scene_new.argtypes = [
            ctypes.POINTER(ctypes.c_double),
            ctypes.c_int32,
            ctypes.POINTER(ctypes.c_int32),
            ctypes.c_int32,
            ctypes.c_double,
        ]
        lib.ck_scene_free.argtypes = [ctypes.c_void_p]
        lib.ck_scene_bounds.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_double),
        ]
        lib.ck_check_all.restype = ctypes.c_int32
        lib.ck_check_all.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_int32),
            ctypes.POINTER(ctypes.c_double),
            ctypes.c_int32,
            ctypes.POINTER(_CkResult),
        ]
        lib.ck_roll_occupancy.restype = ctypes.c_int32
        lib.ck_roll_occupancy.argtypes = [
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_int32),
            ctypes.c_int32,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.POINTER(_CkOcc),
        ]
        lib.ck_roll_spans.restype = ctypes.c_int32
        lib.ck_roll_spans.argtypes = [
            ctypes.POINTER(_CkOcc),
            ctypes.c_int32,
            ctypes.c_double,
            ctypes.POINTER(_CkSpan),
            ctypes.c_int32,
            ctypes.POINTER(_CkBSpan),
            ctypes.c_int32,
            ctypes.POINTER(ctypes.c_int32),
        ]
        lib.ck_roll_review.restype = ctypes.c_int32
        lib.ck_roll_review.argtypes = [
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_int32),
            ctypes.c_int32,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.POINTER(_CkSpan),
            ctypes.c_int32,
            ctypes.POINTER(_CkBSpan),
            ctypes.c_int32,
            ctypes.POINTER(ctypes.c_int32),
            ctypes.POINTER(ctypes.c_double),
        ]
        lib.ck_version.restype = ctypes.c_char_p
        _lib = lib
    return _lib


@dataclass(frozen=True)
class NativeResult:
    piece_id: int
    kind: int
    zone_id: int
    distance: float
    point: Point | None

    @property
    def violates(self) -> bool:
        return self.kind in (1, 2)


def flatten_polygons(
    polygons: list[Polygon],
) -> tuple[list[float], list[int]]:
    """Flatten polygons into (interleaved xy doubles, cumulative vertex
    offsets). offsets[i] is the first vertex index of polygon i, so the C
    side walks polygon i as offsets[i] .. offsets[i+1]."""
    xy: list[float] = []
    offsets = [0]
    for poly in polygons:
        xy.extend(coord for p in poly for coord in (p.x, p.y))
        offsets.append(offsets[-1] + len(poly))
    return xy, offsets


class NativeKernel:
    """Thin lifecycle wrapper around one ck_scene handle."""

    def __init__(
        self,
        zones: list[Polygon],
        cell_size: float = 250.0,
    ) -> None:
        lib = _load()
        zone_xy, zone_off = flatten_polygons(zones)
        self._zxy = (ctypes.c_double * len(zone_xy))(*zone_xy)
        self._zoff = (ctypes.c_int32 * len(zone_off))(*zone_off)
        self._handle = lib.ck_scene_new(
            self._zxy,
            len(zone_xy) // 2,
            self._zoff,
            len(zone_off) - 1,
            ctypes.c_double(cell_size),
        )
        if not self._handle:
            raise RuntimeError("ck_scene_new returned a null handle")
        xmin = ctypes.c_double()
        ymin = ctypes.c_double()
        xmax = ctypes.c_double()
        ymax = ctypes.c_double()
        lib.ck_scene_bounds(
            self._handle,
            ctypes.byref(xmin),
            ctypes.byref(ymin),
            ctypes.byref(xmax),
            ctypes.byref(ymax),
        )
        self.bounds = (xmin.value, ymin.value, xmax.value, ymax.value)

    def check_all(
        self,
        polygons: list[Polygon],
        margins: list[float],
    ) -> list[NativeResult]:
        if len(polygons) != len(margins):
            raise ValueError("polygon / margin length mismatch")
        lib = _load()
        xy, offsets = flatten_polygons(polygons)
        c_xy = (ctypes.c_double * len(xy))(*xy)
        c_off = (ctypes.c_int32 * len(offsets))(*offsets)
        c_margin = (ctypes.c_double * len(margins))(*margins)
        c_out = (_CkResult * len(polygons))()
        rc = lib.ck_check_all(
            self._handle, c_xy, c_off, c_margin, len(polygons), c_out
        )
        if rc != 0:
            raise RuntimeError(f"ck_check_all failed with code {rc}")
        results: list[NativeResult] = []
        for r in c_out:
            point = Point(r.vx, r.vy) if r.zone_id >= 0 else None
            results.append(
                NativeResult(
                    piece_id=r.piece_id,
                    kind=r.kind,
                    zone_id=r.zone_id,
                    distance=r.dist,
                    point=point,
                )
            )
        return results

    def close(self) -> None:
        if self._handle:
            _load().ck_scene_free(self._handle)
            self._handle = None

    def __enter__(self) -> "NativeKernel":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def native_version() -> str:
    return _load().ck_version().decode("ascii")


def nearly_same_point(
    a: Point | None, b: Point | None, tol_mm: float = 0.1
) -> bool:
    """Reconciliation tolerance for the first out-of-bounds point."""
    if a is None or b is None:
        return a is b
    return abs(a.x - b.x) < tol_mm - EPS and abs(a.y - b.y) < tol_mm - EPS


# ------------------------------------------------------- remnant occupancy
@dataclass(frozen=True)
class ZoneOccupancy:
    """One forbidden zone clipped against the roll rectangle."""

    zone_id: int
    x0: float      # first occupied mm along the roll (x0 > x1 when empty)
    x1: float      # last occupied mm along the roll
    area: float    # exact swept area inside the roll, mm^2

    @property
    def blocks(self) -> bool:
        return self.area > 0.0 and self.x1 > self.x0


@dataclass(frozen=True)
class BlockedSpan:
    """A merged occupied span, tagged with the zones setting its ends."""

    x0: float
    x1: float
    z0: int
    z1: int


def roll_occupancy_flat(
    xy: list[float],
    offsets: list[int],
    roll_length: float,
    roll_width: float,
) -> list[ZoneOccupancy]:
    """Native occupancy query over pre-flattened zone polygons."""
    nz = len(offsets) - 1
    if nz <= 0:
        return []
    lib = _load()
    c_xy = (ctypes.c_double * len(xy))(*xy)
    c_off = (ctypes.c_int32 * len(offsets))(*offsets)
    c_out = (_CkOcc * nz)()
    rc = lib.ck_roll_occupancy(
        c_xy, c_off, nz,
        ctypes.c_double(roll_length), ctypes.c_double(roll_width), c_out,
    )
    if rc != 0:
        raise RuntimeError(f"ck_roll_occupancy failed with code {rc}")
    return [
        ZoneOccupancy(zone_id=o.zone_id, x0=o.x0, x1=o.x1, area=o.area)
        for o in c_out
    ]


def roll_occupancy(
    zones: list[Polygon], roll_length: float, roll_width: float
) -> list[ZoneOccupancy]:
    """Native occupancy query: every zone clipped to the roll rectangle,
    reporting its actual occupied interval and swept area."""
    if not zones:
        return []
    xy, offsets = flatten_polygons(zones)
    return roll_occupancy_flat(xy, offsets, roll_length, roll_width)


def roll_review(
    xy: "array.array",
    offsets: "array.array",
    roll_length: float,
    roll_width: float,
) -> tuple[list[tuple[float, float]], list[BlockedSpan], float]:
    """One-call native remnant review over pre-flattened array.array zone
    buffers: merged usable spans, tagged blocked spans and the total swept
    occupancy area, marshalled in a single ctypes crossing."""
    nz = len(offsets) - 1
    if nz <= 0:
        usable = [(0.0, roll_length)] if roll_length > 0.0 else []
        return usable, [], 0.0
    lib = _load()
    c_xy = (ctypes.c_double * len(xy)).from_buffer(xy)
    c_off = (ctypes.c_int32 * len(offsets)).from_buffer(offsets)
    c_usable = (_CkSpan * (nz + 1))()
    c_blocked = (_CkBSpan * nz)()
    n_blocked = ctypes.c_int32(0)
    occupied = ctypes.c_double(0.0)
    n_usable = lib.ck_roll_review(
        c_xy, c_off, nz,
        ctypes.c_double(roll_length), ctypes.c_double(roll_width),
        c_usable, nz + 1, c_blocked, nz,
        ctypes.byref(n_blocked), ctypes.byref(occupied),
    )
    if n_usable < 0:
        raise RuntimeError(f"ck_roll_review failed with code {n_usable}")
    usable = [(c_usable[i].x0, c_usable[i].x1) for i in range(n_usable)]
    blocked = [
        BlockedSpan(
            x0=c_blocked[i].x0, x1=c_blocked[i].x1,
            z0=c_blocked[i].z0, z1=c_blocked[i].z1,
        )
        for i in range(n_blocked.value)
    ]
    return usable, blocked, occupied.value
