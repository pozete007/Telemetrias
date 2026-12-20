from __future__ import annotations

import math
import threading
import time
from queue import SimpleQueue

from .laps import LapStore, Persistence
from .sessions import SessionManager, SessionState
from .source import Telemetry, TelemetrySource


class TelemetryCapture:
    """One reader per source. Disk writes and UI requests never pace the reader."""

    INTERVAL = 1 / 100

    def __init__(self, source: TelemetrySource, store: LapStore, sessions: SessionManager | None):
        self.source = source
        self.sessions = sessions or SessionManager(local_store=store)
        self._stop = threading.Event()
        self._queue: SimpleQueue[tuple[Telemetry | None, dict | None, str] | None] = SimpleQueue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._processor = threading.Thread(target=self._process, name="telemetry-processing", daemon=True)
        self._disk: Persistence | None = None
        self._lock = threading.Lock()
        self._samples: list[dict] = []
        self._lap_id: int | None = None
        self._read_error = ""
        self._write_error = ""
        self._recording = False
        self.standings: dict | None = None

    @property
    def store(self) -> LapStore | None:
        return self.sessions.active_lap_store or self.sessions.viewed_lap_store

    @property
    def error(self) -> str:
        return (self._disk and self._disk.error) or self._write_error or self._read_error

    @property
    def state(self) -> SessionState:
        return self.sessions.state

    @property
    def indicator(self) -> tuple[str, str]:
        if self._write_error or (self._disk and self._disk.error):
            return "ERROR DE GRABACIÓN", "#ff5265"
        return self.state.indicator

    def start(self) -> None:
        self._disk = Persistence()
        self.sessions.set_persistence(self._disk)
        self._processor.start()
        self._reader.start()

    def stop(self) -> None:
        self._stop.set()
        if self._reader.ident is not None:
            self._reader.join()
            self._queue.put(None)
            self._processor.join()
        store = self.sessions.active_lap_store
        if store is not None:
            store.checkpoint()
        if self._disk:
            self.sessions.set_persistence(None)
            self._disk.stop()

    def _read(self) -> None:
        # On Windows before Python 3.13 monotonic() can tick only every 15.6 ms.
        deadline = time.perf_counter()
        next_standings = deadline
        previous = None
        last_packet = None
        while not self._stop.is_set():
            try:
                sample = self.source.read()
                state = SessionState.from_status(sample.status)
                if state == SessionState.ACTIVE:
                    if not all(math.isfinite(value) for value in (sample.throttle, sample.brake)):
                        raise ValueError("Lectura de pedales no válida")
                    board = None
                    if sample.packet_id != last_packet and deadline >= next_standings:
                        next_standings = deadline + 0.2
                        try:
                            board = self.source.read_standings(sample)
                        except Exception:
                            # A missing timing feed must not interrupt physics capture.
                            pass
                    last_packet = sample.packet_id
                    self._queue.put((sample, board, ""))
                elif state != previous:
                    # Send the transition once, even if graphics keeps ticking.
                    self._queue.put((sample, None, ""))
                    if state == SessionState.FINISHED:
                        last_packet = None
                previous = state
            except Exception as exc:
                if previous != SessionState.DISCONNECTED:
                    self._queue.put((None, None, str(exc)))
                previous = SessionState.DISCONNECTED
            deadline += self.INTERVAL
            now = time.perf_counter()
            if deadline <= now:
                # Skip missed deadlines instead of fabricating catch-up samples.
                deadline += (int((now - deadline) / self.INTERVAL) + 1) * self.INTERVAL
            time.sleep(deadline - now)

    def _process(self) -> None:
        while (item := self._queue.get()) is not None:
            sample, board, self._read_error = item
            try:
                self.record(sample)
                if board is not None:
                    self.standings = board
                self._write_error = ""
            except OSError as exc:
                self._write_error = str(exc)

    def record(self, sample: Telemetry | None) -> None:
        lap = self.sessions.record_telemetry(sample)
        with self._lock:
            if self.state == SessionState.FINISHED:
                self._samples = []
                self._lap_id = None
                self.standings = None
                self._recording = False
            if self.state != SessionState.ACTIVE or sample is None:
                return
            if lap is not None:
                # The store only appends to this list, including at repeated distances.
                self._recording = True
                self._lap_id = lap["id"]
                self._samples = lap["samples"]
            else:
                # Live display remains available after closing the recording session.
                if (self._recording or not self._samples
                        or self._samples[-1]["lap_number"] != sample.lap_number
                        or sample.normalized_car_position < self._samples[-1]["normalized_car_position"] - 0.5):
                    self._recording = False
                    # Keep unrecorded laps distinct from the store's positive IDs.
                    self._lap_id = min(0, self._lap_id or 0) - 1
                    self._samples = []
                if not self._samples or self._samples[-1]["packet_id"] != sample.packet_id:
                    self._samples.append(sample.to_dict())

    def since(self, lap_id: int | None, offset: int) -> tuple[int | None, list[dict]]:
        """Return the entire lap on a change, otherwise the unread suffix."""
        with self._lock:
            if lap_id == self._lap_id and offset > len(self._samples):
                return None, []
            if lap_id != self._lap_id:
                offset = 0
            return self._lap_id, self._samples[offset:]

    def latest(self) -> dict | None:
        with self._lock:
            if not self._samples:
                return None
            return {**self._samples[-1], "lap_id": self._lap_id}
