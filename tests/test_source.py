from ac_telemetry.source import SimulatorSource
from ac_telemetry.capture import TelemetryCapture
from ac_telemetry.laps import LAP_COLORS, LapStore
from ac_telemetry.desktop import TelemetryApp
from ac_telemetry.sessions import SessionManager, SessionState
from ac_telemetry.server import TelemetryServer
from ac_telemetry.desktop import run_desktop
import inspect
from ac_telemetry import source
from ac_telemetry.standings import DASH, build_standings, compound
from ac_telemetry import __main__ as app_main
from types import SimpleNamespace
from dataclasses import replace
from http.client import HTTPConnection
import ctypes
import json
import struct
import threading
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


def test_capture_preserves_partial_pedals_and_recovers_unflushed_lap(tmp_path):
    store = LapStore(tmp_path / "laps.json")
    simulator = SimulatorSource()
    capture = TelemetryCapture(simulator, store, None)
    expected = []
    for value in (0.0, 0.000123, 0.5123456, 0.5123012, 0.40987, 0.0):
        sample = simulator.read()
        sample.normalized_car_position = 0.85
        sample.brake, sample.throttle = value, 1 - value
        capture.record(sample)
        expected.append((sample.packet_id, sample.brake, sample.throttle))
        capture.record(sample)
    sample.normalized_car_position = 0.01
    capture.record(sample)  # graphics wrapped before a new physics packet
    lap_id, first = capture.since(None, 0)
    assert lap_id == 1
    assert capture.since(1, 2) == (1, first[2:])
    assert capture.since(1, len(first)) == (1, [])

    def pedals(samples):
        return [(s["packet_id"], s["brake"], s["throttle"]) for s in samples]

    assert pedals(first) == expected
    assert pedals(LapStore(store.path).get(1)["samples"]) == expected
    fresh = simulator.read()
    fresh.normalized_car_position = 0.01
    capture.record(fresh)
    assert capture.since(1, len(first)) == (2, [fresh.to_dict()])
    capture.stop()
    assert pedals(json.loads(store.path.read_bytes())[0]["samples"]) == expected


def test_capture_runs_without_rendering_and_drains_slow_writer(tmp_path, monkeypatch):
    simulator = SimulatorSource()
    store = LapStore(tmp_path / "laps.json")
    capture = TelemetryCapture(simulator, store, None)
    release_writer = threading.Event()
    read_ahead = threading.Event()
    original = capture.record

    def delayed_record(sample):
        release_writer.wait(timeout=2)
        original(sample)

    def read():
        sample = SimulatorSource.read(simulator)
        if sample.packet_id >= 10:
            read_ahead.set()
        return sample

    monkeypatch.setattr(capture, "record", delayed_record)
    monkeypatch.setattr(simulator, "read", read)
    capture.start()
    try:
        assert read_ahead.wait(timeout=1)
        assert capture.latest() is None
    finally:
        release_writer.set()
        capture.stop()
    samples = LapStore(store.path).get(1)["samples"]
    assert [s["packet_id"] for s in samples] == list(range(1, simulator.packet_id + 1))


def test_capture_keeps_recording_separate_from_viewed_and_closed_sessions(tmp_path):
    manager = SessionManager(tmp_path / "sessions", tmp_path / "missing.json")
    historical = manager.create_session()
    active = manager.create_session()
    simulator = SimulatorSource()
    store = active["lap_store"]
    capture = TelemetryCapture(simulator, store, manager)
    capture.record(simulator.read())
    manager.open_session(historical["id"])
    capture.record(simulator.read())
    manager.rename_session(active["id"], "test")
    capture.record(simulator.read())
    manager.close_active_session()
    capture.record(simulator.read())
    capture.stop()
    assert not manager.viewed_lap_store.get(1)["samples"]
    assert len(store.get(1)["samples"]) == len(LapStore(store.path).get(1)["samples"]) == 3
    assert capture.latest()["packet_id"] == 4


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


