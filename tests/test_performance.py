import json
import threading
import time
import tkinter as tk
from dataclasses import replace
from http.client import HTTPConnection

import pytest

from ac_telemetry import laps
from ac_telemetry.capture import TelemetryCapture
from ac_telemetry.desktop import ChartViewport, TelemetryApp, Trace
from ac_telemetry.laps import LapStore, Persistence
from ac_telemetry.server import TelemetryServer
from ac_telemetry.sessions import SessionManager
from ac_telemetry.source import AC_OFF, SimulatorSource


def test_screen_projection_keeps_extrema_repeated_positions_and_full_zoom():
    trace = Trace()
    for i in range(6000):
        trace.add((i // 3) * 3 / 6000, {3002: 99.987654321, 3003: -97.3}.get(i, 50))
    original = list(trace)
    points, _ = trace.project(ChartViewport(), 300, False)
    assert len(points) <= 1204
    assert original[3002] in points and original[3003] in points
    view = ChartViewport(.499, .01)
    assert trace.project(view, 300, False)[0] == view.visible_points(original, False)
    assert list(trace) == original
    trace.project(ChartViewport(), 300, False)
    trace.add(1.0, 100)
    assert trace.project(ChartViewport(), 300, False)[0][-1] == (1, 100)
    trace.add(.5, -99)
    assert (.5, -99) in trace.project(ChartViewport(), 300, False)[0]
    assert trace.peak == 100


def test_disk_stall_does_not_stop_processing_or_drop_any_packet(tmp_path, monkeypatch):
    source = SimulatorSource()
    store = LapStore(tmp_path / "laps.json")
    store.ensure_active()
    capture = TelemetryCapture(source, store, None)
    writing = threading.Event()
    release = threading.Event()
    encode = laps._encode

    def blocked(obj):
        writing.set()
        release.wait(5)
        return encode(obj)

    monkeypatch.setattr(laps, "_encode", blocked)
    capture.start()
    try:
        assert writing.wait(2)
        limit = time.perf_counter() + 2
        while time.perf_counter() < limit and (capture.latest() or {}).get("packet_id", 0) < 12:
            time.sleep(.01)
        assert capture.latest()["packet_id"] >= 12
        assert store.list_laps()[0]["sample_count"] >= 12
    finally:
        release.set()
        capture.stop()
    recorded = LapStore(store.path).get(1)["samples"]
    assert [s["packet_id"] for s in recorded] == list(range(1, source.packet_id + 1))


def test_multi_lap_journal_recovers_late_time_and_torn_tail(tmp_path):
    store = LapStore(tmp_path / "laps.json")
    store.ensure_active()
    store.persistence = Persistence()
    sample = SimulatorSource().read()
    try:
        for i in range(6):
            store.record(replace(sample, packet_id=i+1, completed_laps=i//2,
                                 normalized_car_position=.1 if i%2 == 0 else .9,
                                 i_current_time=10000 if i%2 else 1, brake=.123456789012345))
            if i == 2:
                store.record(replace(sample, packet_id=3, completed_laps=1, i_last_time=10012))
    finally:
        store.persistence.stop()  # No checkpoint, like an interrupted recording.
        store.persistence = None
    journal = store._journal.read_bytes()
    store._journal.write_bytes(journal + b'[3,2,{"packet_id":7')
    recovered = LapStore(store.path)
    assert recovered.list_laps() == store.list_laps()
    assert recovered.get(1)["lap_time_ms"] == 10012
    assert [s["packet_id"] for i in range(1, 4) for s in recovered.get(i)["samples"]] == list(range(1, 7))
    assert recovered.get(3)["samples"][-1]["brake"] == .123456789012345
    recovered_path = tmp_path / "recovered.json"
    recovered_path.write_bytes(store.path.read_bytes())
    recovered_path.with_suffix(".samples.jsonl").write_bytes(store._journal.read_bytes())
    LapStore(recovered_path).record({"packet_id": 7, "completed_laps": 3})
    assert LapStore(recovered_path).get(4)["samples"][0]["packet_id"] == 7
    store.finish_lap()
    store._journal.write_bytes(journal)  # Crash after replace but before unlink.
    assert LapStore(store.path).list_laps() == store.list_laps()


def test_recording_restarts_while_previous_checkpoint_is_pending(tmp_path, monkeypatch):
    source = SimulatorSource()
    sessions = SessionManager(tmp_path, tmp_path / "absent")
    session = sessions.create_session()
    store = session["lap_store"]
    first = source.read()
    second = source.read()
    release = threading.Event()
    snapshot = laps._write_snapshot

    def blocked(*args):
        release.wait(5)
        snapshot(*args)

    monkeypatch.setattr(laps, "_write_snapshot", blocked)
    worker = Persistence()
    sessions.set_persistence(worker)
    try:
        sessions.record_telemetry(first)
        sessions.record_telemetry(replace(first, status=AC_OFF))
        sessions.record_telemetry(second)
        active = sessions.active_lap_store
        assert active is not store
        assert sessions.historical_store(session["id"]) is store
        assert active.get(1)["samples"] == [second.to_dict()]
        active.checkpoint()
    finally:
        release.set()
        sessions.set_persistence(None)
        worker.stop()
    for saved, sample in ((store, first), (active, second)):
        assert LapStore(saved.path).get(1)["samples"] == [json.loads(json.dumps(sample.to_dict()))]


def test_transient_disk_error_retries_complete_snapshot(tmp_path, monkeypatch):
    store = LapStore(tmp_path / "laps.json")
    store.ensure_active()
    store.persistence = Persistence()
    original = laps._encode
    failed = threading.Event()

    def fail_once(obj):
        if not failed.is_set():
            failed.set()
            raise OSError("disk error")
        return original(obj)

    monkeypatch.setattr(laps, "_encode", fail_once)
    try:
        store.record({"packet_id": 1})
        assert failed.wait(1)
        store.record({"packet_id": 2})
        store.flush()
        assert not store.persistence.error
    finally:
        store.persistence.stop()
    assert LapStore(store.path).get(1)["samples"] == [{"packet_id": 1}, {"packet_id": 2}]


@pytest.mark.parametrize("indent", [None, 2])
def test_chunked_reader_preserves_legacy_json_and_cache_invalidates(tmp_path, indent):
    sessions = SessionManager(tmp_path, tmp_path / "absent")
    record = sessions.create_session("Sesión inicial")
    sessions.close_active_session()
    path = record["lap_store"].path
    sample = {"track": 'á "{[ ]}"', "speed_kmh": 234.56789012345678, "brake": 1e-14,
              "car_coordinates": [-1, 0, 3.5], "gear": 2}
    data = {"metadata": record["metadata"], "laps": [{"id": 1, "samples": [sample] * 5000,
                                                       "completed": True, "name": "Uno"}]}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
    assert laps._read_snapshot(path) == data
    assert sessions.list_sessions()[0]["name"] == "Sesión inicial"
    data["metadata"]["name"] = "Prueba"
    path.write_text(json.dumps(data, indent=indent), encoding="utf-8")
    assert sessions.list_sessions()[0]["name"] == "Prueba"
    path.write_text(json.dumps(data["laps"], indent=indent), encoding="utf-8")
    assert laps._read_snapshot(path) == data["laps"]


def test_dashboard_channels_keep_raw_resolution_and_full_api(tmp_path):
    source = SimulatorSource()
    store = LapStore(tmp_path / "laps.json")
    server = TelemetryServer(source, ("127.0.0.1", 0), store)
    sample = source.read()
    for i in range(300):
        server.capture.record(replace(sample, packet_id=i, brake=i/300))
    thread = threading.Thread(target=server.httpd.serve_forever, args=(.01,))
    thread.start()
    try:
        client = HTTPConnection(*server.httpd.server_address, timeout=3)
        client.request("GET", "/api/laps/1?channels")
        chart = json.loads(client.getresponse().read())["samples"]
        client.request("GET", "/api/laps/1")
        full = json.loads(client.getresponse().read())["samples"]
        assert [s["brake"] for s in chart] == [i/300 for i in range(300)]
        assert [s["packet_id"] for s in full] == list(range(300))
        assert all("packet_id" not in s for s in chart)
        assert all({k: s[k] for k in c} == c for s, c in zip(full, chart))
    finally:
        server.httpd.shutdown()
        thread.join()
        server.httpd.server_close()
        server.capture.stop()


def test_tk_reuses_items_loads_history_and_closes_without_losing_live_data(tmp_path, monkeypatch):
    from PIL import Image
    track = tmp_path / "tracks" / "monza"
    (track / "data").mkdir(parents=True)
    Image.new("RGB", (200, 300)).save(track / "map.png")
    (track / "data" / "map.ini").write_text("[PARAMETERS]\nWIDTH=200\nHEIGHT=300\nSCALE_FACTOR=1\n")
    monkeypatch.setenv("ASSETTO_CORSA_PATH", str(track.parent))
    sessions = SessionManager(tmp_path / "sessions", tmp_path / "absent")
    history = sessions.create_session("Prueba")
    for i in range(1500):
        sessions.record_telemetry({"packet_id": i, "normalized_car_position": i/1500, "rpm": i})
    sessions.close_active_session()
    store = sessions.create_session()["lap_store"]
    source = SimulatorSource()
    try:
        app = TelemetryApp(source, store, sessions)
    except tk.TclError as exc:
        if "display" in str(exc):
            pytest.skip("Tk display unavailable")
        raise
    app.attributes("-alpha", 0)
    errors = []
    app.report_callback_exception = lambda cls, exc, tb: errors.append(exc)

    def wait_for(ready):
        deadline = time.perf_counter() + 5
        while not ready() and time.perf_counter() < deadline:
            app.update()
            time.sleep(.005)
        assert not errors
        assert ready()

    closed = threading.Event()
    app.bind("<Destroy>", lambda event: closed.set() if event.widget is app else None)
    try:
        canvas = app._canvases["brake"]
        wait_for(lambda: canvas.find_withtag("trace"))
        first = canvas.find_withtag("trace")[0]
        offset = len(app._history["speed"])
        wait_for(lambda: len(app._history["speed"]) > offset)
        assert first in canvas.find_withtag("trace")
        app.notebook.select(app.track_map_tab)
        wait_for(lambda: getattr(app.track_map, "_marker_id", None))
        marker = app.track_map._marker_id
        image = app.track_map._image_id
        coords = app.track_map.canvas.coords(marker)
        wait_for(lambda: app.track_map.canvas.coords(marker) != coords)
        assert (image, marker) == (app.track_map._image_id, app.track_map._marker_id)
        app.notebook.select(app.tyre_tab)
        wait_for(lambda: app._tyre_size is not None)
        assert len(app._tyre_readings) == 4
        tyres = app.tyre_canvas.find_all()
        app._draw_tyre_monitor()
        assert app.tyre_canvas.find_all() == tyres
        app.notebook.select(app.standings_tab)
        wait_for(lambda: app.standings_tab.board)
        board = app.standings_tab.board
        row = app.standings_tab.body.find_withtag("driver1")
        rows = list(board["rows"])
        rows[0] = {**rows[0], "tyre": {**rows[0]["tyre"], "code": "Z"}}
        app.standings_tab.display({**board, "rows": rows})
        assert row and row == app.standings_tab.body.find_withtag("driver1")
        app._open_session(history["id"])
        app.notebook.select(app.analysis_tab)
        chart = app._analysis_canvases["rpm"]
        wait_for(lambda: chart.series and len(chart.series[0][1]) == 1500)
        assert first in canvas.find_withtag("trace")
        assert sessions.active_lap_store is store
        app.after(5000, app.quit)
        app._request_close()
        app.mainloop()
        assert closed.is_set() and not errors
    finally:
        if not closed.is_set():
            app.destroy()
    assert sum(row["sample_count"] for row in LapStore(store.path).list_laps()) == source.packet_id
