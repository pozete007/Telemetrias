from __future__ import annotations

import ctypes
import json
import math
import struct
import time
from dataclasses import dataclass
from typing import Protocol

from .standings import SESSION_NAMES, StandingsCache, lap_time, simulated_standings


AC_OFF = 0
AC_REPLAY = 1
AC_LIVE = 2
AC_PAUSE = 3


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
    lap_number: int = 0
    session_id: int = 0
    completed_laps: int = 0
    i_current_time: int = 0
    i_last_time: int = 0
    i_best_time: int = 0
    normalized_car_position: float = 0.0
    session: int = 0
    status: int = 0
    is_in_pit: bool = False
    track: str = ""
    track_configuration: str = ""
    car_coordinates: tuple[float, float, float] = (0.0, 0.0, 0.0)
    car_model: str = ""
    track_spline_length: float = 0.0
    tyre_core_temperature: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    tyre_compound: str = ""
    number_of_laps: int = 0
    session_time_left: float = 0.0  # milliseconds

    def to_dict(self) -> dict[str, object]:
        # All fields are scalars or immutable tuples. Keep the original floats.
        return {key: getattr(self, key) for key in Telemetry.__slots__}


class TelemetrySource(Protocol):
    def read(self) -> Telemetry: ...

    def read_standings(self, sample: Telemetry) -> dict: ...


def live_timing(sample: dict | None) -> dict[str, str]:
    """Format the latest graphics sample once per UI refresh, outside the lap journal."""
    if not sample or sample["status"] == AC_OFF:
        return {"session": "—", "lap": "—", "remaining": "", "current": "—", "last": "—", "best": "—"}

    session = sample["session"]
    lap = sample["completed_laps"] + 1
    total = sample["number_of_laps"]
    remaining = sample["session_time_left"]
    progress = str(lap)
    countdown = ""
    # Ignore placeholder totals outside races and unbounded clocks (e.g. FLT_MAX).
    if session == 2 and 0 < total <= 10_000:
        progress = f"{min(lap, total)}/{total}"
    elif session in SESSION_NAMES and 0 < remaining <= 86_400_000:
        minutes, seconds = divmod(math.ceil(remaining / 1000), 60)
        countdown = f"{minutes:02d}:{seconds:02d}"
    return {
        "session": SESSION_NAMES.get(session, "—"), "lap": progress, "remaining": countdown,
        "current": "00:00.000" if sample["i_current_time"] == 0 else lap_time(sample["i_current_time"]),
        "last": lap_time(sample["i_last_time"]),
        "best": lap_time(sample["i_best_time"]),
    }


_FLOAT4 = ctypes.c_float
_INT4 = ctypes.c_int32
_WCHAR16 = ctypes.c_uint16


# AC's Windows pages use 4-byte packing and 16-bit wchar_t fields.
class _PhysicsPage(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("packetId", _INT4), ("gas", _FLOAT4), ("brake", _FLOAT4), ("fuel", _FLOAT4),
        ("gear", _INT4), ("rpms", _INT4), ("steerAngle", _FLOAT4), ("speedKmh", _FLOAT4),
        ("velocity", _FLOAT4 * 3), ("accG", _FLOAT4 * 3),
        ("wheelSlip", _FLOAT4 * 4), ("wheelLoad", _FLOAT4 * 4),
        ("wheelsPressure", _FLOAT4 * 4), ("wheelAngularSpeed", _FLOAT4 * 4),
        ("tyreWear", _FLOAT4 * 4), ("tyreDirtyLevel", _FLOAT4 * 4),
        ("tyreCoreTemperature", _FLOAT4 * 4), ("camberRAD", _FLOAT4 * 4),
        ("suspensionTravel", _FLOAT4 * 4), ("drs", _FLOAT4), ("tc", _FLOAT4),
        ("heading", _FLOAT4), ("pitch", _FLOAT4), ("roll", _FLOAT4), ("cgHeight", _FLOAT4),
        ("carDamage", _FLOAT4 * 5), ("numberOfTyresOut", _INT4), ("pitLimiterOn", _INT4),
        ("abs", _FLOAT4), ("kersCharge", _FLOAT4), ("kersInput", _FLOAT4),
        ("autoShifterOn", _INT4), ("rideHeight", _FLOAT4 * 2), ("turboBoost", _FLOAT4),
        ("ballast", _FLOAT4), ("airDensity", _FLOAT4), ("airTemp", _FLOAT4),
        ("roadTemp", _FLOAT4), ("localAngularVel", _FLOAT4 * 3), ("finalFF", _FLOAT4),
        ("performanceMeter", _FLOAT4), ("engineBrake", _INT4), ("ersRecoveryLevel", _INT4),
        ("ersPowerLevel", _INT4), ("ersHeatCharging", _INT4), ("ersIsCharging", _INT4),
        ("kersCurrentKJ", _FLOAT4), ("drsAvailable", _INT4), ("drsEnabled", _INT4),
        ("brakeTemp", _FLOAT4 * 4), ("clutch", _FLOAT4), ("tyreTempI", _FLOAT4 * 4),
        ("tyreTempM", _FLOAT4 * 4), ("tyreTempO", _FLOAT4 * 4),
        ("isAIControlled", _INT4), ("tyreContactPoint", (_FLOAT4 * 3) * 4),
        ("tyreContactNormal", (_FLOAT4 * 3) * 4), ("tyreContactHeading", (_FLOAT4 * 3) * 4),
        ("brakeBias", _FLOAT4),
    ]