@pytest.mark.parametrize("repeat_packet", [False, True])
def test_delayed_lap_time_survives_pits_pause_and_restart(tmp_path, repeat_packet):
    root = tmp_path / "sessions"
    manager = SessionManager(root, tmp_path / "missing")
    session = manager.create_session()
    store = session["lap_store"]
    simulator = SimulatorSource()
    capture = TelemetryCapture(simulator, store, manager)
    sample = replace(simulator.read(), completed_laps=4, lap_number=4, i_current_time=89400,
                     normalized_car_position=.98)
    capture.record(sample)
    crossing = replace(sample, packet_id=2, normalized_car_position=.01, i_current_time=0)
    capture.record(crossing)  # graphics position wrapped before the counter
    next_lap = replace(crossing, completed_laps=5, lap_number=5)
    capture.record(replace(next_lap, packet_id=2 if repeat_packet else 3, i_last_time=89543))
    result = json.loads(store.path.read_bytes())["laps"][0]
    assert result["lap_number"] == 5 and result["lap_time_ms"] == 89543
    assert result["completed"] and result["time_source"] == "i_last_time"
    for event in (replace(next_lap, status=source.AC_PAUSE), None,
                  replace(next_lap, packet_id=4, normalized_car_position=.84, i_last_time=None),
                  replace(next_lap, packet_id=5, completed_laps=0, track="", car_model=""),
                  replace(next_lap, packet_id=6, is_in_pit=True, completed_laps=0, i_last_time=""),
                  replace(next_lap, packet_id=7, i_last_time=0)):
        capture.record(event)
        current, previous = store.list_laps()
        assert current["lap_number"] == 6 and previous["time"] == "01:29.543"
        assert manager.active_session_id == session["id"]
    capture.stop()
    saved = store.path.read_bytes()
    restarted = SessionManager(root, tmp_path / "missing")
    historical = restarted.open_session(session["id"])["lap_store"]
    assert historical.list_laps() == store.list_laps()
    assert store.path.read_bytes() == saved


def test_time_on_repeated_packet_before_physics_crossing_and_elapsed_fallback(tmp_path):
    store = LapStore(tmp_path / "laps.json")
    store.record(dict(packet_id=1, completed_laps=0, i_current_time=38000))
    store.record(dict(packet_id=1, completed_laps=1, i_last_time=38123))
    store.record(dict(packet_id=2, completed_laps=1, i_last_time=0, i_current_time=42000))
    store.record(dict(packet_id=3, completed_laps=1, i_current_time=None))
    store.record(dict(packet_id=4, completed_laps=2, i_last_time=2147483647))
    _, second, first = LapStore(store.path).list_laps()
    assert first["sample_count"] == 1 and first["time"] == "00:38.123"
    assert second["time"] == "00:42.000" and second["time_source"] == "elapsed"


def test_legacy_time_recovered_from_middle_of_journal_without_rewriting(tmp_path):
    path = tmp_path / "laps.json"
    journal = tmp_path / "laps.samples.jsonl"
    old = [{"id": 8, "completed_laps": 2, "completed": True, "name": "Vuelta 3",
            "samples": [{"i_current_time": 88000}, {"i_current_time": 0}]},
           {"id": 9, "completed_laps": 3, "completed": False, "name": "Vuelta 4",
            "samples": [{"completed_laps": 2, "i_last_time": 123}]}]
    path.write_text(json.dumps(old))
    journal.write_text("".join(json.dumps([9, i, {"completed_laps": 3, "i_last_time": ms}]) + "\n"
                               for i, ms in enumerate((0, 88900, None, ""), 1)))
    before = path.read_bytes(), journal.read_bytes()
    store = LapStore(path)
    assert store.list_laps()[-1]["time"] == "01:28.900"
    assert store.list_laps()[-1]["lap_number"] == 3
    assert store.get(8)["lap_time_ms"] == 88900
    assert (path.read_bytes(), journal.read_bytes()) == before


