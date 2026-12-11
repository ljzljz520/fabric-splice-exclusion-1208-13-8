"""Trial-cutting engine with a native geometry cache and a release gate.

Moves never mutate the geometry the native kernel has audited in place.
A move is *staged* first; the kernel only adopts the new polygon when
`commit_moves` re-runs the check against that exact geometry. The release
table therefore can never mark a piece cuttable against a stale position.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .geometry import Point, Polygon
from .native import NativeKernel, NativeResult


@dataclass
class PieceRecord:
    piece_id: int
    polygon: Polygon
    margin: float
    kind: int = 0
    zone_id: int = -1
    distance: float = -1.0
    point: Point | None = None
    staged_polygon: Polygon | None = None

    @property
    def violates(self) -> bool:
        return self.kind in (1, 2)

    @property
    def has_staged_move(self) -> bool:
        return self.staged_polygon is not None

    @property
    def effective_polygon(self) -> Polygon:
        return self.staged_polygon or self.polygon


@dataclass
class ReleaseRow:
    piece_id: int
    status: str          # "releasable" | "blocked" | "pending"
    kind: int
    zone_id: int
    distance: float
    point: Point | None
    staged: bool
    reason: str


@dataclass
class CuttableEngine:
    zones: list[Polygon]
    cell_size: float = 250.0
    _pieces: dict[int, PieceRecord] = field(default_factory=dict)
    _kernel: NativeKernel | None = None
    _last_results: dict[int, NativeResult] = field(default_factory=dict)
    _last_batch_polygons: list[Polygon] = field(default_factory=list)
    _last_batch_ids: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._kernel = NativeKernel(self.zones, cell_size=self.cell_size)

    def close(self) -> None:
        if self._kernel is not None:
            self._kernel.close()
            self._kernel = None

    # ------------------------------------------------------------------ setup
    def load_pieces(
        self, polygons: list[Polygon], margins: list[float]
    ) -> None:
        self._pieces = {
            i: PieceRecord(piece_id=i, polygon=list(poly), margin=m)
            for i, (poly, m) in enumerate(zip(polygons, margins))
        }
        self.recheck()

    # ------------------------------------------------------------- move flow
    def stage_move(self, piece_id: int, polygon: Polygon) -> None:
        """Propose a new position. Nothing is audited or released yet."""
        record = self._pieces[piece_id]
        record.staged_polygon = list(polygon)

    def stage_translation(self, piece_id: int, dx: float, dy: float) -> None:
        record = self._pieces[piece_id]
        base = record.polygon
        self.stage_move(
            piece_id, [Point(p.x + dx, p.y + dy) for p in base]
        )

    def discard_staged(self, piece_id: int) -> None:
        self._pieces[piece_id].staged_polygon = None

    def has_pending_moves(self) -> bool:
        return any(r.has_staged_move for r in self._pieces.values())

    def commit_moves(self) -> list[int]:
        """Adopt staged geometry, re-audit it on the native kernel, and only
        then refresh the cache. Returns the committed piece ids."""
        committed = [
            pid
            for pid, rec in self._pieces.items()
            if rec.has_staged_move
        ]
        for pid in committed:
            rec = self._pieces[pid]
            rec.polygon = rec.staged_polygon  # type: ignore[assignment]
            rec.staged_polygon = None
        if committed:
            self.recheck()
        return committed

    def recheck(self) -> dict[int, NativeResult]:
        """Run the native kernel over the *currently committed* geometry."""
        assert self._kernel is not None
        ids = sorted(self._pieces)
        polygons = [self._pieces[i].polygon for i in ids]
        margins = [self._pieces[i].margin for i in ids]
        results = self._kernel.check_all(polygons, margins)
        self._last_batch_polygons = polygons
        self._last_batch_ids = ids
        self._last_results = {r.piece_id: r for r in results}
        for r in results:
            rec = self._pieces[r.piece_id]
            rec.kind = r.kind
            rec.zone_id = r.zone_id
            rec.distance = r.distance
            rec.point = r.point
        return self._last_results

    # ------------------------------------------------------------- reporting
    @property
    def records(self) -> dict[int, PieceRecord]:
        return self._pieces

    def result_for(self, piece_id: int) -> NativeResult | None:
        return self._last_results.get(piece_id)

    def release_table(self) -> list[ReleaseRow]:
        """Release decisions. A piece with an uncommitted move is `pending`,
        never `releasable`, because the cached result still describes its old
        position. Only clean, audited-at-current-geometry pieces are released."""
        rows: list[ReleaseRow] = []
        for pid in sorted(self._pieces):
            rec = self._pieces[pid]
            if rec.has_staged_move:
                rows.append(
                    ReleaseRow(
                        piece_id=pid,
                        status="pending",
                        kind=rec.kind,
                        zone_id=rec.zone_id,
                        distance=rec.distance,
                        point=rec.point,
                        staged=True,
                        reason="move staged; native cache still holds old geometry",
                    )
                )
            elif rec.violates:
                reason = (
                    "piece crosses the splice-seam forbidden zone"
                    if rec.kind == 1
                    else "piece is contained inside the forbidden zone"
                )
                rows.append(
                    ReleaseRow(
                        piece_id=pid,
                        status="blocked",
                        kind=rec.kind,
                        zone_id=rec.zone_id,
                        distance=rec.distance,
                        point=rec.point,
                        staged=False,
                        reason=reason,
                    )
                )
            else:
                rows.append(
                    ReleaseRow(
                        piece_id=pid,
                        status="releasable",
                        kind=rec.kind,
                        zone_id=rec.zone_id,
                        distance=rec.distance,
                        point=rec.point,
                        staged=False,
                        reason=(
                            "clears every seam by at least the safety margin"
                        ),
                    )
                )
        return rows

    def releasable_ids(self) -> list[int]:
        return [
            row.piece_id
            for row in self.release_table()
            if row.status == "releasable"
        ]

    def blocked_ids(self) -> list[int]:
        return [
            row.piece_id
            for row in self.release_table()
            if row.status == "blocked"
        ]

    def pending_ids(self) -> list[int]:
        return [
            row.piece_id
            for row in self.release_table()
            if row.status == "pending"
        ]

    def selected_cuttable_version(self) -> dict[int, Polygon]:
        """The actual geometry that may be cut: committed, audited, clean."""
        return {
            pid: list(rec.polygon)
            for pid, rec in self._pieces.items()
            if not rec.has_staged_move and not rec.violates
        }