class _GraphicsPage(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("packetId", _INT4), ("status", _INT4), ("session", _INT4),
        ("currentTime", _WCHAR16 * 15), ("lastTime", _WCHAR16 * 15),
        ("bestTime", _WCHAR16 * 15), ("split", _WCHAR16 * 15),
        ("completedLaps", _INT4), ("position", _INT4), ("iCurrentTime", _INT4),
        ("iLastTime", _INT4), ("iBestTime", _INT4), ("sessionTimeLeft", _FLOAT4),
        ("distanceTraveled", _FLOAT4), ("isInPit", _INT4), ("currentSectorIndex", _INT4),
        ("lastSectorTime", _INT4), ("numberOfLaps", _INT4), ("tyreCompound", _WCHAR16 * 33),
        ("replayTimeMultiplier", _FLOAT4), ("normalizedCarPosition", _FLOAT4),
        ("carCoordinates", _FLOAT4 * 3), ("penaltyTime", _FLOAT4), ("flag", _INT4),
        ("idealLineOn", _INT4), ("isInPitLane", _INT4), ("surfaceGrip", _FLOAT4),
        ("mandatoryPitDone", _INT4), ("windSpeed", _FLOAT4), ("windDirection", _FLOAT4),
    ]


class _StaticPage(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("smVersion", _WCHAR16 * 15), ("acVersion", _WCHAR16 * 15),
        ("numberOfSessions", _INT4), ("numCars", _INT4),
        ("carModel", _WCHAR16 * 33), ("track", _WCHAR16 * 33),
        ("playerName", _WCHAR16 * 33), ("playerSurname", _WCHAR16 * 33),
        ("playerNick", _WCHAR16 * 33), ("sectorCount", _INT4),
        ("maxTorque", _FLOAT4), ("maxPower", _FLOAT4), ("maxRpm", _INT4),
        ("maxFuel", _FLOAT4), ("suspensionMaxTravel", _FLOAT4 * 4),
        ("tyreRadius", _FLOAT4 * 4), ("maxTurboBoost", _FLOAT4),
        ("deprecated1", _FLOAT4), ("deprecated2", _FLOAT4), ("penaltiesEnabled", _INT4),
        ("aidFuelRate", _FLOAT4), ("aidTireRate", _FLOAT4), ("aidMechanicalDamage", _FLOAT4),
        ("aidAllowTyreBlankets", _INT4), ("aidStability", _FLOAT4), ("aidAutoClutch", _INT4),
        ("aidAutoBlip", _INT4), ("hasDRS", _INT4), ("hasERS", _INT4), ("hasKERS", _INT4),
        ("kersMaxJ", _FLOAT4), ("engineBrakeSettingsCount", _INT4),
        ("ersPowerControllerCount", _INT4), ("trackSPlineLength", _FLOAT4),
        ("trackConfiguration", _WCHAR16 * 33), ("ersMaxJ", _FLOAT4),
    ]


