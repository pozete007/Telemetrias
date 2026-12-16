from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .laps import LapStore


class SessionManager:
    """Creates, persists and recovers telemetry sessions."""

    def __init__(self, base_dir: str | Path | None = None, legacy_path: str | Path | None = None) -> None:
        if base_dir is None:
            base_dir = Path(__file__).resolve().parents[2] / "sessions"
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.legacy_path = (Path(legacy_path) if legacy_path is not None
                            else Path(__file__).resolve().parents[2] / "outputs" / "laps.json")
        self._lock = threading.RLock()
        self.active_session_id: str | None = None
        self.viewed_session_id: str | None = None
        self.active_lap_store: LapStore | None = None
        self.viewed_lap_store: LapStore | None = None
        self._migrate_legacy()

    def _session_dir(self, session_id: str) -> Path:
        return self.base_dir / session_id

    def _laps_path(self, session_id: str) -> Path:
        return self._session_dir(session_id) / "laps.json"

    def _read_metadata(self, session_id: str) -> dict[str, object] | None:
        path = self._laps_path(session_id)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                metadata = payload.get("metadata")
                if isinstance(metadata, dict):
                    return metadata
        except (json.JSONDecodeError, OSError):
            return None
        return None

    def _migrate_legacy(self) -> None:
        legacy = self.legacy_path
        marker = self.base_dir / ".migrated-laps.json"
        if marker.exists() or not legacy.exists() or self.list_sessions():
            return
        try:
            payload = json.loads(legacy.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        if not isinstance(payload, list):
            return
        migrated = self.create_session("Sesión migrada")
        lap_store = migrated["lap_store"]
        lap_store._laps = [lap for lap in payload if isinstance(lap, dict)]
        lap_store._save()
        self.close_active_session()
        marker.write_text(str(legacy), encoding="utf-8")

    def create_session(self, name: str | None = None, track: str = "", car_model: str = "") -> dict[str, object]:
        with self._lock:
            session_id = str(uuid.uuid4())
            metadata = {
                "id": session_id,
                "name": name or "Sesión nueva",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "track": track,
                "car_model": car_model,
            }
            directory = self._session_dir(session_id)
            directory.mkdir(parents=True, exist_ok=False)
            lap_store = LapStore(self._laps_path(session_id), metadata=metadata)
            lap_store.ensure_active()
            lap_store._save()
            self.active_session_id = session_id
            self.viewed_session_id = session_id
            self.active_lap_store = lap_store
            self.viewed_lap_store = lap_store
            return {"id": session_id, "metadata": metadata, "lap_store": lap_store}

    def list_sessions(self) -> list[dict[str, object]]:
        with self._lock:
            sessions: list[dict[str, object]] = []
            if not self.base_dir.exists():
                return sessions
            for directory in self.base_dir.iterdir():
                if not directory.is_dir():
                    continue
                metadata = self._read_metadata(directory.name)
                if metadata is not None:
                    sessions.append(dict(metadata))
            return sorted(sessions, key=lambda item: str(item.get("created_at", "")), reverse=True)

    def open_session(self, session_id: str) -> dict[str, object] | None:
        with self._lock:
            metadata = self._read_metadata(session_id)
            if metadata is None:
                return None
            lap_store = LapStore(self._laps_path(session_id), metadata=metadata)
            self.viewed_session_id = session_id
            self.viewed_lap_store = lap_store
            return {"id": session_id, "metadata": metadata, "lap_store": lap_store}

    def close_active_session(self) -> None:
        with self._lock:
            if self.active_lap_store is not None:
                self.active_lap_store.finish_lap()
            self.active_session_id = None
            self.active_lap_store = None

    def rename_session(self, session_id: str, name: str) -> dict[str, object] | None:
        with self._lock:
            metadata = self._read_metadata(session_id)
            if metadata is None:
                return None
            metadata["name"] = name
            lap_store = LapStore(self._laps_path(session_id), metadata=metadata)
            lap_store.set_metadata(metadata)
            if session_id == self.viewed_session_id:
                self.viewed_lap_store = lap_store
            if session_id == self.active_session_id:
                self.active_lap_store = lap_store
            return {"id": session_id, "metadata": metadata, "lap_store": lap_store}

    def update_metadata(self, track: str = "", car_model: str = "") -> None:
        with self._lock:
            if self.active_session_id is None or self.active_lap_store is None:
                return
            metadata = self._read_metadata(self.active_session_id)
            if metadata is None:
                return
            if track:
                metadata["track"] = track
            if car_model:
                metadata["car_model"] = car_model
            self.active_lap_store.set_metadata(metadata)

    def record_telemetry(self, telemetry: object) -> dict[str, object] | None:
        """Record telemetry only in the active recording session."""
        with self._lock:
            if self.active_lap_store is None:
                return None
            lap = self.active_lap_store.record_lap(telemetry)
            if hasattr(telemetry, "track") and hasattr(telemetry, "car_model"):
                self.update_metadata(str(getattr(telemetry, "track", "")),
                                     str(getattr(telemetry, "car_model", "")))
            return lap
