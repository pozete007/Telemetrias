from ac_telemetry.source import SimulatorSource
from ac_telemetry.laps import LapStore
from ac_telemetry.desktop import TelemetryApp
from ac_telemetry.sessions import SessionManager
from ac_telemetry.desktop import run_desktop
import inspect
from ac_telemetry import source
from ac_telemetry import __main__ as app_main
from types import SimpleNamespace
import ctypes
import json
import struct
import pytest
import sys


def test_simulator_returns_valid_telemetry() -> None:
    telemetry = SimulatorSource().read()
    assert telemetry.packet_id == 1
    assert telemetry.gear == 2
    assert 0 <= telemetry.throttle <= 1
    assert 0 <= telemetry.normalized_car_position <= 1
    assert telemetry.track
    assert telemetry.speed_kmh > 0
    assert len(telemetry.tyre_core_temperature) == 4
    assert telemetry.tyre_compound == "MEDIUM"


def test_lap_store_persists_multiple_laps_without_overwriting(tmp_path) -> None:
    store = LapStore(tmp_path / "laps.json")
    lap_one = store.start_lap("Vuelta uno")
    store.record({"rpm": 5000, "throttle": 0.8, "brake": 0.1})
    store.finish_lap(int(lap_one["id"]))

    lap_two = store.start_lap("Vuelta dos")
    store.record({"rpm": 6000, "throttle": 0.9, "brake": 0.0})

    reloaded = LapStore(tmp_path / "laps.json")
    laps = reloaded.list_laps()
    assert len(laps) == 2
    assert reloaded.get(int(lap_one["id"]))["samples"][-1]["rpm"] == 5000
    assert reloaded.get(int(lap_two["id"]))["samples"][-1]["rpm"] == 6000
    assert json.loads((tmp_path / "laps.json").read_text(encoding="utf-8"))


def test_lap_store_detects_lap_changes_without_duplicates(tmp_path) -> None:
    store = LapStore(tmp_path / "laps.json")
    first = {"timestamp": 1.0, "packet_id": 10, "lap_number": 0, "session_id": 1, "rpm": 5000}
    store.record_lap(first)
    store.record_lap(first)

    second = {"timestamp": 2.0, "packet_id": 11, "lap_number": 1, "session_id": 1, "rpm": 5500}
    store.record_lap(second)

    laps = store.list_laps()
    assert len(laps) == 2
    assert [lap["id"] for lap in laps] == [2, 1]
    newest = next(lap for lap in laps if lap["id"] == 2)
    assert store.get(int(newest["id"]))["samples"][-1]["rpm"] == 5500

    first_lap = store.get(int(next(lap for lap in laps if lap["id"] == 1)["id"]))
    assert len(first_lap["samples"]) == 1


def test_lap_store_starts_fresh_on_session_reset(tmp_path) -> None:
    store = LapStore(tmp_path / "laps.json")
    store.record_lap({"timestamp": 1.0, "packet_id": 1, "lap_number": 5, "session_id": 2, "rpm": 5000})
    store.record_lap({"timestamp": 2.0, "packet_id": 2, "lap_number": 0, "session_id": 3, "rpm": 6000})
    laps = store.list_laps()
    assert len(laps) == 2


def test_completed_laps_transition_persists_previous(tmp_path) -> None:
    store = LapStore(tmp_path / "laps.json")
    store.record_lap({"timestamp": 1.0, "packet_id": 10, "completed_laps": 0, "session_id": 1,
                      "status": 2, "track": "track", "car_model": "car", "rpm": 5000,
                      "normalized_car_position": 0.25})
    store.record_lap({"timestamp": 2.0, "packet_id": 11, "completed_laps": 1, "session_id": 1,
                      "status": 2, "track": "track", "car_model": "car", "rpm": 5500,
                      "normalized_car_position": 0.75})
    laps = store.list_laps()
    assert len(laps) == 2
    previous = next(lap for lap in laps if lap["id"] == 1)
    current = next(lap for lap in laps if lap["id"] == 2)
    assert store.get(int(previous["id"]))["completed_laps"] == 0
    assert store.get(int(current["id"]))["completed_laps"] == 1
    reloaded = LapStore(tmp_path / "laps.json")
    assert reloaded.get(1)["completed_laps"] == 0
    assert reloaded.get(2)["completed_laps"] == 1