_PHYSICS_LAYOUT_SIZE = ctypes.sizeof(_PhysicsPage)
_GRAPHICS_LAYOUT_SIZE = ctypes.sizeof(_GraphicsPage)
_STATIC_LAYOUT_SIZE = ctypes.sizeof(_StaticPage)
_PHYSICS_READ_SIZE = _PhysicsPage.pitLimiterOn.offset + ctypes.sizeof(_INT4)
_GRAPHICS_READ_SIZE = _GraphicsPage.isInPitLane.offset + ctypes.sizeof(_INT4)
_GRAPHICS_MIN_READ_SIZE = _GraphicsPage.carCoordinates.offset
_STATIC_READ_SIZE = _StaticPage.trackConfiguration.offset + ctypes.sizeof(_WCHAR16) * 33
_STATIC_MIN_READ_SIZE = _StaticPage.track.offset + ctypes.sizeof(_WCHAR16) * 33

assert (_PhysicsPage.packetId.offset, _PhysicsPage.gas.offset, _PhysicsPage.brake.offset) == (0, 4, 8)
assert (_PHYSICS_LAYOUT_SIZE, _PhysicsPage.speedKmh.offset, _PhysicsPage.drs.offset,
        _PhysicsPage.pitLimiterOn.offset) == (568, 28, 200, 248)
assert (_GRAPHICS_LAYOUT_SIZE, _GraphicsPage.completedLaps.offset, _GraphicsPage.isInPit.offset,
        _GraphicsPage.normalizedCarPosition.offset, _GraphicsPage.carCoordinates.offset) == (
            296, 132, 160, 248, 252)
assert (_STATIC_LAYOUT_SIZE, _StaticPage.carModel.offset, _StaticPage.track.offset,
        _StaticPage.trackSPlineLength.offset, _StaticPage.trackConfiguration.offset) == (
            596, 68, 134, 520, 524)


FILE_MAP_READ = 0x0004


class TelemetryUnavailableError(RuntimeError):
    """Raised when Assetto Corsa shared memory is not currently readable."""


class _Win32MappingAPI(Protocol):
    def OpenFileMappingW(self, access: int, inherit: bool, name: str) -> int | None: ...

    def MapViewOfFile(
        self, handle: ctypes.c_void_p, access: int, offset_high: int,
        offset_low: int, bytes_to_map: int
    ) -> int | None: ...

    def UnmapViewOfFile(self, address: ctypes.c_void_p) -> int: ...

    def CloseHandle(self, handle: ctypes.c_void_p) -> int: ...


class _MappedBlock:
    def __init__(self, api: _Win32MappingAPI, handle: int, address: int, mapped_size: int) -> None:
        self.api = api
        self.handle = handle
        self.address = address
        self.mapped_size = mapped_size

    def read(self, offset: int, fmt: str) -> tuple[bytes | float | int, ...]:
        size = struct.calcsize(fmt)
        if offset < 0 or offset + size > self.mapped_size:
            raise TelemetryUnavailableError("El bloque de memoria compartida es más pequeño de lo esperado.")
        return struct.unpack(fmt, ctypes.string_at(self.address + offset, size))

    def close(self) -> None:
        error: OSError | None = None
        try:
            if self.address and not self.api.UnmapViewOfFile(ctypes.c_void_p(self.address)):
                error = OSError("UnmapViewOfFile failed.")
        finally:
            self.address = 0
            try:
                if self.handle and not self.api.CloseHandle(ctypes.c_void_p(self.handle)):
                    error = error or OSError("CloseHandle failed.")
            finally:
                self.handle = 0
        if error is not None:
            raise error