def test_history_stays_open_across_automatic_recording_restart(tmp_path):
    manager = SessionManager(tmp_path / "sessions", tmp_path / "missing")
    original = manager.create_session()
    sample = SimulatorSource().read()
    manager.record_telemetry(sample)
    manager.record_telemetry(replace(sample, packet_id=2, completed_laps=1, i_last_time=77234))
    manager.create_session()
    manager.record_telemetry(sample)
    viewed = manager.open_session(original["id"])["lap_store"]
    manager.record_telemetry(replace(sample, status=source.AC_OFF))
    manager.record_telemetry(sample)
    assert manager.viewed_lap_store is viewed and manager.active_lap_store is not viewed
    assert viewed.list_laps()[-1]["time"] == "01:17.234"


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
        monkeypatch.setattr(source.time, "perf_counter", lambda: simulator.started + elapsed)
        telemetry = simulator.read()
        lap_id = store.record_lap(telemetry)["id"]
        app._update_history(telemetry, lap_id)
        expected.setdefault(lap_id, []).append((telemetry.normalized_car_position, telemetry.speed_kmh))
        assert app._history["speed"] == expected[lap_id]
        assert [x for x, _ in app._history["speed"]] == [x for x, _ in app._history["rpm"]]

    app.lap_store = LapStore(store.path)
    assert [lap["completed"] for lap in app.lap_store.list_laps()] == [False, True, True, True]
    app._lap_checks = {2: SimpleNamespace(get=lambda: True)}
    assert app._analysis_series("speed") == [("Vuelta 2", expected[2], LAP_COLORS[1])]
    assert [lap["time"] for lap in app.lap_store.list_laps()][-2:] == ["00:25.500", "00:27.000"]

    app._lap_checks = {1: SimpleNamespace(get=lambda: True), 2: SimpleNamespace(get=lambda: False),
                       3: SimpleNamespace(get=lambda: True)}
    assert app._analysis_series("speed") == [
        ("Vuelta 1", expected[1], LAP_COLORS[0]),
        ("Vuelta 3", expected[3], LAP_COLORS[2]),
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


def test_lap_list_formats_times_and_keeps_distinct_colors(tmp_path):
    store = LapStore(tmp_path / "laps.json")
    store.record({"packet_id": 1, "completed_laps": 0, "i_current_time": 100230})
    first = store.list_laps()[0]
    assert first["time"] == "01:40.230"
    for lap in range(1, 24):
        store.record({"packet_id": lap + 1, "completed_laps": lap, "i_last_time": 100305,
                      "i_current_time": 15})
    laps = store.list_laps()
    assert laps[-1]["color"] == first["color"]
    assert len({lap["color"] for lap in laps}) == 24
    assert laps[-1]["time"] == "01:40.305"
    assert laps[0]["time"] == "00:00.015"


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
    app._lap_checks = {lap["id"]: SimpleNamespace(get=lambda: True)}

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


def test_live_timing_reads_graphics_and_switches_limits():
    pages = _make_shared_pages()
    graphics = pages[source.AssettoCorsaSource.GRAPHICS_MAP_NAME]
    struct.pack_into("<i", graphics, 8, 2)
    struct.pack_into("<i", graphics, 132, 3)
    struct.pack_into("<f", graphics, 152, 755000)
    struct.pack_into("<i", graphics, 172, 15)
    with source.AssettoCorsaSource(api=FakeWin32MappingApi(pages)) as assetto:
        assert source.live_timing(assetto.read().to_dict()) == {
            "session": "Carrera", "lap": "4/15", "remaining": "",
            "current": "00:01.234", "last": "00:01.200", "best": "00:01.100",
        }
        struct.pack_into("<i", graphics, 172, 0)
        assert source.live_timing(assetto.read().to_dict())["remaining"] == "12:35"
        struct.pack_into("<i", graphics, 8, 0)
        struct.pack_into("<f", graphics, 152, 754000)
        timing = source.live_timing(assetto.read().to_dict())
        assert (timing["session"], timing["lap"], timing["remaining"]) == (
            "Entrenamientos libres", "4", "12:34")


@pytest.mark.parametrize("remaining", [0, -1, float("inf"), float("nan"), 3.4e38])
def test_unlimited_session_has_no_spurious_times(remaining):
    pages = _make_shared_pages()
    graphics = pages[source.AssettoCorsaSource.GRAPHICS_MAP_NAME]
    struct.pack_into("<i", graphics, 8, 3)
    struct.pack_into("<iiif", graphics, 140, 0, -1, 2147483647, remaining)
    with source.AssettoCorsaSource(api=FakeWin32MappingApi(pages)) as assetto:
        sample = assetto.read().to_dict()
        json.dumps(sample, allow_nan=False)
        assert source.live_timing(sample) == {
            "session": "Hotlap", "lap": "5", "remaining": "",
            "current": "00:00.000", "last": "—", "best": "—",
        }
        sample["status"] = 0
        assert source.live_timing(sample) == source.live_timing(None)
        assert source.live_timing(sample)["lap"] == "—"


def test_standings_use_only_real_player_data_when_companion_is_absent_or_stale():
    pages = _make_shared_pages()
    graphics = pages[source.AssettoCorsaSource.GRAPHICS_MAP_NAME]
    static = pages[source.AssettoCorsaSource.STATIC_MAP_NAME]
    _put_utf16(static, source._StaticPage.playerName.offset, "Eva", 33)
    _put_utf16(static, source._StaticPage.playerSurname.offset, "Ríos", 33)
    _put_utf16(graphics, source._GraphicsPage.tyreCompound.offset, "Street (ST)", 33)
    struct.pack_into("<i", static, source._StaticPage.sectorCount.offset, 2)
    struct.pack_into("<i", graphics, source._GraphicsPage.position.offset, 8)
    struct.pack_into("<ii", graphics, source._GraphicsPage.currentSectorIndex.offset, 1, 29540)
    api = FakeWin32MappingApi(pages)
    with source.AssettoCorsaSource(api=api) as assetto:
        sample = assetto.read()
        board = assetto.read_standings(sample)
        assert board["source"] == "player"
        row, = board["rows"]
        assert row["player"] and row["position"] == 8 and row["driver"] == "Eva Ríos"
        assert row["tyre"]["code"] == "ST" and row["state"] == "Boxes"
        assert row["gap"] == row["interval"] == DASH and row["age"] is None
        assert [v["text"] for v in row["times"]] == ["29.540", DASH, "00:01.200", "00:01.100"]
        assert row["times"][-1]["tone"] == "personal"

        page = ctypes.create_string_buffer(assetto.TIMING_SIZE)
        api.mappings[assetto.TIMING_MAP_NAME] = page
        data = dict(timestamp=sample.timestamp, track=sample.track, session=sample.session,
                    layout=sample.track_configuration, drivers=[dict(id=0, best=80300), dict(id=1, best=80000)])
        struct.pack_into("<I", page, 0, 2)
        page[4:4+len(json.dumps(data))] = json.dumps(data).encode()
        full = assetto.read_standings(sample)
        assert full["source"] == "csp" and full["rows"][1]["player"]
        sample.timestamp += 5
        assert assetto.read_standings(sample) == board
        sample.timestamp = data["timestamp"]
        struct.pack_into("<I", page, 0, 3)
        assert assetto.read_standings(sample) == board
        struct.pack_into("<I", page, 0, 4)
        page[4] = b"!"
        assert assetto.read_standings(sample) == board
    assert not api.open_handles


def test_standings_retain_times_by_driver_before_ranking_and_reset_on_session_change():
    pages = _make_shared_pages()
    with source.AssettoCorsaSource(api=FakeWin32MappingApi(pages)) as game:
        sample = game.read()
        drivers = [dict(id=1, driver="Ana", last=92000, best=90000),
                   dict(id=2, driver="Eva", last=93000, best=91000)]
        page = dict(timestamp=sample.timestamp, track=sample.track, session=sample.session,
                    layout=sample.track_configuration, drivers=drivers, sectors=3)
        game._timing_page = lambda: page
        board = game.read_standings(sample)
        drivers.reverse()
        drivers[0].update(last=None, best=0)
        drivers[1].update(last="", best=None, state="pit")
        rows = game.read_standings(sample)["rows"]
        assert [r["times"] for r in rows] == [r["times"] for r in board["rows"]]
        assert rows[0]["state"] == "Boxes" and rows[1]["gap"] == "+1.000"
        game._timing_page = lambda: None
        assert game.read_standings(sample)["rows"] == rows
        game._timing_page = lambda: page
        page["session"] = 2
        reset = game.read_standings(replace(sample, session=2))
        assert all(t["text"] == DASH for row in reset["rows"] for t in row["times"][-2:])


def test_player_result_between_standings_refreshes_is_not_lost():
    pages = _make_shared_pages()
    with source.AssettoCorsaSource(api=FakeWin32MappingApi(pages)) as game:
        graphics = source._GraphicsPage.from_buffer(pages[game.GRAPHICS_MAP_NAME])
        game.read()
        graphics.iLastTime = graphics.iBestTime = 0
        sample = game.read()
        row, = game.read_standings(sample)["rows"]
        assert [t["text"] for t in row["times"][-2:]] == ["00:01.200", "00:01.100"]
        assert sample.i_last_time == sample.i_best_time == 0


@pytest.mark.parametrize("session", [0, 1, 3])
def test_standings_rank_valid_bests_and_compare_records_across_sectors(session):
    sample = SimulatorSource().read()
    sample.session = session
    drivers = [
        dict(id=0, position=2, best=91600, last=93000, sectors=[30100, 31000, 31900, 80],
             records=[30100, 30700, 31000, 80], current=[29900], current_valid=True),
        dict(id=1, position=1, best=0, last=82000, valid=False, sectors=[20000]),
        dict(id=2, position=4, best=91000, last=91000, records=[30100, 30000, 30900, 90]),
        dict(id=3, position=3, best=91200, last=90000, valid=False),
    ]
    board = build_standings(sample, drivers, 4, "csp")
    assert board["columns"][6:10] == ["S1", "S2", "S3", "S4"]
    first, second, player, invalid = board["rows"]
    assert [row["position"] for row in board["rows"]] == [1, 2, 3, None]
    assert first["times"][-2]["tone"] == first["times"][-1]["tone"] == "fastest"
    assert second["times"][-2]["tone"] == "slower"
    assert player["player"] and player["gap"] == "+0.600" and player["interval"] == "+0.400"
    assert [v["tone"] for v in player["times"]] == [
        "fastest", "slower", "slower", "fastest", "slower", "personal"]
    assert invalid["times"][-1] == {"text": DASH, "tone": "missing"}
    assert invalid["gap"] == invalid["interval"] == DASH


def test_standings_race_uses_game_position_and_intervals_without_lap_time_estimates():
    sample = SimulatorSource().read()
    drivers = [dict(id=0, position=4, best=71000, gap=3025, interval=800, age=0),
               dict(id=1, position=1, best=76000), dict(id=2, position=2, state="retired")]
    first, retired, player = build_standings(sample, drivers, 3, "csp")["rows"]
    assert first["position"] == 1 and first["times"][-1]["tone"] == "personal"
    assert retired["gap"] == DASH and retired["state"] == "Retirado"
    assert player["position"] == 4 and player["age"] == 0
    assert (player["gap"], player["interval"]) == ("+3.025", "+0.800")
    assert player["tyre"]["label"] == player["state"] == DASH
    assert player["times"][-1]["tone"] == "fastest"


def test_simulated_standings_change_without_entering_the_lap_journal():
    simulator = SimulatorSource()
    sample = simulator.read()
    rows = simulator.read_standings(sample)["rows"]
    assert len(rows) == 10 and sum(row["player"] for row in rows) == 1
    assert {row["tyre"]["code"] for row in rows} >= set("SMHIW") | {"SM"}
    assert {row["state"] for row in rows} == {"Boxes", "Retirado", "En pista"}
    sample.i_current_time = 12000
    changed = simulator.read_standings(sample)["rows"]
    assert [row["driver"] for row in rows] != [row["driver"] for row in changed]
    assert any(row["tyre"]["code"] == "ST" and row["age"] == 0 for row in changed)
    assert "driver" not in sample.to_dict() and "standings" not in sample.to_dict()
    assert compound("Street (S)")["label"] == "Street"
    assert compound("Slick Medium (M)")["label"] == "Medio"


def test_assetto_source_maps_are_read_only() -> None:
    api = FakeWin32MappingApi(_make_shared_pages())
    assetto = source.AssettoCorsaSource(api=api)

    telemetry = assetto.read()

    assert telemetry.packet_id == 10
    assert telemetry.throttle == ctypes.c_float(0.7).value
    assert telemetry.brake == ctypes.c_float(0.2).value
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


def test_long_pause_resumes_in_same_lap_and_journal(tmp_path):
    now = [0.0]
    pages = _make_shared_pages()
    api = FakeWin32MappingApi(pages)
    manager = SessionManager(tmp_path / "sessions", tmp_path / "missing.json")
    session = manager.create_session()
    store = session["lap_store"]
    graphics = source._GraphicsPage.from_buffer(pages[source.AssettoCorsaSource.GRAPHICS_MAP_NAME])
    physics = source._PhysicsPage.from_buffer(pages[source.AssettoCorsaSource.MAP_NAME])
    with source.AssettoCorsaSource(api=api, clock=lambda: now[0]) as game:
        capture = TelemetryCapture(game, store, manager)
        capture.record(game.read())
        physics.packetId += 1
        capture.record(game.read())
        latest = capture.latest()
        journal = store.path.with_suffix(".samples.jsonl")
        before = journal.read_bytes()

        graphics.status = source.AC_PAUSE
        for elapsed in (5, 3600, 86400):
            now[0] = elapsed
            capture.record(game.read())
            assert manager.state == SessionState.PAUSED
            assert capture.latest() == latest
            assert capture.since(1, 2) == (1, [])
            assert journal.read_bytes() == before
            assert manager.active_session_id == session["id"]
        assert not api.unmapped

        now[0] += 60
        graphics.status = source.AC_LIVE
        graphics.completedLaps = 0  # transient graphics reset before physics advances
        capture.record(game.read())  # the last pre-pause packet
        assert manager.state == SessionState.ACTIVE
        assert capture.since(1, 2) == (1, [])
        graphics.completedLaps = 4
        physics.packetId += 1
        fresh = game.read()
        capture.record(fresh)
        assert capture.since(1, 2) == (1, [fresh.to_dict()])
        assert manager.active_lap_store is store
        assert journal.read_bytes().startswith(before)
        capture.stop()
    saved = LapStore(store.path)
    assert len(manager.list_sessions()) == len(saved.list_laps()) == 1
    assert [s["packet_id"] for s in saved.get(1)["samples"]] == [10, 11, 12]


def test_reader_freezes_last_sample_and_board_until_live_data_returns(tmp_path, monkeypatch):
    simulator = SimulatorSource()
    sample = simulator.read()
    board = simulator.read_standings(sample)
    paused = replace(sample, status=source.AC_PAUSE, packet_id=2, completed_laps=6,
                     normalized_car_position=.9, throttle=float("nan"), tyre_compound="HARD")
    replay = replace(paused, status=source.AC_REPLAY)
    resumed = replace(sample, packet_id=3)
    sequence = iter([sample, paused, paused, replay, None, None, sample, resumed])
    manager = SessionManager(tmp_path / "sessions", tmp_path / "missing.json")
    session = manager.create_session()
    capture = TelemetryCapture(simulator, session["lap_store"], manager)
    done = threading.Event()
    observations = []
    board_reads = []

    def read():
        event = next(sequence, resumed)
        if event is None:
            raise source.TelemetryUnavailableError("fallo temporal")
        return event

    record = capture.record

    def observe(event):
        record(event)
        observations.append((capture.state, capture.latest(), capture.standings, capture.error))
        if event is resumed:
            done.set()

    monkeypatch.setattr(capture, "record", observe)
    monkeypatch.setattr(simulator, "read", read)
    monkeypatch.setattr(simulator, "read_standings", lambda s: board_reads.append(s) or board)
    capture.start()
    try:
        assert done.wait(timeout=2)
    finally:
        capture.stop()
    assert [row[0] for row in observations[:6]] == [
        SessionState.ACTIVE, SessionState.PAUSED, SessionState.REPLAY,
        SessionState.DISCONNECTED, SessionState.ACTIVE, SessionState.ACTIVE]
    assert observations[3][3] == "fallo temporal"
    assert not capture.error
    assert all(latest == observations[0][1] and timing == board
               for _, latest, timing, _ in observations[1:5])
    assert all(s.status == source.AC_LIVE for s in board_reads)
    assert manager.active_session_id == session["id"]
    assert capture.since(None, 0) == (1, [sample.to_dict(), resumed.to_dict()])


def test_only_off_ends_recording_and_next_live_starts_new_session(tmp_path):
    manager = SessionManager(tmp_path / "sessions", tmp_path / "missing.json")
    session = manager.create_session()
    simulator = SimulatorSource()
    capture = TelemetryCapture(simulator, session["lap_store"], manager)
    sample = simulator.read()
    off = replace(sample, status=source.AC_OFF)
    capture.record(off)  # idle game before first packet
    capture.record(sample)
    capture.standings = simulator.read_standings(sample)
    capture.record(None)
    assert manager.active_session_id == session["id"]
    assert not session["lap_store"].get(1)["completed"]
    capture.record(off)
    capture.record(off)
    capture.record(None)
    assert manager.state == SessionState.FINISHED
    assert manager.active_lap_store is manager.active_session_id is None
    assert capture.latest() is capture.standings is None
    assert capture.since(1, 1) == (None, [])
    lap = LapStore(session["lap_store"].path).get(1)
    assert lap["completed"] and len(lap["samples"]) == 1
    capture.record(sample)
    assert manager.active_session_id != session["id"]
    assert len(manager.list_sessions()) == 2
    assert capture.since(None, 0) == (1, [sample.to_dict()])


def test_web_pause_serves_cached_data_and_indicator_without_new_samples(tmp_path, monkeypatch):
    track = tmp_path / "tracks" / "monza"
    (track / "data").mkdir(parents=True)
    (track / "map.png").write_bytes(b"map")
    (track / "data" / "map.ini").write_text(
        "[PARAMETERS]\nWIDTH=100\nHEIGHT=200\nSCALE_FACTOR=1\nX_OFFSET=0\nZ_OFFSET=0\n")
    monkeypatch.setenv("ASSETTO_CORSA_PATH", str(track.parent))
    simulator = SimulatorSource()
    manager = SessionManager(tmp_path / "sessions", tmp_path / "missing")
    session = manager.create_session()
    server = TelemetryServer(simulator, ("127.0.0.1", 0), session["lap_store"], manager)
    capture = server.capture
    sample = simulator.read()
    capture.record(sample)
    capture.standings = simulator.read_standings(sample)
    thread = threading.Thread(target=server.httpd.serve_forever, args=(.01,))
    thread.start()
    client = HTTPConnection(*server.httpd.server_address, timeout=2)

    def get(path):
        client.request("GET", path)
        response = client.getresponse()
        assert response.status == 200
        return response.read()

    try:
        first = json.loads(get("/api/telemetry/0/0"))
        capture.record(replace(sample, status=source.AC_PAUSE, packet_id=2))
        batch = json.loads(get("/api/telemetry/1/1"))
        assert batch["session_state"] == "paused"
        assert batch["indicator"] == ["SESIÓN EN PAUSA", "#ffdb54"]
        assert batch["samples"] == [] and batch["lap_id"] == 1
        reopened = json.loads(get("/api/telemetry/0/0"))
        for key in ("samples", "timing", "map"):
            assert reopened[key] and reopened[key] == first[key]
        assert get("/api/track-map.png?track=monza") == b"map"
        assert json.loads(get("/api/telemetry"))["session_state"] == "paused"
        assert json.loads(get("/api/standings"))["rows"] == capture.standings["rows"]
        capture.record(replace(sample, packet_id=3, completed_laps=1, i_last_time=90234))
        capture.record(replace(sample, packet_id=4, completed_laps=1, i_last_time=0))
        assert json.loads(get("/api/laps"))[-1]["time"] == "01:30.234"
        capture.record(replace(sample, status=source.AC_OFF))
        assert json.loads(get("/api/telemetry/0/0"))["analysis_id"] == session["id"]
        capture.record(simulator.read())
        url = f"/api/sessions/{session['id']}/laps"
        history = json.loads(get(url))
        assert history[-1]["lap_number"] == 1 and history[-1]["time"] == "01:30.234"
        assert json.loads(get(url + "/1"))["lap_time_ms"] == 90234
        assert json.loads(get("/api/laps")) != history
    finally:
        client.close()
        server.httpd.shutdown()
        thread.join()
        server.httpd.server_close()
        capture.stop()


def test_stale_reconnect_needs_new_physics_or_a_graphics_state_change():
    now = [0.0]
    pages = _make_shared_pages()
    api = FakeWin32MappingApi(pages)
    with source.AssettoCorsaSource(api=api, clock=lambda: now[0]) as game:
        assert game.read().packet_id == 10
        for elapsed in (3, 5):
            now[0] = elapsed
            with pytest.raises(source.TelemetryUnavailableError, match="dejó de actualizarse"):
                game.read()
        graphics = source._GraphicsPage.from_buffer(pages[game.GRAPHICS_MAP_NAME])
        now[0] = 7
        graphics.status = source.AC_PAUSE
        assert game.read().status == source.AC_PAUSE
        now[0] = 70
        graphics.status = source.AC_OFF
        assert game.read().status == source.AC_OFF
        assert not api.open_handles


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