def test_manual_samples_without_identity_are_not_deduplicated(tmp_path) -> None:
    store = LapStore(tmp_path / "laps.json")
    store.record({"rpm": 5000})
    store.record({"rpm": 5500})
    lap = store.list_laps()[0]
    assert len(store.get(int(lap["id"]))["samples"]) == 2


def test_simulated_speed_resets_and_overlays_complete_laps(tmp_path, monkeypatch) -> None:
    simulator = SimulatorSource()
    store = LapStore(tmp_path / "laps.json")
    app = object.__new__(TelemetryApp)
    app._history = {}
    app._live_lap_id = None
    expected = {}
    # Cross the finish line three times, including the simulator's repeating lap.
    for elapsed in (0, 6, 26.9, 27.1, 33, 52.4, 52.6, 60, 77.2, 77.4):
        monkeypatch.setattr(source.time, "monotonic", lambda: simulator.started + elapsed)
        telemetry = simulator.read()
        lap_id = store.record_lap(telemetry)["id"]
        app._update_history(telemetry, lap_id)
        expected.setdefault(lap_id, []).append((telemetry.normalized_car_position, telemetry.speed_kmh))
        assert app._history["speed"] == expected[lap_id]
        assert [x for x, _ in app._history["speed"]] == [x for x, _ in app._history["rpm"]]

    app.lap_store = LapStore(store.path)
    assert [lap["completed"] for lap in app.lap_store.list_laps()] == [False, True, True, True]
    app._compare_mode = SimpleNamespace(get=lambda: False)
    app._selected_lap_id = SimpleNamespace(get=lambda: "2")
    assert app._analysis_series("speed") == [("Vuelta 2", expected[2], app.LAP_COLORS[0])]

    app._compare_mode = SimpleNamespace(get=lambda: True)
    app._lap_checks = {1: SimpleNamespace(get=lambda: True), 2: SimpleNamespace(get=lambda: False),
                       3: SimpleNamespace(get=lambda: True)}
    assert app._analysis_series("speed") == [
        ("Vuelta 1", expected[1], app.LAP_COLORS[0]),
        ("Vuelta 3", expected[3], app.LAP_COLORS[1]),
    ]


def test_live_speed_keeps_start_of_long_lap() -> None:
    app = object.__new__(TelemetryApp)
    app._history = {}
    app._live_lap_id = None
    sample = SimulatorSource().read()
    for index in range(2001):
        sample.normalized_car_position = index / 2001
        app._update_history(sample, 1)
    assert len(app._history["speed"]) == 2001
    assert app._history["speed"][0] == (0.0, sample.speed_kmh)


def test_analysis_series_overlays_selected_laps(tmp_path) -> None:
    store = LapStore(tmp_path / "laps.json")
    first = store.start_lap("Vuelta uno")
    store.record({"timestamp": 1.0, "packet_id": 1, "normalized_car_position": 0.25, "rpm": 5000})
    store.record({"timestamp": 2.0, "packet_id": 2, "normalized_car_position": 0.75, "rpm": 6000})
    second = store.start_lap("Vuelta dos")
    store.record({"timestamp": 3.0, "packet_id": 3, "normalized_car_position": 0.30, "rpm": 5200})
    store.record({"timestamp": 4.0, "packet_id": 4, "normalized_car_position": 0.80, "rpm": 6100})

    app = object.__new__(TelemetryApp)
    app.lap_store = store
    app._compare_mode = SimpleNamespace(get=lambda: True)
    app._lap_checks = {
        int(first["id"]): SimpleNamespace(get=lambda: True),
        int(second["id"]): SimpleNamespace(get=lambda: True),
    }

    series = app._analysis_series("rpm")
    assert len(series) == 2
    assert all(len(values) == 2 for _name, values, _color in series)
    assert all(isinstance(point, tuple) for _name, values, _color in series for point in values)