class AssettoCorsaSource:
    """Reads Assetto Corsa mappings using Win32 read-only views."""

    MAP_NAME = "Local\\acpmf_physics"
    GRAPHICS_MAP_NAME = "Local\\acpmf_graphics"
    STATIC_MAP_NAME = "Local\\acpmf_static"
    TIMING_MAP_NAME = "Local\\AcTools.CSP.Limited.ACTiming.v1"
    TIMING_SIZE = 4 + 131072
    MAPPINGS = (
        (MAP_NAME, _PHYSICS_READ_SIZE, _PHYSICS_READ_SIZE),
        (GRAPHICS_MAP_NAME, _GRAPHICS_READ_SIZE, _GRAPHICS_MIN_READ_SIZE),
        (STATIC_MAP_NAME, _STATIC_READ_SIZE, _STATIC_MIN_READ_SIZE),
    )

    def __init__(self, retry_interval: float = 1.0, stale_timeout: float = 2.0,
                 api: _Win32MappingAPI | None = None, clock=time.monotonic) -> None:
        if api is None and (not hasattr(ctypes, "WinDLL") or not hasattr(ctypes, "get_last_error")):
            raise RuntimeError("La lectura de Assetto Corsa requiere Windows.")
        self._api = api if api is not None else self._load_kernel32()
        self.retry_interval = max(0.0, retry_interval)
        self.stale_timeout = max(0.1, stale_timeout)
        self._clock = clock
        self._blocks: dict[str, _MappedBlock] = {}
        self._next_retry_at = 0.0
        self._last_packet_id: int | None = None
        self._last_packet_change = 0.0
        self._standings = StandingsCache()
        self._last_csp_page: dict | None = None
        self._closed = False

    @staticmethod
    def _load_kernel32() -> _Win32MappingAPI:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenFileMappingW.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p)
        kernel32.OpenFileMappingW.restype = ctypes.c_void_p
        kernel32.MapViewOfFile.argtypes = (
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t
        )
        kernel32.MapViewOfFile.restype = ctypes.c_void_p
        kernel32.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
        kernel32.UnmapViewOfFile.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        kernel32.CloseHandle.restype = ctypes.c_int
        return kernel32

    def _error_detail(self) -> str:
        error = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
        return f" (WinError {error})" if error else ""

    def _connect(self) -> None:
        opened: dict[str, _MappedBlock] = {}
        try:
            for name, required_size, minimum_size in self.MAPPINGS:
                handle = self._api.OpenFileMappingW(FILE_MAP_READ, False, name)
                if not handle:
                    raise TelemetryUnavailableError(
                        f"Esperando el bloque {name}.{self._error_detail()}"
                    )
                address = self._api.MapViewOfFile(
                    ctypes.c_void_p(handle), FILE_MAP_READ, 0, 0, required_size
                )
                mapped_size = required_size
                if not address and minimum_size < required_size:
                    address = self._api.MapViewOfFile(
                        ctypes.c_void_p(handle), FILE_MAP_READ, 0, 0, minimum_size
                    )
                    mapped_size = minimum_size
                if not address:
                    self._api.CloseHandle(ctypes.c_void_p(handle))
                    raise TelemetryUnavailableError(
                        f"No se pudo leer el bloque {name}.{self._error_detail()}"
                    )
                opened[name] = _MappedBlock(self._api, int(handle), int(address), mapped_size)
        except Exception:
            for block in opened.values():
                block.close()
            raise
        # Reopening an unchanged live page is not evidence of fresh telemetry.
        self._blocks = opened

    def _ensure_connected(self) -> None:
        if self._closed:
            raise TelemetryUnavailableError("La fuente de telemetría está cerrada.")
        if self._blocks:
            return
        now = self._clock()
        if now < self._next_retry_at:
            raise TelemetryUnavailableError("Esperando que Assetto Corsa publique la telemetría.")
        try:
            self._connect()
        except TelemetryUnavailableError:
            self._next_retry_at = now + self.retry_interval
            raise

    def _read_int(self, block: str, offset: int) -> int:
        return int(self._blocks[block].read(offset, "<i")[0])

    def _read_float(self, block: str, offset: int) -> float:
        return float(self._blocks[block].read(offset, "<f")[0])

    def _read_string(self, block: str, offset: int, length: int) -> str:
        raw = self._blocks[block].read(offset, f"<{length * 2}s")[0]
        assert isinstance(raw, bytes)
        return raw.decode("utf-16-le", errors="replace").split("\0", 1)[0].strip()

    def _disconnect(self) -> None:
        blocks, self._blocks = self._blocks, {}
        first_error: OSError | None = None
        for block in blocks.values():
            try:
                block.close()
            except OSError as error:
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error

    def close(self) -> None:
        self._closed = True
        self._disconnect()

    def __enter__(self) -> AssettoCorsaSource:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def _completed_laps(self) -> int:
        completed_laps = self._read_int(self.GRAPHICS_MAP_NAME, _GraphicsPage.completedLaps.offset)
        return completed_laps if 0 <= completed_laps <= 10000 else 0

    def _session_id(self) -> int:
        return self._read_int(self.GRAPHICS_MAP_NAME, _GraphicsPage.session.offset)

    def _tyre_core_temperature(self) -> tuple[float, float, float, float]:
        values = self._blocks[self.MAP_NAME].read(
            _PhysicsPage.tyreCoreTemperature.offset, "<4f"
        )
        return tuple(max(0.0, float(value)) for value in values)

    def _coordinates(self) -> tuple[float, float, float]:
        if self._blocks[self.GRAPHICS_MAP_NAME].mapped_size < _GRAPHICS_READ_SIZE:
            return (0.0, 0.0, 0.0)
        values = self._blocks[self.GRAPHICS_MAP_NAME].read(
            _GraphicsPage.carCoordinates.offset, "<3f"
        )
        return tuple(float(value) for value in values)

    def _timing_page(self) -> dict | None:
        # A short-lived view lets CSP unload/restart independently of the three AC pages.
        handle = self._api.OpenFileMappingW(FILE_MAP_READ, False, self.TIMING_MAP_NAME)
        if not handle:
            return None
        address = self._api.MapViewOfFile(ctypes.c_void_p(handle), FILE_MAP_READ, 0, 0, self.TIMING_SIZE)
        block = _MappedBlock(self._api, handle, address or 0, self.TIMING_SIZE)
        try:
            if not address:
                return None
            for _ in range(2):
                sequence = block.read(0, "<I")[0]
                if not sequence or sequence % 2:
                    continue
                payload = block.read(4, f"<{self.TIMING_SIZE - 4}s")[0]
                if sequence == block.read(0, "<I")[0]:
                    return json.loads(payload.split(b"\0", 1)[0])
            return None
        finally:
            block.close()

    def read_standings(self, sample: Telemetry) -> dict:
        static, graphics = self.STATIC_MAP_NAME, self.GRAPHICS_MAP_NAME
        full = self._blocks[static].mapped_size >= _STATIC_READ_SIZE
        count = self._read_int(static, _StaticPage.sectorCount.offset) if full else 0
        try:
            # An odd sequence means CSP is writing. Reuse its last complete
            # page only while it still passes the normal freshness checks.
            page = self._timing_page() or self._last_csp_page
            if (page and abs(sample.timestamp - page["timestamp"]) <= 3
                    and page["session"] == sample.session and page["track"] == sample.track
                    and (not full or page["layout"] == sample.track_configuration)
                    and isinstance(page["drivers"], list) and page["drivers"]):
                board = self._standings.build(sample, page["drivers"], count or page["sectors"], "csp")
                self._last_csp_page = page
                return board
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
            # Missing or incompatible companion data must never interrupt the lap recorder.
            pass

        self._last_csp_page = None
        name = ""
        if full:
            name = " ".join(self._read_string(static, field.offset, 33) for field in
                            (_StaticPage.playerName, _StaticPage.playerSurname)).strip()
            name = name or self._read_string(static, _StaticPage.playerNick.offset, 33)
        sector = self._read_int(graphics, _GraphicsPage.currentSectorIndex.offset)
        splits = [None] * count if 0 < count <= 64 else []
        if 0 < sector < len(splits):
            splits[sector - 1] = self._read_int(graphics, _GraphicsPage.lastSectorTime.offset)
        pit = sample.is_in_pit or (self._blocks[graphics].mapped_size >= _GRAPHICS_READ_SIZE
                                   and self._read_int(graphics, _GraphicsPage.isInPitLane.offset))
        player = dict(id=0, driver=name, car=sample.car_model, tyre=sample.tyre_compound,
                      position=self._read_int(graphics, _GraphicsPage.position.offset),
                      laps=sample.completed_laps, current=splits, last=sample.i_last_time,
                      best=sample.i_best_time, state="pit" if pit else "track")
        return self._standings.build(sample, [player], count, "player")

    def read(self) -> Telemetry:
        self._ensure_connected()
        try:
            # Copy the packet identifier and both float32 pedals in one read.
            packet_id, gas, brake = self._blocks[self.MAP_NAME].read(
                _PhysicsPage.packetId.offset, "<iff"
            )
            graphics = self.GRAPHICS_MAP_NAME
            status = self._read_int(graphics, _GraphicsPage.status.offset)
            now = self._clock()
            # Graphics can change state while the physics packet is frozen.
            # Give the first live packet a fresh timeout even if its ID repeats.
            if status != AC_LIVE:
                self._last_packet_id = None
            elif packet_id != self._last_packet_id:
                self._last_packet_id = packet_id
                self._last_packet_change = now
            elif now - self._last_packet_change >= self.stale_timeout:
                self._disconnect()
                self._next_retry_at = now + self.retry_interval
                raise TelemetryUnavailableError("La telemetría de Assetto Corsa dejó de actualizarse.")

            static = self.STATIC_MAP_NAME
            physics = self.MAP_NAME
            completed = self._completed_laps()
            session = self._session_id()
            remaining = self._read_float(graphics, _GraphicsPage.sessionTimeLeft.offset)
            sample = Telemetry(
                timestamp=time.time(),
                packet_id=packet_id,
                speed_kmh=self._read_float(physics, _PhysicsPage.speedKmh.offset),
                rpm=self._read_int(physics, _PhysicsPage.rpms.offset),
                gear=self._read_int(physics, _PhysicsPage.gear.offset),
                throttle=gas,
                brake=brake,
                # SPageFilePhysics.steerAngle is the native AC value in radians;
                # presentation layers convert it to degrees for the chart.
                steering=self._read_float(physics, _PhysicsPage.steerAngle.offset),
                fuel=self._read_float(physics, _PhysicsPage.fuel.offset),
                lateral_g=self._read_float(physics, _PhysicsPage.accG.offset + 8),
                longitudinal_g=self._read_float(physics, _PhysicsPage.accG.offset + 4),
                drs=bool(self._read_float(physics, _PhysicsPage.drs.offset)),
                pit_limiter=bool(self._read_int(physics, _PhysicsPage.pitLimiterOn.offset)),
                lap_number=completed,
                session_id=session,
                completed_laps=completed,
                number_of_laps=self._read_int(graphics, _GraphicsPage.numberOfLaps.offset),
                session_time_left=remaining if math.isfinite(remaining) else 0.0,
                i_current_time=self._read_int(graphics, _GraphicsPage.iCurrentTime.offset),
                i_last_time=self._read_int(graphics, _GraphicsPage.iLastTime.offset),
                i_best_time=self._read_int(graphics, _GraphicsPage.iBestTime.offset),
                normalized_car_position=max(
                    0.0, min(1.0, self._read_float(
                        graphics, _GraphicsPage.normalizedCarPosition.offset
                    ))
                ),
                session=session,
                status=status,
                is_in_pit=bool(self._read_int(graphics, _GraphicsPage.isInPit.offset)),
                track=self._read_string(static, _StaticPage.track.offset, 33),
                track_configuration=(
                    self._read_string(static, _StaticPage.trackConfiguration.offset, 33)
                    if self._blocks[static].mapped_size >= _STATIC_READ_SIZE else ""
                ),
                car_coordinates=self._coordinates(),
                car_model=self._read_string(static, _StaticPage.carModel.offset, 33),
                track_spline_length=self._read_float(
                    static, _StaticPage.trackSPlineLength.offset
                ) if self._blocks[static].mapped_size >= _STATIC_READ_SIZE else 0.0,
                tyre_core_temperature=self._tyre_core_temperature(),
                tyre_compound=self._read_string(graphics, _GraphicsPage.tyreCompound.offset, 33),
            )
            if status == AC_LIVE:
                self._standings.observe(sample)
            elif status == AC_OFF:
                self._standings = StandingsCache()
                self._last_csp_page = None
                # Release our handles so a new game process can replace the pages.
                self._disconnect()
                self._next_retry_at = now + self.retry_interval
            return sample
        except TelemetryUnavailableError:
            raise
        except (OSError, ValueError, struct.error) as error:
            self._disconnect()
            self._next_retry_at = self._clock() + self.retry_interval
            raise TelemetryUnavailableError(f"Se perdió la lectura de Assetto Corsa: {error}") from error


