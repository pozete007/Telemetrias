from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Iterable


class LapStore:
    """Persists completed and in-progress laps as individual JSON records."""

    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = Path(__file__).resolve().parents[2] / "outputs" / "laps.json"
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._laps: list[dict[str, object]] = []
        self._current_id: int | None = None
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(payload, list):
                self._laps = [lap for lap in payload if isinstance(lap, dict)]
        except (json.JSONDecodeError, OSError):
            self._laps = []

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._laps, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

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
        with self._lock:
            lap = self.ensure_active()
            lap_id = int(lap["id"])
            stored = next(item for item in self._laps if int(item["id"]) == lap_id)
            samples = stored.setdefault("samples", [])
            if hasattr(telemetry, "to_dict"):
                samples.append(telemetry.to_dict())
            elif isinstance(telemetry, dict):
                samples.append(dict(telemetry))
            self._save()
            return lap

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
        with self._lock:
            return [{"id": lap["id"], "name": lap["name"], "completed": lap["completed"],
                     "sample_count": len(lap.get("samples", []))} for lap in reversed(self._laps)]

    def get(self, lap_id: int) -> dict[str, object] | None:
        with self._lock:
            lap = next((item for item in self._laps if int(item["id"]) == lap_id), None)
            return json.loads(json.dumps(lap)) if lap is not None else None

    def get_many(self, lap_ids: Iterable[int]) -> list[dict[str, object]]:
        return [lap for lap_id in lap_ids if (lap := self.get(lap_id)) is not None]
