from __future__ import annotations

import argparse

from .desktop import run_desktop
from .server import TelemetryServer
from .source import AssettoCorsaSource, SimulatorSource


def main() -> None:
    parser = argparse.ArgumentParser(description="Assetto Corsa telemetry application")
    parser.add_argument("--simulate", action="store_true", help="use generated telemetry")
    parser.add_argument("--web", action="store_true", help="start the optional web dashboard instead")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    source = SimulatorSource() if args.simulate else AssettoCorsaSource()
    if args.web:
        TelemetryServer(source, (args.host, args.port)).serve_forever()
    else:
        run_desktop(source)


if __name__ == "__main__":
    main()

