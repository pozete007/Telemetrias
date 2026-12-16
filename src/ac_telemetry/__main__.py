from __future__ import annotations

import argparse

from .desktop import run_desktop
from .server import TelemetryServer
from .source import AssettoCorsaSource, SimulatorSource
from .sessions import SessionManager


def main() -> None:
    parser = argparse.ArgumentParser(description="Assetto Corsa telemetry application")
    parser.add_argument("--simulate", action="store_true", help="use generated telemetry")
    parser.add_argument("--web", action="store_true", help="start the optional web dashboard instead")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    source = SimulatorSource() if args.simulate else AssettoCorsaSource()
    sessions = SessionManager()
    if not sessions.list_sessions():
        sessions.create_session("Sesión 1")
    elif sessions.active_lap_store is None:
        sessions.create_session("Sesión 1")
    if args.web:
        try:
            TelemetryServer(source, (args.host, args.port), sessions.viewed_lap_store, sessions).serve_forever()
        finally:
            close_source = getattr(source, "close", None)
            if callable(close_source):
                close_source()
    else:
        run_desktop(source, sessions.viewed_lap_store, sessions)


if __name__ == "__main__":
    main()

