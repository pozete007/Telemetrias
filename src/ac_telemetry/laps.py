from __future__ import annotations

import colorsys
import json
import threading
from queue import SimpleQueue
from pathlib import Path
from typing import Iterable


LAP_COLORS = ("#67e8a4", "#60a5fa", "#fb7185", "#fbbf24", "#c084fc", "#22d3ee")


def lap_color(lap_id: int) -> str:
    """Keep the original palette, then spread additional hues around the color wheel."""
    if 1 <= lap_id <= len(LAP_COLORS):
        return LAP_COLORS[lap_id - 1]
    hue = ((lap_id - len(LAP_COLORS)) * 0.61803398875) % 1
    rgb = colorsys.hsv_to_rgb(hue, 0.56, 1)
    return "#" + "".join(f"{round(channel * 255):02x}" for channel in rgb)


def _milliseconds(value: object) -> int | None:
    if type(value) in (int, float) and 1 <= value < 86_400_000:
        return int(value)
    return None


def _elapsed_ms(lap: dict) -> int | None:
    samples = lap.get("samples", [])
    for sample in reversed(samples):
        if ms := _milliseconds(sample.get("i_current_time")):
            return ms
    if samples and "i_current_time" not in samples[-1]:
        start, end = samples[0].get("timestamp"), samples[-1].get("timestamp")
        if start is not None and end is not None:
            return _milliseconds(round((end - start) * 1000))
    return None


def _lap_number(lap: dict) -> int:
    if lap.get("lap_number"):
        return int(lap["lap_number"])
    completed = lap.get("completed_laps")
    if completed is None and lap.get("samples"):
        completed = lap["samples"][0].get("completed_laps")
    if completed is not None:
        return int(completed) + 1
    return int(lap["id"])


def _finish_time(lap: dict) -> None:
    # The last running clock is provisional until AC publishes iLastTime.
    if _milliseconds(lap.get("lap_time_ms")):
        return
    if ms := _elapsed_ms(lap):
        lap.update(lap_time_ms=ms, time_source="elapsed")


def _accept_last_time(lap: dict, sample: dict) -> bool:
    if (sample.get("completed_laps", sample.get("lap_number")) != _lap_number(lap)
            or (_milliseconds(lap.get("lap_time_ms")) and lap.get("time_source") != "elapsed")):
        return False
    ms = _milliseconds(sample.get("i_last_time"))
    if not ms:
        return False
    lap.update(lap_time_ms=ms, time_source="i_last_time")
    return True


def _lap_time(lap: dict) -> str:
    ms = _milliseconds(lap.get("lap_time_ms")) or _elapsed_ms(lap)
    if not ms:
        return "--:--.---"
    minutes, rest = divmod(ms, 60000)
    return f"{minutes:02d}:{rest // 1000:02d}.{rest % 1000:03d}"


def _encode(data: object) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _header(lap: dict) -> dict:
    return {key: value for key, value in lap.items() if key != "samples"}


def _sample_decoder() -> json.JSONDecoder:
    # raw_decode clears its key memo between samples. Share repeated
    # channel names and short strings for this file only.
    strings: dict[str, str] = {}

    def compact(obj):
        return {strings.setdefault(k, k): strings.setdefault(v, v)
                if isinstance(v, str) and len(v) < 128 else v for k, v in obj.items()}

    return json.JSONDecoder(object_hook=compact)


