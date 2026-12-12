from __future__ import annotations

import ctypes
import math
import mmap
import struct
import time
from dataclasses import asdict, dataclass
from typing import Protocol


@dataclass(slots=True)
class Telemetry:
    timestamp: float
    packet_id: int
    speed_kmh: float
    rpm: int
    gear: int
    throttle: float
    brake: float
    steering: float
    fuel: float
    lateral_g: float
    longitudinal_g: float
    drs: bool
    pit_limiter: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class TelemetrySource(Protocol):
    def read(self) -> Telemetry: ...


class AssettoCorsaSource:
    """Reads the physics shared-memory block used by Assetto Corsa.

    The layout follows the official shared-memory physics mapping. The first
    phase intentionally exposes the high-value driving channels only.
    """

    MAP_NAME = "Local\\acpmf_physics"
    MAP_SIZE = 512

    def __init__(self) -> None:
        if not hasattr(mmap, "mmap") or not hasattr(ctypes, "windll"):
            raise RuntimeError("La lectura de Assetto Corsa requiere Windows.")
        self._memory = mmap.mmap(-1, self.MAP_SIZE, tagname=self.MAP_NAME, access=mmap.ACCESS_READ)

    def _float(self, offset: int) -> float:
        return struct.unpack_from("<f", self._memory, offset)[0]

    def _int(self, offset: int) -> int:
        return struct.unpack_from("<i", self._memory, offset)[0]

    def read(self) -> Telemetry:
        return Telemetry(
            timestamp=time.time(),
            packet_id=self._int(0),
            speed_kmh=self._float(32),
            rpm=self._int(20),
            gear=self._int(16) - 1,
            throttle=self._float(4),
            brake=self._float(8),
            steering=self._float(24),
            fuel=self._float(12),
            lateral_g=self._float(52),
            longitudinal_g=self._float(48),
            drs=bool(self._int(204)),
            pit_limiter=bool(self._int(248)),
        )


class SimulatorSource:
    """Deterministic-enough telemetry source for dashboard development."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.packet_id = 0

    def read(self) -> Telemetry:
        elapsed = time.monotonic() - self.started
        self.packet_id += 1
        phase = elapsed * 0.9
        speed = 145 + 45 * math.sin(phase)
        return Telemetry(
            timestamp=time.time(), packet_id=self.packet_id,
            speed_kmh=speed, rpm=int(5200 + 1800 * math.sin(phase * 1.7)),
            gear=4 if speed < 170 else 5, throttle=max(0.0, math.sin(phase) * 0.5 + 0.5),
            brake=max(0.0, -math.sin(phase * 1.3)), steering=0.18 * math.sin(phase * 0.7),
            fuel=42.7 - elapsed / 90, lateral_g=0.9 * math.sin(phase * 1.2),
            longitudinal_g=0.35 * math.cos(phase), drs=math.sin(phase) > 0.65,
            pit_limiter=False,
        )