def test_analysis_series_includes_assetto_gear_values(tmp_path) -> None:
    store = LapStore(tmp_path / "laps.json")
    lap = store.start_lap("Vuelta")
    store.record({"timestamp": 1.0, "packet_id": 1, "normalized_car_position": 0.5, "gear": 2})
    store.record({"timestamp": 2.0, "packet_id": 2, "normalized_car_position": 0.1, "gear": 0})

    app = object.__new__(TelemetryApp)
    app.lap_store = store
    app._compare_mode = SimpleNamespace(get=lambda: False)
    app._selected_lap_id = SimpleNamespace(get=lambda: str(lap["id"]))

    series = app._analysis_series("gear")

    assert series[0][1] == [(0.1, 0.0), (0.5, 2.0)]


def test_gear_chart_draws_steps_without_smoothing() -> None:
    class Canvas:
        def __init__(self) -> None:
            self.lines = []

        def delete(self, _tag):
            pass

        def winfo_width(self):
            return 220

        def winfo_height(self):
            return 120

        def create_line(self, *coordinates, **options):
            self.lines.append((coordinates, options))

        def create_text(self, *_coordinates, **_options):
            pass

    canvas = Canvas()
    app = object.__new__(TelemetryApp)

    app._draw_chart(canvas, "gear", 4, [("Vuelta", [(0.0, 1.0), (0.5, 2.0), (1.0, 3.0)], "#c084fc")])

    coordinates, options = next(line for line in canvas.lines if line[1].get("fill") == "#c084fc")
    assert options["smooth"] is False
    assert len(coordinates) == 10
    assert coordinates[2] == coordinates[4]


def test_assetto_source_maps_are_read_only() -> None:
    api = FakeWin32MappingApi(_make_shared_pages())
    assetto = source.AssettoCorsaSource(api=api)

    telemetry = assetto.read()

    assert telemetry.packet_id == 10
    assert telemetry.speed_kmh == 212.5
    assert telemetry.drs is True
    assert telemetry.is_in_pit is True
    assert telemetry.track_spline_length == 5793.0
    assert telemetry.track_configuration == "historic"
    assert [call[0] for call in api.open_calls] == [source.FILE_MAP_READ] * 3
    assert all(call[1] is False for call in api.open_calls)
    assert [call[0] for call in api.map_calls] == [source.FILE_MAP_READ] * 3
    assert [call[3] for call in api.map_calls] == [
        source._PHYSICS_READ_SIZE, source._GRAPHICS_READ_SIZE, source._STATIC_READ_SIZE
    ]
    assert not hasattr(api, "CreateFileMappingW")
    assetto.close()
    assert len(api.unmapped) == 3
    assert len(api.closed_handles) == 3


@pytest.mark.parametrize("gear", [0, 1, 2])
def test_assetto_source_preserves_assetto_gear_values(gear: int) -> None:
    api = FakeWin32MappingApi(_make_shared_pages(gear=gear))
    assetto = source.AssettoCorsaSource(api=api)

    assert assetto.read().gear == gear

    assetto.close()


@pytest.mark.parametrize(("gear", "label"), [(0, "R"), (1, "N"), (2, "1"), (3, "2")])
def test_desktop_formats_assetto_gear_values(gear: int, label: str) -> None:
    assert TelemetryApp._gear_label(gear) == label


def _put_utf16(buffer, offset: int, value: str, length: int) -> None:
    encoded = value.encode("utf-16-le")[:length * 2].ljust(length * 2, b"\0")
    ctypes.memmove(ctypes.addressof(buffer) + offset, encoded, len(encoded))