def _read_snapshot(path: Path):
    """Decode large sample arrays in bounded reads so capture can keep running.

    Only walk the session / lap containers. The stdlib decoder still parses
    each complete sample, including strings, numeric values and nested fields.
    """
    with path.open(encoding="utf-8") as stream:
        chunk_size = 128 * 1024
        buffer = stream.read(chunk_size)
        if len(buffer) < chunk_size:
            return json.loads(buffer)
        decoder = _sample_decoder()
        offset = 0

        def peek():
            nonlocal buffer, offset
            while True:
                while offset < len(buffer) and buffer[offset] in " \n\t\r":
                    offset += 1
                if offset < len(buffer):
                    return buffer[offset]
                buffer, offset = stream.read(chunk_size), 0
                if not buffer:
                    return ""

        def expect(char):
            nonlocal offset
            if peek() != char:
                raise json.JSONDecodeError(f"Expected {char}", buffer, offset)
            offset += 1

        def value():
            nonlocal buffer, offset
            peek()
            while True:
                try:
                    item, end = decoder.raw_decode(buffer, offset)
                    if type(item) in (float, int) and (end == len(buffer) or buffer[end] in ".eE"):
                        more = stream.read(chunk_size)
                        if more:
                            buffer, offset = buffer[offset:] + more, 0
                            continue
                except json.JSONDecodeError:
                    more = stream.read(chunk_size)
                    if not more:
                        raise
                    buffer, offset = buffer[offset:] + more, 0
                else:
                    offset = end
                    return item

        def array(read_item):
            expect("[")
            items = []
            if peek() != "]":
                while True:
                    items.append(read_item())
                    if peek() != ",":
                        break
                    expect(",")
            expect("]")
            return items

        def record(array_key, read_item):
            if peek() != "{":
                return value()
            expect("{")
            obj = {}
            if peek() != "}":
                while True:
                    key = value()
                    expect(":")
                    obj[key] = array(read_item) if key == array_key and peek() == "[" else value()
                    if peek() != ",":
                        break
                    expect(",")
            expect("}")
            return obj

        def lap():
            return record("samples", value)

        payload = array(lap) if peek() == "[" else record("laps", lap)
        if peek():
            raise json.JSONDecodeError("Extra data", buffer, offset)
        return payload


def _write_snapshot(path: Path, metadata: dict | None, laps: list) -> None:
    """Serialize bounded chunks. A long json.dumps would monopolize the GIL."""
    temporary = path.with_suffix(".tmp")
    with temporary.open("wb") as stream:
        if metadata is not None:
            stream.write(b'{"metadata":' + _encode(metadata) + b',"laps":')
        stream.write(b"[")
        for i, (header, samples, length) in enumerate(laps):
            if i:
                stream.write(b",")
            stream.write(_encode(header)[:-1] + b',"samples":[')
            for start in range(0, length, 128):
                if start:
                    stream.write(b",")
                stream.write(_encode(samples[start:min(length, start + 128)])[1:-1])
            stream.write(b"]}")
        stream.write(b"]}" if metadata is not None else b"]")
    temporary.replace(path)
    path.with_suffix(".samples.jsonl").unlink(missing_ok=True)


