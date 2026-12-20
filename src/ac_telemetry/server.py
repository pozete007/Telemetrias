from __future__ import annotations

import json
import re
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .capture import TelemetryCapture
from .laps import LapStore
from .sessions import SessionManager
from .source import SimulatorSource, TelemetrySource, live_timing
from .track_map import TrackMapLocator, TrackMapView


HTML = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")
TYRE_CAR = Path(__file__).with_name("tyre-car.svg").read_bytes()
CHART_FIELDS = ("normalized_car_position", "speed_kmh", "steering", "throttle", "brake", "rpm", "gear")


def _json_bytes(payload: object) -> bytes:
    def encode(item):
        return json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    if not isinstance(payload, dict) or len(payload.get("samples", ())) <= 128:
        return encode(payload)
    # Bound uninterrupted JSON encoder work, even when a client reconnects
    # near the end of a lap or downloads several complete laps in parallel.
    header = dict(payload)
    samples = header.pop("samples")
    chunks = (encode(samples[i:i+128])[1:-1] for i in range(0, len(samples), 128))
    return encode(header)[:-1] + b',"samples":[' + b",".join(chunks) + b"]}"


class TelemetryServer:
    def __init__(self, source: TelemetrySource, address: tuple[str, int], lap_store: LapStore,
                 sessions: SessionManager | None = None) -> None:
        self.capture = TelemetryCapture(source, lap_store, sessions)
        self.sessions = sessions
        parent = self
        locate_map = lru_cache(maxsize=1)(TrackMapLocator().locate)
        map_image = lru_cache(maxsize=1)(Path.read_bytes)

        def map_marker(sample: dict) -> dict | None:
            files = locate_map(sample["track"], sample["track_configuration"])
            if not files:
                return None
            transform = files.transform
            marker = TrackMapView.marker_position(
                transform, sample["track"], sample["car_coordinates"],
                sample["normalized_car_position"], isinstance(source, SimulatorSource),
            )
            if marker is None:
                return None
            px, py = marker
            return {"x": px / transform.width, "y": py / transform.height,
                    "aspect": transform.width / transform.height}

        @lru_cache(maxsize=1)
        def historical_store(session_id: str) -> LapStore | None:
            # Browsing history in one client must not switch recording or other clients.
            if sessions is None:
                return None
            return sessions.historical_store(session_id)

        class Handler(BaseHTTPRequestHandler):
            def _json(self, payload: object, status: int = 200) -> None:
                data = _json_bytes(payload)
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/standings":
                    self._json(parent.capture.standings)
                    return
                if self.path.partition("?")[0] == "/api/track-map.png":
                    latest = parent.capture.latest()
                    files = latest and locate_map(latest["track"], latest["track_configuration"])
                    if not files:
                        self.send_error(404)
                        return
                    payload = map_image(files.image_path)
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if self.path == "/api/telemetry":
                    latest = parent.capture.latest()
                    state = parent.capture.state
                    self._json({**(latest or {}), "session_state": state, "indicator": parent.capture.indicator,
                                "error": parent.capture.error}, 200 if latest else 503)
                    return
                batch = re.fullmatch(r"/api/telemetry/(-?\d{1,20})/(\d{1,20})", self.path)
                if batch:
                    lap_id, samples = parent.capture.since(int(batch[1]), int(batch[2]))
                    state = parent.capture.state
                    self._json({"lap_id": lap_id, "samples": samples, "error": parent.capture.error,
                                "session_state": state, "indicator": parent.capture.indicator,
                                "map": map_marker(samples[-1]) if samples else None,
                                "timing": live_timing(samples[-1]) if samples else None,
                                "analysis_id": (sessions.active_session_id or sessions.viewed_session_id)
                                if sessions else None,
                                "session_id": sessions.active_session_id if sessions else None})
                    return
                if self.path in {"/", "/index.html", "/tyre-car.svg"}:
                    is_svg = self.path == "/tyre-car.svg"
                    payload = TYRE_CAR if is_svg else HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "image/svg+xml" if is_svg else "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if self.path == "/api/sessions":
                    self._json([item for item in sessions.list_sessions()
                                if item["id"] != sessions.active_session_id] if sessions else [])
                    return
                match = re.fullmatch(r"/api/(?:sessions/([a-f0-9-]{36})/)?laps(?:/(\d+))?",
                                     self.path.removesuffix("?channels"))
                if match:
                    session_id, lap_id = match.groups()
                    store = parent.lap_store
                    if session_id and (not sessions or session_id != sessions.active_session_id):
                        store = historical_store(session_id)
                    if store is None:
                        self.send_error(404)
                        return
                    if lap_id is None:
                        self._json(store.list_laps())
                        return
                    lap = store.read_since(int(lap_id))
                    if lap is None:
                        self.send_error(404)
                    else:
                        if self.path.endswith("?channels"):
                            lap["samples"] = [{k: s[k] for k in CHART_FIELDS if k in s} if isinstance(s, dict) else s
                                              for s in lap["samples"]]
                        self._json(lap)
                    return
                self.send_error(404)

            def log_message(self, format: str, *args: object) -> None:
                return

        self.httpd = ThreadingHTTPServer(address, Handler)

    @property
    def lap_store(self) -> LapStore | None:
        return self.capture.store

    def serve_forever(self) -> None:
        print(f"Dashboard disponible en http://{self.httpd.server_address[0]}:{self.httpd.server_address[1]}")
        self.capture.start()
        try:
            self.httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nServidor detenido.")
        finally:
            self.httpd.server_close()
            self.capture.stop()