def _make_shared_pages(packet_id: int = 10, gear: int = 4):
    physics = ctypes.create_string_buffer(source._PHYSICS_LAYOUT_SIZE)
    struct.pack_into("<i", physics, 0, packet_id)
    struct.pack_into("<fffii", physics, 4, 0.7, 0.2, 40.0, gear, 6500)
    struct.pack_into("<ff", physics, 24, -0.3, 212.5)
    struct.pack_into("<3f", physics, 44, 1.0, 2.0, 3.0)
    struct.pack_into("<4f", physics, 152, 80.0, 81.0, 82.0, 83.0)
    struct.pack_into("<f", physics, 200, 1.0)
    struct.pack_into("<i", physics, 248, 1)

    graphics = ctypes.create_string_buffer(source._GRAPHICS_LAYOUT_SIZE)
    struct.pack_into("<ii", graphics, 4, 2, 1)
    struct.pack_into("<i", graphics, 132, 4)
    struct.pack_into("<iii", graphics, 140, 1234, 1200, 1100)
    struct.pack_into("<i", graphics, 160, 1)
    struct.pack_into("<f", graphics, 248, 0.45)
    struct.pack_into("<3f", graphics, 252, 123.5, 4.0, -89.25)

    static = ctypes.create_string_buffer(source._STATIC_LAYOUT_SIZE)
    _put_utf16(static, 68, "car_model", 33)
    _put_utf16(static, 134, "monza", 33)
    struct.pack_into("<f", static, 520, 5793.0)
    _put_utf16(static, 524, "historic", 33)
    return {
        source.AssettoCorsaSource.MAP_NAME: physics,
        source.AssettoCorsaSource.GRAPHICS_MAP_NAME: graphics,
        source.AssettoCorsaSource.STATIC_MAP_NAME: static,
    }


class FakeWin32MappingApi:
    def __init__(self, mappings=None) -> None:
        self.mappings = mappings or {}
        self.open_calls = []
        self.map_calls = []
        self.open_handles = {}
        self.closed_handles = []
        self.unmapped = []
        self._next_handle = 1

    @staticmethod
    def _value(pointer):
        return pointer.value if isinstance(pointer, ctypes.c_void_p) else pointer

    def OpenFileMappingW(self, access, inherit, name):
        self.open_calls.append((access, inherit, name))
        buffer = self.mappings.get(name)
        if buffer is None:
            return None
        handle = self._next_handle
        self._next_handle += 1
        self.open_handles[handle] = buffer
        return handle

    def MapViewOfFile(self, handle, access, offset_high, offset_low, bytes_to_map):
        handle_value = self._value(handle)
        self.map_calls.append((access, offset_high, offset_low, bytes_to_map))
        buffer = self.open_handles[handle_value]
        if bytes_to_map > ctypes.sizeof(buffer):
            return None
        return ctypes.addressof(buffer)

    def UnmapViewOfFile(self, address):
        self.unmapped.append(self._value(address))
        return 1

    def CloseHandle(self, handle):
        handle_value = self._value(handle)
        self.closed_handles.append(handle_value)
        self.open_handles.pop(handle_value, None)
        return 1


def test_assetto_source_waits_for_missing_blocks_then_connects() -> None:
    now = [0.0]
    physics = _make_shared_pages()[source.AssettoCorsaSource.MAP_NAME]
    api = FakeWin32MappingApi({source.AssettoCorsaSource.MAP_NAME: physics})
    assetto = source.AssettoCorsaSource(api=api, retry_interval=0.5, clock=lambda: now[0])

    with pytest.raises(source.TelemetryUnavailableError):
        assetto.read()
    assert len(api.unmapped) == 1
    assert len(api.closed_handles) == 1
    attempts_after_missing_block = len(api.open_calls)
    api.mappings.update(_make_shared_pages())
    with pytest.raises(source.TelemetryUnavailableError):
        assetto.read()
    assert len(api.open_calls) == attempts_after_missing_block

    now[0] = 0.6
    telemetry = assetto.read()

    assert telemetry.packet_id == 10
    assert len(api.open_calls) == attempts_after_missing_block + 3
    assetto.close()


