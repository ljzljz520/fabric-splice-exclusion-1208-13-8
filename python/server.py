"""HTTP console for the trial-cutting workbench.

Serves the long-roll web UI and exposes the native engine behind a small JSON
API. Moves follow the staged -> commit protocol, so the release table can only
ever describe geometry the native kernel has actually audited.
"""

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from python.engine import CuttableEngine
from python import review as remnant_review
from python.scenario import (
    build_main_scenario,
    build_narrow_wide_scenario,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(ROOT, "web")
DATA_DIR = os.path.join(ROOT, "data")
SAMPLE_DIR = os.path.join(ROOT, "samples")


def _point_json(point):
    if point is None:
        return None
    return [point.x, point.y]


def _poly_json(poly):
    return [[p.x, p.y] for p in poly]


class ConsoleState:
    def __init__(self) -> None:
        self.scenarios = {
            "main64": build_main_scenario(),
            "narrow_wide": build_narrow_wide_scenario(),
        }
        self.active = "main64"
        self.engine = self._build_engine(self.active)
        self._remnant_table: dict | None = None

    def _build_engine(self, name: str) -> CuttableEngine:
        sc = self.scenarios[name]
        engine = CuttableEngine(zones=sc.zones)
        engine.load_pieces(sc.polygons, sc.margins)
        return engine

    def switch(self, name: str) -> None:
        if name not in self.scenarios:
            raise KeyError(name)
        self.engine.close()
        self.active = name
        self.engine = self._build_engine(name)

    def remnant_payload(self) -> dict:
        """First-call builds the remnant review table (100k-record ledger,
        dual-core pool); later calls serve the cached table."""
        if self._remnant_table is None:
            self._remnant_table = remnant_review.summarize_review_table()
        return self._remnant_table

    def scenario_payload(self) -> dict:
        sc = self.scenarios[self.active]
        return {
            "active": self.active,
            "available": sorted(self.scenarios),
            "roll_length_mm": sc.roll_length_mm,
            "roll_width_mm": sc.roll_width_mm,
            "zones": [_poly_json(z) for z in sc.zones],
            "labels": sc.labels,
            "margins": sc.margins,
        }

    def pieces_payload(self) -> dict:
        engine = self.engine
        pieces = []
        for pid, rec in engine.records.items():
            pieces.append(
                {
                    "piece_id": pid,
                    "polygon": _poly_json(rec.polygon),
                    "staged_polygon": (
                        _poly_json(rec.staged_polygon)
                        if rec.staged_polygon
                        else None
                    ),
                    "margin": rec.margin,
                    "kind": rec.kind,
                    "zone_id": rec.zone_id,
                    "distance": rec.distance,
                    "point": _point_json(rec.point),
                    "staged": rec.has_staged_move,
                }
            )
        return {
            "pieces": pieces,
            "release_table": [
                {
                    "piece_id": row.piece_id,
                    "status": row.status,
                    "kind": row.kind,
                    "zone_id": row.zone_id,
                    "distance": row.distance,
                    "point": _point_json(row.point),
                    "staged": row.staged,
                    "reason": row.reason,
                }
                for row in engine.release_table()
            ],
            "releasable": engine.releasable_ids(),
            "blocked": engine.blocked_ids(),
            "pending": engine.pending_ids(),
            "selected_cuttable": sorted(
                engine.selected_cuttable_version().keys()
            ),
            "pending_moves": engine.has_pending_moves(),
        }


STATE = ConsoleState()


class Handler(BaseHTTPRequestHandler):
    server_version = "CuttableConsole/1.0"

    def log_message(self, fmt: str, *args) -> None:  # quieter console
        sys.stderr.write("[console] " + fmt % args + "\n")

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: str, ctype: str) -> None:
        if not os.path.isfile(path):
            self.send_error(404)
            return
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send_file(os.path.join(WEB_DIR, "index.html"),
                            "text/html; charset=utf-8")
        elif path == "/review.html":
            self._send_file(os.path.join(WEB_DIR, "review.html"),
                            "text/html; charset=utf-8")
        elif path == "/app.js":
            self._send_file(os.path.join(WEB_DIR, "app.js"),
                            "application/javascript; charset=utf-8")
        elif path == "/review.js":
            self._send_file(os.path.join(WEB_DIR, "review.js"),
                            "application/javascript; charset=utf-8")
        elif path == "/styles.css":
            self._send_file(os.path.join(WEB_DIR, "styles.css"),
                            "text/css; charset=utf-8")
        elif path == "/api/scenario":
            self._send_json(STATE.scenario_payload())
        elif path == "/api/pieces":
            self._send_json(STATE.pieces_payload())
        elif path == "/api/remnant/review":
            self._send_json(STATE.remnant_payload())
        elif path.startswith("/samples/"):
            name = os.path.basename(path)
            self._send_file(
                os.path.join(SAMPLE_DIR, name), "image/svg+xml"
            )
        else:
            self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send_json({"error": "invalid json"}, status=400)
            return
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/recheck":
                STATE.engine.recheck()
            elif path == "/api/move/stage":
                polygon = [Point(p[0], p[1]) for p in payload["polygon"]]
                STATE.engine.stage_move(int(payload["piece_id"]), polygon)
            elif path == "/api/move/translate":
                STATE.engine.stage_translation(
                    int(payload["piece_id"]),
                    float(payload["dx"]),
                    float(payload["dy"]),
                )
            elif path == "/api/move/discard":
                STATE.engine.discard_staged(int(payload["piece_id"]))
            elif path == "/api/move/commit":
                STATE.engine.commit_moves()
            elif path == "/api/scenario/switch":
                STATE.switch(str(payload["name"]))
            else:
                self._send_json({"error": "unknown endpoint"}, status=404)
                return
        except (KeyError, ValueError) as exc:
            self._send_json({"error": str(exc)}, status=400)
            return
        self._send_json(STATE.pieces_payload())


def main() -> int:
    port = int(os.environ.get("CUTTABLE_PORT", "8080"))
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"trial-cutting console on http://127.0.0.1:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        STATE.engine.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