class SimulatorSource:
    """Cycle through a three-lap race, timed qualifying and unlimited hotlaps."""

    LAP_SECONDS = (27.0, 25.5, 24.8)
    SESSION_TYPES = (2, 1, 3)

    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.packet_id = 0
        self._standings = StandingsCache()

    def read_standings(self, sample: Telemetry) -> dict:
        elapsed = sum(self.LAP_SECONDS[:sample.completed_laps]) + sample.i_current_time / 1000
        lap_length = self.LAP_SECONDS[min(sample.completed_laps, len(self.LAP_SECONDS) - 1)]
        return simulated_standings(sample, elapsed, round(lap_length * 1000), self._standings)

    def read(self) -> Telemetry:
        elapsed = time.perf_counter() - self.started
        # Leave a short run-out to register the last crossing before switching sessions.
        duration = sum(self.LAP_SECONDS)
        cycle, session_elapsed = divmod(elapsed, duration + 3)
        session = self.SESSION_TYPES[int(cycle) % len(self.SESSION_TYPES)]
        lap_index = 0
        lap_elapsed = session_elapsed
        for lap_length in self.LAP_SECONDS:
            if lap_elapsed >= lap_length:
                lap_elapsed -= lap_length
                lap_index += 1
            else:
                break

        lap_length = self.LAP_SECONDS[min(lap_index, len(self.LAP_SECONDS) - 1)]
        position = max(0.0, min(1.0, lap_elapsed / lap_length))
        phase = position * math.tau

        brake_zones = ((0.08, 0.16), (0.31, 0.39), (0.52, 0.59), (0.67, 0.73), (0.87, 0.92))
        brake = 0.0
        for start, end in brake_zones:
            if start <= position <= end:
                brake = max(brake, math.sin((position - start) / (end - start) * math.pi))

        acceleration = 1.0 - brake * 0.72
        if position < 0.07 or position > 0.94:
            acceleration = 1.0

        straights = math.exp(-((position - 0.24) / 0.10) ** 2)
        straights += math.exp(-((position - 0.80) / 0.09) ** 2)
        speed = 72.0 + straights * 238.0 - brake * 142.0 + math.sin(phase * 2.0) * (3.0 + lap_index)
        speed = max(72.0, speed)

        if speed > 300:
            gear = 7
        elif speed > 245:
            gear = 6
        elif speed > 180:
            gear = 5
        elif speed > 130:
            gear = 4
        elif speed > 85:
            gear = 3
        else:
            gear = 2

        rpm = int(max(4200, min(13200, 6200 + speed * 25 + math.sin(phase * 3) * 650)))
        throttle = max(0.0, acceleration)
        steering = 0.35 * math.sin(phase) + 0.18 * math.sin(phase * 3)
        lateral_g = 0.22 + abs(steering) * 1.45
        longitudinal_g = acceleration * 0.42 - brake * 1.05

        lap_times = [round(seconds * 1000) for seconds in self.LAP_SECONDS[:lap_index]]

        left_load = max(0.0, -steering)
        right_load = max(0.0, steering)
        tyre_temperatures = (
            83.2 + brake * 16.0 + left_load * 18.0 + math.sin(phase) * 3.0,
            81.1 + brake * 16.0 + right_load * 18.0 - math.sin(phase) * 2.0,
            78.6 + brake * 12.0 + left_load * 8.0 + lap_index * 2.0,
            80.3 + brake * 12.0 + right_load * 8.0 + lap_index * 2.5,
        )

        self.packet_id += 1
        return Telemetry(
            timestamp=time.time(), packet_id=self.packet_id,
            speed_kmh=speed, rpm=rpm, gear=gear,
            throttle=throttle, brake=brake,
            steering=steering, fuel=max(18.0, 58.0 - elapsed / 55),
            lateral_g=lateral_g, longitudinal_g=longitudinal_g,
            drs=(0.18 < position < 0.31) or (0.72 < position < 0.84),
            pit_limiter=False,
            lap_number=lap_index,
            session_id=session,
            completed_laps=lap_index,
            number_of_laps=len(self.LAP_SECONDS) if session == 2 else 0,
            session_time_left=max(0.0, duration - session_elapsed) * 1000 if session == 1 else 0.0,
            i_current_time=int(lap_elapsed * 1000),
            i_last_time=lap_times[-1] if lap_times else 0,
            i_best_time=min(lap_times, default=0),
            normalized_car_position=position,
            session=session,
            status=AC_LIVE,
            is_in_pit=False,
            track="monza",
            car_model="ks_ferrari_488_gt3",
            track_spline_length=5793.0,
            tyre_core_temperature=tyre_temperatures,
            tyre_compound="MEDIUM",
        )


TYRE_TEMP_THRESHOLDS = {
    "SOFT": {"cold": 75.0, "optimal": 95.0, "hot": 105.0},
    "MEDIUM": {"cold": 80.0, "optimal": 100.0, "hot": 110.0},
    "HARD": {"cold": 85.0, "optimal": 105.0, "hot": 115.0},
    "INTERMEDIATE": {"cold": 55.0, "optimal": 75.0, "hot": 85.0},
    "WET": {"cold": 35.0, "optimal": 55.0, "hot": 65.0},
}