def test_assetto_source_supports_older_shorter_graphics_and_static_pages() -> None:
    pages = _make_shared_pages()
    pages[source.AssettoCorsaSource.GRAPHICS_MAP_NAME] = ctypes.create_string_buffer(
        source._GRAPHICS_MIN_READ_SIZE
    )
    struct.pack_into("<ii", pages[source.AssettoCorsaSource.GRAPHICS_MAP_NAME], 4, 2, 1)
    pages[source.AssettoCorsaSource.STATIC_MAP_NAME] = ctypes.create_string_buffer(
        source._STATIC_MIN_READ_SIZE
    )
    _put_utf16(pages[source.AssettoCorsaSource.STATIC_MAP_NAME], 68, "car_model", 33)
    _put_utf16(pages[source.AssettoCorsaSource.STATIC_MAP_NAME], 134, "monza", 33)
    api = FakeWin32MappingApi(pages)
    assetto = source.AssettoCorsaSource(api=api)

    telemetry = assetto.read()

    assert telemetry.track == "monza"
    assert telemetry.car_model == "car_model"
    assert telemetry.track_configuration == ""
    assert telemetry.track_spline_length == 0.0
    assert telemetry.car_coordinates == (0.0, 0.0, 0.0)
    assert [call[3] for call in api.map_calls] == [
        source._PHYSICS_READ_SIZE,
        source._GRAPHICS_READ_SIZE,
        source._GRAPHICS_MIN_READ_SIZE,
        source._STATIC_READ_SIZE,
        source._STATIC_MIN_READ_SIZE,
    ]
    assetto.close()


def test_assetto_source_disconnects_and_reconnects_after_stale_packets() -> None:
    now = [0.0]
    api = FakeWin32MappingApi(_make_shared_pages(packet_id=10))
    assetto = source.AssettoCorsaSource(
        api=api, retry_interval=0.5, stale_timeout=0.5, clock=lambda: now[0]
    )
    assert assetto.read().packet_id == 10

    now[0] = 0.6
    with pytest.raises(source.TelemetryUnavailableError, match="dejó de actualizarse"):
        assetto.read()
    assert assetto._blocks == {}
    assert len(api.unmapped) == 3
    assert len(api.closed_handles) == 3

    api.mappings = _make_shared_pages(packet_id=11)
    now[0] = 1.2
    assert assetto.read().packet_id == 11
    assert len(api.open_calls) == 6
    assetto.close()


def test_assetto_shared_memory_layout_sizes_offsets_and_alignment() -> None:
    assert source._PhysicsPage._pack_ == 4
    assert source._GraphicsPage._pack_ == 4
    assert source._StaticPage._pack_ == 4
    assert (source._PHYSICS_LAYOUT_SIZE, source._GRAPHICS_LAYOUT_SIZE, source._STATIC_LAYOUT_SIZE) == (
        568, 296, 596
    )
    assert (source._PhysicsPage.speedKmh.offset, source._GraphicsPage.carCoordinates.offset,
            source._StaticPage.trackConfiguration.offset) == (28, 252, 524)


def test_simulate_does_not_construct_shared_memory_source(monkeypatch) -> None:
    captured = {}

    class FakeSessionManager:
        active_lap_store = object()
        viewed_lap_store = active_lap_store

        def list_sessions(self):
            return [{"id": "existing"}]

        def create_session(self, _name):
            raise AssertionError("simulate should not create a session in this test")

    def forbidden_source():
        raise AssertionError("AssettoCorsaSource must not be constructed by --simulate")

    monkeypatch.setattr(sys, "argv", ["ac-telemetry", "--simulate"])
    monkeypatch.setattr(app_main, "SessionManager", FakeSessionManager)
    monkeypatch.setattr(app_main, "AssettoCorsaSource", forbidden_source)
    monkeypatch.setattr(
        app_main, "run_desktop",
        lambda telemetry_source, lap_store, sessions: captured.update(
            source=telemetry_source, lap_store=lap_store, sessions=sessions
        ),
    )

    app_main.main()

    assert isinstance(captured["source"], SimulatorSource)
    assert captured["sessions"].__class__ is FakeSessionManager


