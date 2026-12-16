from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Iterable


class LapStore:
    """Persists completed and in-progress laps as individual JSON records."""

    def __init__(self, path: str | Path | None = None, metadata: dict[str, object] | None = None) -> None:
        if path is None:
            path = Path(__file__).resolve().parents[2] / "outputs" / "laps.json"
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._laps: list[dict[str, object]] = []
        self.metadata = metadata
        self._current_id: int | None = None
        self._tracked_lap_number: int | None = None
        self._tracked_normalized_position: float | None = None
        self._pending_lap_number: int | None = None
        self._tracked_session_id: tuple[int, int, str, str] | None = None
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                self._laps = [lap for lap in payload if isinstance(lap, dict)]
            elif isinstance(payload, dict):
                laps = payload.get("laps")
                if isinstance(laps, list):
                    self._laps = [lap for lap in laps if isinstance(lap, dict)]
                if self.metadata is None and isinstance(payload.get("metadata"), dict):
                    self.metadata = dict(payload["metadata"])
        except (json.JSONDecodeError, OSError):
            self._laps = []

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        payload: object = self._laps
        if self.metadata is not None:
            payload = {"metadata": self.metadata, "laps": self._laps}
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def set_metadata(self, metadata: dict[str, object]) -> None:
        with self._lock:
            self.metadata = dict(metadata)
            self._save()

    def ensure_active(self) -> dict[str, object]:
        with self._lock:
            if self._current_id is not None:
                lap = self.get(self._current_id)
                if lap is not None:
                    return lap
            return self.start_lap()

    def start_lap(self, name: str | None = None) -> dict[str, object]:
        with self._lock:
            if self._current_id is not None:
                self.finish_lap()
            lap_id = max((int(lap["id"]) for lap in self._laps), default=0) + 1
            lap = {"id": lap_id, "name": name or f"Vuelta {lap_id}", "completed": False, "samples": []}
            self._laps.append(lap)
            self._current_id = lap_id
            self._save()
            return lap.copy()

    def record(self, telemetry: object) -> dict[str, object]:
        if isinstance(telemetry, dict):
            lap_number = telemetry.get("lap_number")
            session_id = telemetry.get("session_id")
        else:
            lap_number = getattr(telemetry, "lap_number", None)
            session_id = getattr(telemetry, "session_id", None)
        return self.record_lap(telemetry, lap_number=int(lap_number or 0), session_id=int(session_id or 0))

    def finish_lap(self, lap_id: int | None = None) -> dict[str, object] | None:
        with self._lock:
            target_id = lap_id if lap_id is not None else self._current_id
            if target_id is None:
                return None
            lap = next((item for item in self._laps if int(item["id"]) == target_id), None)
            if lap is not None:
                lap["completed"] = True
                self._save()
            if self._current_id == target_id:
                self._current_id = None
            return lap.copy() if lap is not None else None

    def list_laps(self) -> list[dict[str, object]]:
        """Return laps newest first."""
        with self._lock:
            return [{"id": lap["id"], "name": lap["name"], "completed": lap["completed"],
                     "sample_count": len(lap.get("samples", []))} for lap in reversed(self._laps)]

    def get(self, lap_id: int) -> dict[str, object] | None:
        with self._lock:
            lap = next((item for item in self._laps if int(item["id"]) == lap_id), None)
            return json.loads(json.dumps(lap)) if lap is not None else None

    def get_many(self, lap_ids: Iterable[int]) -> list[dict[str, object]]:
        return [lap for lap_id in lap_ids if (lap := self.get(lap_id)) is not None]

    def record_lap(self, telemetry: object, lap_number: int | None = None, session_id: int | None = None) -> dict[str, object]:
        with self._lock:
            if isinstance(telemetry, dict):
                completed = int(telemetry.get("completed_laps", telemetry.get("lap_number", lap_number or 0)))
                session_id = int(telemetry.get("session_id", telemetry.get("session", session_id or 0)))
                status = int(telemetry.get("status", 0))
                track = str(telemetry.get("track", ""))
                car_model = str(telemetry.get("car_model", ""))
            else:
                completed = int(getattr(telemetry, "completed_laps", getattr(telemetry, "lap_number", lap_number or 0)))
                session_id = int(getattr(telemetry, "session_id", getattr(telemetry, "session", session_id or 0)))
                status = int(getattr(telemetry, "status", 0))
                track = str(getattr(telemetry, "track", ""))
                car_model = str(getattr(telemetry, "car_model", ""))

            raw_position = (telemetry.get("normalized_car_position") if isinstance(telemetry, dict)
                            else getattr(telemetry, "normalized_car_position", None))
            try:
                normalized_position = max(0.0, min(1.0, float(raw_position)))
            except (TypeError, ValueError):
                normalized_position = None

            session_key = (session_id, status, track, car_model)
            session_changed = self._tracked_session_id is not None and session_key != self._tracked_session_id
            if session_changed:
                self._pending_lap_number = None
            elif self._pending_lap_number is not None:
                if completed >= self._pending_lap_number:
                    self._pending_lap_number = None
                else:
                    completed = self._pending_lap_number
            lap_restarted = self._tracked_lap_number is not None and completed < self._tracked_lap_number
            position_restarted = (
                normalized_position is not None
                and self._tracked_normalized_position is not None
                and normalized_position < self._tracked_normalized_position - 0.5
            )
            if (position_restarted and not session_changed
                    and completed == self._tracked_lap_number):
                # The position can wrap one packet before completed_laps updates.
                completed = self._tracked_lap_number + 1
                self._pending_lap_number = completed

            if session_changed:
                if self._current_id is not None:
                    lap = next((item for item in self._laps if int(item["id"]) == self._current_id), None)
                    if lap is not None:
                        lap["completed"] = False
                        lap["incomplete"] = True
                        self._save()
                    self._current_id = None
                lap = self.start_lap(f"Vuelta {completed + 1}")
            elif lap_restarted:
                if self._current_id is not None:
                    lap = next((item for item in self._laps if int(item["id"]) == self._current_id), None)
                    if lap is not None:
                        lap["completed"] = False
                        lap["incomplete"] = True
                        self._save()
                    self._current_id = None
                lap = self.start_lap(f"Vuelta {completed + 1}")
            elif self._tracked_lap_number is not None and completed > self._tracked_lap_number:
                if self._current_id is not None:
                    lap = next((item for item in self._laps if int(item["id"]) == self._current_id), None)
                    if lap is not None:
                        lap["completed"] = True
                        lap["incomplete"] = False
                        lap["completed_laps"] = self._tracked_lap_number
                        self._save()
                    self._current_id = None
                lap = self.start_lap(f"Vuelta {completed + 1}")
            else:
                lap = self.ensure_active()

            self._tracked_lap_number = completed
            self._tracked_normalized_position = normalized_position
            self._tracked_session_id = session_key

            lap_id = int(lap["id"])
            stored = next(item for item in self._laps if int(item["id"]) == lap_id)
            stored.setdefault("session_id", session_id)
            stored.setdefault("status", status)
            stored.setdefault("track", track)
            stored.setdefault("car_model", car_model)
            stored.setdefault("completed_laps", completed)
            samples = stored.setdefault("samples", [])
            if hasattr(telemetry, "to_dict"):
                sample = telemetry.to_dict()
            elif isinstance(telemetry, dict):
                sample = dict(telemetry)
            else:
                sample = {"telemetry": str(telemetry)}

            packet_id = sample.get("packet_id")
            timestamp = sample.get("timestamp")
            if packet_id is not None:
                duplicate = any(
                    isinstance(previous, dict) and previous.get("packet_id") == packet_id
                    for previous in samples
                )
            elif timestamp is not None:
                duplicate = any(
                    isinstance(previous, dict) and previous.get("timestamp") == timestamp
                    for previous in samples
                )
            else:
                duplicate = False
            if not duplicate:
                samples.append(sample)
                self._save()
            return lap