class Persistence:
    """Ordered disk lane shared by successive recording sessions."""

    def __init__(self) -> None:
        self.queue = SimpleQueue()
        self.error = ""
        self._failed: dict[Path, LapStore] = {}
        self._thread = threading.Thread(target=self._run, name="telemetry-disk", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        stream = None
        while (job := self.queue.get()) is not None:
            store, entry, snapshot, done = job
            try:
                if stream and (snapshot or stream.name != str(store._journal)):
                    stream.close()
                    stream = None
                if snapshot:
                    store._commit(snapshot)
                    self._failed.pop(store.path, None)
                    if not self._failed:
                        self.error = ""
                elif store.path not in self._failed:
                    if stream is None:
                        stream = store._journal.open("ab", buffering=0)
                    line = _encode(entry) + b"\n"
                    if stream.write(line) != len(line):
                        raise OSError("Escritura incompleta del diario")
            except OSError as exc:
                # Never append past a torn line. The next checkpoint contains
                # the entire in-memory prefix, including the failed packet.
                self.error = str(exc)
                self._failed[store.path] = store
                store._needs_snapshot = True
                if stream:
                    stream.close()
                    stream = None
            finally:
                if done:
                    done.set()
            del job, store, entry, snapshot
        if stream:
            stream.close()

    def stop(self) -> None:
        self.queue.put(None)
        self._thread.join()
        for store in self._failed.values():
            store._commit(store._snapshot())
        self.error = ""


class LapStore:
    """Persists completed and in-progress laps as individual JSON records."""

    def __init__(self, path: str | Path | None = None, metadata: dict[str, object] | None = None,
                 *, new_session: bool = False) -> None:
        if path is None:
            path = Path(__file__).resolve().parents[2] / "outputs" / "laps.json"
        self.path = Path(path)
        self._journal = self.path.with_suffix(".samples.jsonl")
        self._needs_snapshot = False
        self.persistence: Persistence | None = None
        self._saved = threading.Event()
        self._saved.set()
        self._packet_ids: set[int] = set()
        self._timestamps: set[float] = set()
        self._create_directory = new_session
        self._lock = threading.RLock()
        self._laps: list[dict[str, object]] = []
        self.metadata = metadata
        self._current_id: int | None = None
        self._tracked_lap_number: int | None = None
        self._tracked_normalized_position: float | None = None
        self._pending_lap_number: int | None = None
        self._tracked_session_id: tuple[int, str, str] | None = None
        if not new_session:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._load()

    def _load(self) -> None:
        if not self.path.exists() and not self._journal.exists():
            return
        try:
            payload = _read_snapshot(self.path)
            if isinstance(payload, list):
                self._laps = [lap for lap in payload if isinstance(lap, dict)]
            elif isinstance(payload, dict):
                laps = payload.get("laps")
                if isinstance(laps, list):
                    self._laps = [lap for lap in laps if isinstance(lap, dict)]
                if self.metadata is None and isinstance(payload.get("metadata"), dict):
                    self.metadata = dict(payload["metadata"])
        except FileNotFoundError:
            if not self._journal.exists():
                raise
        if self._journal.exists():
            # A crash can leave both the new snapshot and its old journal.
            by_id = {lap["id"]: lap for lap in self._laps}
            decoder = _sample_decoder()
            with self._journal.open("rb") as stream:
                for line in stream:
                    if not line.endswith(b"\n"):
                        self._needs_snapshot = True
                        break
                    entry = decoder.decode(line.decode("utf-8"))
                    if isinstance(entry, dict):
                        if "sample" in entry:
                            lap_id, index, _ = entry["sample"]
                            if lap_id in by_id and index < len(by_id[lap_id]["samples"]):
                                continue  # Snapshot replaced, journal not yet unlinked.
                        for header in entry.get("headers", []):
                            lap = by_id.get(header["id"])
                            if lap is None:
                                lap = by_id[header["id"]] = {"samples": []}
                                self._laps.append(lap)
                            if "sample" in entry:
                                lap.update(header)
                            else:
                                lap.update(lap_time_ms=header["lap_time_ms"], time_source=header["time_source"])
                        entry = entry.get("sample")
                        if entry is None:
                            continue
                    lap_id, index, sample = entry
                    lap = by_id.get(lap_id)
                    if lap and index == len(lap["samples"]):
                        lap["samples"].append(sample)

        # Recover old files and interrupted journals in memory only. A valid
        # result may occur anywhere in the next lap, not just at its edges.
        for index, lap in enumerate(self._laps):
            lap["lap_number"] = _lap_number(lap)
            if not lap.get("completed") or (lap.get("time_source") != "elapsed"
                                            and _milliseconds(lap.get("lap_time_ms"))):
                continue
            if index + 1 < len(self._laps):
                following = self._laps[index + 1]
                if all(lap.get(k) == following.get(k) for k in ("session_id", "track", "car_model")):
                    for sample in following.get("samples", []):
                        if _accept_last_time(lap, sample):
                            break
            _finish_time(lap)

    def flush(self) -> None:
        self.checkpoint().wait()

    def checkpoint(self) -> threading.Event:
        with self._lock:
            if self.persistence or self._needs_snapshot or self._journal.exists():
                self._save()
            return self._saved

    def _snapshot(self) -> tuple:
        # Samples are append-only. Freeze the end offsets, not a second copy.
        return self.metadata, [(_header(lap), lap["samples"], len(lap["samples"])) for lap in self._laps]

    def _commit(self, snapshot: tuple) -> None:
        # Also defer directory creation when AC restarts during capture. Even
        # the very first packet stays in memory on a transient disk failure.
        if self._create_directory:
            self.path.parent.mkdir(parents=True, exist_ok=False)
            self._create_directory = False
        _write_snapshot(self.path, *snapshot)

    def _save(self) -> None:
        if self.persistence:
            self._saved = threading.Event()
            self._needs_snapshot = False
            self.persistence.queue.put((self, None, self._snapshot(), self._saved))
        else:
            self._commit(self._snapshot())
            self._needs_snapshot = False

    def _append(self, entry: object) -> None:
        if self.persistence:
            self.persistence.queue.put((self, entry, None, None))
            return
        try:
            with self._journal.open("ab") as stream:
                stream.write(_encode(entry) + b"\n")
        except OSError:
            self._needs_snapshot = True
            raise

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
            lap = self._start_lap(name)
            self._save()
            return lap.copy()

    def _start_lap(self, name: str | None = None) -> dict[str, object]:
        lap_id = max((int(lap["id"]) for lap in self._laps), default=0) + 1
        lap = {"id": lap_id, "name": name or f"Vuelta {lap_id}", "completed": False, "samples": []}
        self._laps.append(lap)
        self._current_id = lap_id
        self._timestamps.clear()
        return lap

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
                _finish_time(lap)
                self._save()
            if self._current_id == target_id:
                self._current_id = None
                self._packet_ids.clear()
                self._tracked_lap_number = self._pending_lap_number = None
                self._tracked_normalized_position = None
                self._tracked_session_id = None
            return lap.copy() if lap is not None else None

    def list_laps(self) -> list[dict[str, object]]:
        """Return laps newest first."""
        with self._lock:
            result = []
            for lap in reversed(self._laps):
                result.append({"id": lap["id"], "name": lap["name"], "completed": lap["completed"],
                               "lap_number": _lap_number(lap), "time": _lap_time(lap),
                               "incomplete": lap.get("incomplete", False),
                               "time_source": lap.get("time_source"),
                               "sample_count": len(lap.get("samples", [])),
                               "color": lap_color(int(lap["id"]))})
            return result

    def get(self, lap_id: int) -> dict[str, object] | None:
        with self._lock:
            lap = next((item for item in self._laps if int(item["id"]) == lap_id), None)
            if lap is None:
                return None
            return {**lap, "samples": [sample.copy() if isinstance(sample, dict) else sample
                                       for sample in lap.get("samples", [])]}

    def get_many(self, lap_ids: Iterable[int]) -> list[dict[str, object]]:
        return [lap for lap_id in lap_ids if (lap := self.get(lap_id)) is not None]

    def read_since(self, lap_id: int, offset: int = 0) -> dict | None:
        """Internal read-only view. Only copy references in the requested suffix."""
        with self._lock:
            lap = next((item for item in reversed(self._laps) if item["id"] == lap_id), None)
            if lap is not None:
                return {**lap, "samples": lap["samples"][offset:]}
        return None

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

            if self._tracked_session_id and self._tracked_session_id[0] == session_id:
                track = track or self._tracked_session_id[1]
                car_model = car_model or self._tracked_session_id[2]
            session_key = (session_id, track, car_model)
            session_changed = self._tracked_session_id is not None and session_key != self._tracked_session_id
            if hasattr(telemetry, "to_dict"):
                sample = telemetry.to_dict()
            elif isinstance(telemetry, dict):
                sample = dict(telemetry)
            else:
                sample = {"telemetry": str(telemetry)}
            packet_id = sample.get("packet_id")
            timestamp = sample.get("timestamp")
            # Timing belongs to the graphics page. It can arrive later than
            # the lap counter, including on an already recorded physics packet.
            if (not session_changed and self._current_id is not None and len(self._laps) >= 2
                    and self._laps[-2].get("completed")
                    and self._laps[-2].get("session_id") == session_id
                    and _lap_number(self._laps[-1]) == _lap_number(self._laps[-2]) + 1
                    and _accept_last_time(self._laps[-2], sample)):
                self._persist_time(self._laps[-2])
            # Graphics may reset its counters before the first new physics
            # packet on resume. Never split the current lap on that old packet.
            if (self._current_id is not None and packet_id is not None
                    and self._tracked_session_id is not None and self._tracked_session_id[0] == session_id
                    and self._laps[-1]["samples"] and self._laps[-1]["samples"][-1].get("packet_id") == packet_id):
                if not session_changed and _accept_last_time(self._laps[-1], sample):
                    self._persist_time(self._laps[-1])
                if self._needs_snapshot:
                    self._save()
                return self._laps[-1].copy()
            if session_changed:
                self._pending_lap_number = None
            elif self._pending_lap_number is not None:
                if completed >= self._pending_lap_number:
                    self._pending_lap_number = None
                else:
                    completed = self._pending_lap_number
            in_pit = sample.get("is_in_pit", False)
            # A blank graphics page on reconnect can briefly report lap zero.
            missing_clock = (completed == 0 and "i_current_time" in sample
                             and not any(_milliseconds(sample.get(k))
                                         for k in ("i_current_time", "i_last_time", "i_best_time")))
            if (not session_changed and self._tracked_lap_number is not None
                    and completed < self._tracked_lap_number and (in_pit or missing_clock)):
                completed = self._tracked_lap_number
                normalized_position = None
            lap_restarted = self._tracked_lap_number is not None and completed < self._tracked_lap_number
            if session_changed or lap_restarted:
                self._packet_ids.clear()
            elif self._current_id is not None:
                # The graphics page can cross the line while physics is unchanged.
                if packet_id is not None and packet_id in self._packet_ids:
                    return self._laps[-1].copy()
                if packet_id is None and timestamp is not None and timestamp in self._timestamps:
                    return self._laps[-1].copy()
            position_restarted = (
                normalized_position is not None
                and self._tracked_normalized_position is not None
                and normalized_position < self._tracked_normalized_position - 0.5
            )
            if (position_restarted and not session_changed and not in_pit
                    and completed == self._tracked_lap_number):
                # The position can wrap one packet before completed_laps updates.
                completed = self._tracked_lap_number + 1
                self._pending_lap_number = completed

            advanced = self._tracked_lap_number is not None and completed > self._tracked_lap_number
            if self._current_id is not None and (session_changed or lap_restarted or advanced):
                previous = self._laps[-1]
                previous["incomplete"] = session_changed or lap_restarted
                previous["completed"] = not previous["incomplete"]
                if previous["completed"]:
                    _accept_last_time(previous, sample)
                    _finish_time(previous)
                self._current_id = None
            if self._current_id is None:
                self._start_lap(f"Vuelta {completed + 1}")

            stored = self._laps[-1]
            samples = stored["samples"]
            if not samples:
                if stored["name"] == f"Vuelta {stored['id']}":
                    stored["name"] = f"Vuelta {completed + 1}"
                stored.update(session_id=session_id, status=status, track=track,
                              car_model=car_model, completed_laps=completed, lap_number=completed + 1)
            samples.append(sample)
            if packet_id is not None:
                self._packet_ids.add(packet_id)
            elif timestamp is not None:
                self._timestamps.add(timestamp)
            self._tracked_lap_number = completed
            self._tracked_normalized_position = normalized_position
            self._tracked_session_id = session_key
            # Keep the sample in memory on I/O errors and retry the full snapshot.
            if self._needs_snapshot or (len(samples) == 1 and len(self._laps) == 1 and not self.persistence):
                self._needs_snapshot = True
                self._save()
            else:
                entry = [stored["id"], len(samples) - 1, sample]
                if len(samples) == 1:
                    # Atomically journal the transition and its first sample.
                    self._append({"headers": [_header(item) for item in self._laps[-2:]], "sample": entry})
                else:
                    self._append(entry)
            return stored.copy()

    def _persist_time(self, lap: dict) -> None:
        if self.persistence:
            self._append({"headers": [_header(lap)]})
        else:
            self._needs_snapshot = True