def test_session_manager_creates_independent_sessions(tmp_path) -> None:
    manager = SessionManager(tmp_path / "sessions", tmp_path / "missing.json")
    first = manager.create_session("Primera")
    first_store = first["lap_store"]
    first_store.record({"timestamp": 1.0, "packet_id": 1, "rpm": 5000})

    second = manager.create_session("Segunda")
    second_store = second["lap_store"]
    second_store.record({"timestamp": 2.0, "packet_id": 2, "rpm": 6000})

    assert len(manager.list_sessions()) == 2
    assert len(first_store.get(int(first_store.list_laps()[0]["id"]))["samples"]) == 1
    assert first_store.path != second_store.path
    reloaded_first = LapStore(first_store.path)
    reloaded_second = LapStore(second_store.path)
    assert reloaded_first.get(int(reloaded_first.list_laps()[0]["id"]))["samples"][0]["rpm"] == 5000
    assert reloaded_second.get(int(reloaded_second.list_laps()[0]["id"]))["samples"][0]["rpm"] == 6000


def test_session_manager_recovers_and_opens_historical_without_recording(tmp_path) -> None:
    manager = SessionManager(tmp_path / "sessions", tmp_path / "missing.json")
    first = manager.create_session("Sesión histórica")
    first_store = first["lap_store"]
    first_store.record({"timestamp": 1.0, "packet_id": 1, "rpm": 5000})
    manager.close_active_session()

    recovered = SessionManager(tmp_path / "sessions", tmp_path / "missing.json")
    sessions = recovered.list_sessions()
    assert len(sessions) == 1
    opened = recovered.open_session(str(sessions[0]["id"]))
    assert opened is not None
    before = len(opened["lap_store"].list_laps())

    assert recovered.record_telemetry(
        {"timestamp": 9.0, "packet_id": 9, "rpm": 9000}
    ) is None
    assert len(opened["lap_store"].list_laps()) == before
    assert recovered.active_lap_store is None


def test_session_manager_renames_and_updates_metadata(tmp_path) -> None:
    manager = SessionManager(tmp_path / "sessions", tmp_path / "missing.json")
    created = manager.create_session("Inicial")
    session_id = str(created["id"])
    manager.update_metadata("monza", "ferrari")
    renamed = manager.rename_session(session_id, "Clasificación")

    assert renamed is not None
    assert renamed["metadata"]["name"] == "Clasificación"
    assert renamed["metadata"]["track"] == "monza"
    assert renamed["metadata"]["car_model"] == "ferrari"
    assert manager.list_sessions()[0]["name"] == "Clasificación"


def test_session_manager_migrates_legacy_laps(tmp_path) -> None:
    legacy = tmp_path / "laps.json"
    legacy.write_text(json.dumps([
        {"id": 1, "name": "Vuelta 1", "completed": False, "samples": [{"rpm": 5000}]}
    ]), encoding="utf-8")
    manager = SessionManager(tmp_path / "sessions", legacy)

    sessions = manager.list_sessions()
    assert len(sessions) == 1
    assert sessions[0]["name"] == "Sesión migrada"
    opened = manager.open_session(str(sessions[0]["id"]))
    assert opened is not None
    lap = opened["lap_store"].list_laps()[0]
    assert lap["name"] == "Vuelta 1"
    assert manager.active_lap_store is None

    recovered = SessionManager(tmp_path / "sessions", legacy)
    assert len(recovered.list_sessions()) == 1


def test_run_desktop_accepts_session_manager() -> None:
    parameters = inspect.signature(run_desktop).parameters
    assert list(parameters) == ["source", "lap_store", "sessions"]
    assert parameters["sessions"].default is None

