from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

from .source import TelemetrySource


HTML = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")


class TelemetryServer:
    def __init__(self, source: TelemetrySource, address: tuple[str, int]) -> None:
        self.source = source

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/telemetry":
                    payload = json.dumps(parent.source.read().to_dict()).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if self.path in {"/", "/index.html"}:
                    payload = HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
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

