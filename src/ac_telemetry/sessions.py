from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from weakref import WeakValueDictionary

from .laps import LapStore, Persistence
from .source import AC_LIVE, AC_OFF, AC_PAUSE, AC_REPLAY


class SessionState(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    REPLAY = "replay"
    DISCONNECTED = "disconnected"
    FINISHED = "finished"

    @classmethod
    def from_status(cls, status: int) -> SessionState:
        return _AC_STATES.get(status, cls.DISCONNECTED)

    @property
    def indicator(self) -> tuple[str, str]:
        return _INDICATORS[self]


_AC_STATES = {AC_LIVE: SessionState.ACTIVE, AC_PAUSE: SessionState.PAUSED,
              AC_REPLAY: SessionState.REPLAY, AC_OFF: SessionState.FINISHED}
_INDICATORS = {
    SessionState.ACTIVE: ("CONECTADO", "#45e596"),
    SessionState.PAUSED: ("SESIÓN EN PAUSA", "#ffdb54"),
    SessionState.REPLAY: ("REPETICIÓN", "#60a5fa"),
    SessionState.DISCONNECTED: ("SIN CONEXIÓN", "#ff5265"),
    SessionState.FINISHED: ("SESIÓN FINALIZADA", "#a3afbf"),
}


@lru_cache(maxsize=512)
def _file_metadata(path: Path, mtime_ns: int, size: int) -> dict | None:
    # Both the original pretty JSON and compact snapshots put metadata first.
    with path.open(encoding="utf-8") as stream:
        prefix = stream.read(4096)
        match = re.match(r'\s*\{\s*"metadata"\s*:\s*', prefix)
        if match:
            try:
                metadata, _ = json.JSONDecoder().raw_decode(prefix, match.end())
                return metadata if isinstance(metadata, dict) else None
            except json.JSONDecodeError:
                pass
        payload = json.loads(prefix + stream.read())
        metadata = payload.get("metadata") if isinstance(payload, dict) else None
        return metadata if isinstance(metadata, dict) else None


class SessionManager:
    """Creates, persists and recovers telemetry sessions."""

    def __init__(self, base_dir: str | Path | None = None, legacy_path: str | Path | None = None,
                 *, local_store: LapStore | None = None) -> None:
        if local_store is not None:
            base_dir = local_store.path.parent
        elif base_dir is None:
            base_dir = Path(__file__).resolve().parents[2] / "sessions"
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.legacy_path = (Path(legacy_path) if legacy_path is not None
                            else Path(__file__).resolve().parents[2] / "outputs" / "laps.json")
        self._lock = threading.RLock()
        self._persistence: Persistence | None = None
        self._pending: WeakValueDictionary[str, LapStore] = WeakValueDictionary()
        self.active_session_id: str | None = None
        self.viewed_session_id: str | None = None
        self.active_lap_store = self.viewed_lap_store = local_store
        self.state = SessionState.DISCONNECTED
        self._has_live_data = False
        self._ended_session_id: str | None = None
        if local_store is None:
            self._migrate_legacy()

    def set_persistence(self, persistence: Persistence | None) -> None:
        with self._lock:
            self._persistence = persistence
            if self.active_lap_store is not None:
                self.active_lap_store.persistence = persistence

    def _retire(self, store: LapStore) -> None:
        # Allow history requests during the final asynchronous checkpoint.
        store.persistence = None
        if self.active_session_id and not store._saved.is_set():
            self._pending[self.active_session_id] = store

    def historical_store(self, session_id: str) -> LapStore | None:
        with self._lock:
            if session_id == self.active_session_id:
                return self.active_lap_store
            pending = self._pending.get(session_id)
            if pending and not pending._saved.is_set():
                return pending
            self._pending.pop(session_id, None)
            if session_id == self.viewed_session_id:
                return self.viewed_lap_store
        path = self._laps_path(session_id)
        return LapStore(path) if path.is_file() else None

    def _session_dir(self, session_id: str) -> Path:
        return self.base_dir / session_id

    def _laps_path(self, session_id: str) -> Path:
        return self._session_dir(session_id) / "laps.json"

    def _read_metadata(self, session_id: str) -> dict[str, object] | None:
        with self._lock:
            if session_id == self.active_session_id and self.active_lap_store is not None:
                return dict(self.active_lap_store.metadata or {})
            pending = self._pending.get(session_id)
            if pending and not pending._saved.is_set():
                return dict(pending.metadata or {})
        path = self._laps_path(session_id)
        try:
            stat = path.stat()
            metadata = _file_metadata(path, stat.st_mtime_ns, stat.st_size)
            return dict(metadata) if metadata else None
        except (json.JSONDecodeError, OSError):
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

    def create_session(self, name: str | None = None, track: str = "", car_model: str = "",
                       *, select: bool = True) -> dict[str, object]:
        with self._lock:
            session_id = str(uuid.uuid4())
            metadata = {
                "id": session_id,
                "name": name or "Sesión nueva",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "track": track,
                "car_model": car_model,
            }
            lap_store = LapStore(self._laps_path(session_id), metadata=metadata, new_session=True)
            lap_store.persistence = self._persistence
            lap_store.ensure_active()
            if self.active_lap_store is not None:
                self.active_lap_store.checkpoint()
                self._retire(self.active_lap_store)
            if select:
                self.viewed_session_id = session_id
                self.viewed_lap_store = lap_store
            self.active_session_id = session_id
            self.active_lap_store = lap_store
            self._ended_session_id = None
            self._has_live_data = False
            return {"id": session_id, "metadata": metadata, "lap_store": lap_store}

    def list_sessions(self) -> list[dict[str, object]]:
        ids = {directory.name for directory in self.base_dir.iterdir() if directory.is_dir()}
        with self._lock:
            if self.active_session_id:
                ids.add(self.active_session_id)
            ids.update(self._pending)
        sessions = [metadata for key in ids if (metadata := self._read_metadata(key)) is not None]
        return sorted(sessions, key=lambda item: str(item.get("created_at", "")), reverse=True)

    def open_session(self, session_id: str) -> dict[str, object] | None:
        lap_store = self.historical_store(session_id)
        if lap_store is None or lap_store.metadata is None:
            return None
        with self._lock:
            self.viewed_session_id = session_id
            self.viewed_lap_store = lap_store
            return {"id": session_id, "metadata": lap_store.metadata, "lap_store": lap_store}

    def close_active_session(self) -> None:
        with self._lock:
            if self.active_lap_store is not None:
                self.active_lap_store.finish_lap()
                self._retire(self.active_lap_store)
            self.active_session_id = None
            self.active_lap_store = None
            self._has_live_data = False
            self._ended_session_id = None

    def rename_session(self, session_id: str, name: str) -> dict[str, object] | None:
        lap_store = self.historical_store(session_id)
        if lap_store is None or lap_store.metadata is None:
            return None
        with self._lock:
            metadata = {**lap_store.metadata, "name": name}
            if session_id == self.active_session_id:
                lap_store.set_metadata(metadata)
                return {"id": session_id, "metadata": metadata, "lap_store": lap_store}
        lap_store._saved.wait()
        lap_store.set_metadata(metadata)
        return {"id": session_id, "metadata": metadata, "lap_store": lap_store}

    def update_metadata(self, track: str = "", car_model: str = "") -> None:
        with self._lock:
            if self.active_session_id is None or self.active_lap_store is None:
                return
            current = self.active_lap_store.metadata or {}
            if ((not track or current.get("track") == track)
                    and (not car_model or current.get("car_model") == car_model)):
                return
            metadata = dict(current)
            if track:
                metadata["track"] = track
            if car_model:
                metadata["car_model"] = car_model
            if metadata != self.active_lap_store.metadata:
                self.active_lap_store.set_metadata(metadata)

    def record_telemetry(self, telemetry: object | None) -> dict[str, object] | None:
        """Process game states in capture order. A missing read never ends a session."""
        with self._lock:
            if telemetry is None:
                if self.state != SessionState.FINISHED:
                    self.state = SessionState.DISCONNECTED
                return None

            status = (telemetry.get("status", AC_LIVE) if isinstance(telemetry, dict)
                      else getattr(telemetry, "status", AC_LIVE))
            self.state = SessionState.from_status(status)
            if self.state == SessionState.FINISHED and self._has_live_data:
                if self.active_session_id is not None:
                    ended = self.active_session_id
                    self.close_active_session()
                    self._ended_session_id = ended
                elif self.active_lap_store is not None:
                    # Standalone capture keeps using its single, caller-supplied file.
                    self.active_lap_store.finish_lap()
                self._has_live_data = False
            if self.state != SessionState.ACTIVE:
                return None

            if self._ended_session_id is not None:
                # Keep an explicitly opened history visible across automatic restarts.
                self.create_session(select=self.viewed_session_id == self._ended_session_id)
            if self.active_lap_store is None:
                return None
            self._has_live_data = True
            lap = self.active_lap_store.record_lap(telemetry)
            if self.active_session_id and hasattr(telemetry, "track") and hasattr(telemetry, "car_model"):
                self.update_metadata(str(getattr(telemetry, "track", "")),
                                     str(getattr(telemetry, "car_model", "")))
            return lap
