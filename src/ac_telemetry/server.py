from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .laps import LapStore
from .source import TelemetrySource


HTML = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")


class TelemetryServer:
    def __init__(self, source: TelemetrySource, address: tuple[str, int], lap_store: LapStore) -> None:
        self.source = source
        self.lap_store = lap_store
        self.lap_store.ensure_active()

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, payload: object, status: int = 200) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/telemetry":
                    telemetry = parent.source.read()
                    parent.lap_store.record(telemetry)
                    self._json(telemetry.to_dict())
                    return
                if self.path in {"/", "/index.html"}:
                    payload = HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if self.path == "/api/laps":
                    self._json(parent.lap_store.list_laps())
                    return
                match = re.match(r"^/api/laps/(\d+)$", self.path)
                if match:
                    lap = parent.lap_store.get(int(match.group(1)))
                    if lap is None:
                        self.send_error(404)
                    else:
                        self._json(lap)
                    return
                self.send_error(404)

            def do_POST(self) -> None:  # noqa: N802
                if self.path == "/api/laps/start":
                    lap = parent.lap_store.start_lap()
                    self._json(lap)
                    return
                match = re.match(r"^/api/laps/(\d+)/finish$", self.path)
                if match:
                    lap = parent.lap_store.finish_lap(int(match.group(1)))
                    if lap is None:
                        self._json({"error": "No hay una vuelta activa"}, 404)
                    else:
                        self._json(lap)
                    return
                self.send_error(404)

            def log_message(self, format: str, *args: object) -> None:
                return

        self.httpd = ThreadingHTTPServer(address, Handler)

    def serve_forever(self) -> None:
        print(f"Dashboard disponible en http://{self.httpd.server_address[0]}:{self.httpd.server_address[1]}")
        try:
            self.httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nServidor detenido.")
        finally:
            self.httpd.server_close()

