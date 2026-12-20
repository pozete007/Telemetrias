import shutil
import subprocess
import tkinter as tk
from dataclasses import replace
from pathlib import Path

import pytest

from ac_telemetry.capture import TelemetryCapture
from ac_telemetry.desktop import ChartViewport, PLOT_LEFT, PLOT_RIGHT, TelemetryApp
from ac_telemetry.laps import LapStore
from ac_telemetry.source import AC_OFF, AC_PAUSE, SimulatorSource


@pytest.mark.parametrize("anchor", [0.0, 0.23, 0.5, 1.0])
def test_zoom_preserves_cursor_position_and_stays_inside_lap(anchor):
    view = ChartViewport()
    for _ in range(50):
        view.zoom(anchor, True)
        assert view.start + view.span * anchor == pytest.approx(anchor)
    assert view.span == 0.01
    view.move_to(-3)
    assert view.start == 0
    view.move_to(3)
    assert view.start + view.span == 1
    for _ in range(50):
        view.zoom(anchor, False)
        assert 0 <= view.start <= 1 - view.span
    assert view == ChartViewport()


def test_clip_interpolates_edges_and_keeps_gear_steps_without_changing_samples():
    points = [(0.0, 2), (0.5, 4), (1.0, 6)]
    original = points.copy()
    view = ChartViewport(0.25, 0.5)
    assert view.visible_points(points, False) == [(0.25, 3), (0.5, 4), (0.75, 5)]
    assert view.visible_points(points, True) == [(0.25, 2), (0.5, 4), (0.75, 4)]
    assert view.visible_points([(0.0, 0), (1.0, 4)], False) == [(0.25, 1), (0.75, 3)]
    assert view.visible_points([(0.0, 1), (0.1, 2)], False) == []
    assert points == original


def test_mouse_navigation_syncs_one_tab_and_survives_refresh_and_pause(tmp_path, monkeypatch):
    # Exercise Tk bindings without starting a background telemetry loop.
    monkeypatch.setattr(TelemetryApp, "after", lambda *args: None)
    monkeypatch.setattr(TelemetryCapture, "start", lambda self: None)
    try:
        app = TelemetryApp(SimulatorSource(), LapStore(tmp_path / "laps.json"))
    except tk.TclError as exc:
        if "display" in str(exc):
            pytest.skip("Tk display unavailable")
        raise
    try:
        app.attributes("-alpha", 0.0)
        app.update()
        positions = []
        monkeypatch.setattr(app.track_map, "update_telemetry",
                            lambda sample, simulated: positions.append(sample.car_coordinates))
        pedals = [.112345, .112401, .74, .52, .31]
        for value in pedals:
            sample = replace(app.source.read(), car_coordinates=(7, 0, 3), i_current_time=4500)
            sample.normalized_car_position = .01
            sample.brake, sample.throttle = value, 1 - value
            app.capture.record(sample)
        app._refresh()
        live = app._canvases
        analysis = app._analysis_canvases
        app._draw_analysis()
        for charts in (live, analysis):
            for key in ("throttle", "brake"):
                chart = charts[key]
                values = [v if key == "brake" else 1 - v for v in pedals]
                assert chart.series[0][1] == [(.01, value * 100) for value in values]
                lines = [item for item in chart.find_all() if chart.type(item) == "line"]
                assert len(lines) == 12  # eleven grid lines and one continuous trace
                assert len(chart.coords(lines[-1])) == len(pedals) * 2
                assert not chart.getboolean(chart.itemcget(lines[-1], "smooth"))
        assert set(live) == set(analysis) == {"speed", "steering", "throttle", "brake", "rpm", "gear"}
        canvas = live["steering"]
        width = canvas.winfo_width() - PLOT_LEFT - PLOT_RIGHT
        x = PLOT_LEFT + width // 4
        canvas.event_generate("<MouseWheel>", x=x, delta=120)
        view = canvas.viewport
        assert view.start == pytest.approx((x - PLOT_LEFT) / width * 0.2)
        assert view.span == 0.8
        assert all(chart.viewport is view for chart in live.values())
        assert all(chart.viewport == ChartViewport() for chart in analysis.values())
        canvas.event_generate("<ButtonPress-1>", x=x)
        canvas.event_generate("<B1-Motion>", x=x - width)
        canvas.event_generate("<ButtonRelease-1>", x=x - width)
        assert view.start == pytest.approx(0.2)
        app.capture.record(replace(sample, status=AC_PAUSE, car_coordinates=(0, 0, 0),
                                   tyre_compound="HARD", i_current_time=0))
        for tab in (app.track_map_tab, app.tyre_tab, app.live_tab):
            app.notebook.select(tab)
            app.update()
            app._refresh()
            assert app.status["text"] == "● SESIÓN EN PAUSA"
            assert app.status["fg"] == "#ffdb54"
        assert positions == [(7, 0, 3)]
        assert app._tyre_temperatures == sample.tyre_core_temperature
        assert app._tyre_compound == sample.tyre_compound
        assert app._vars["current"].get() == "00:04.500"
        assert len(app._history["speed"]) == len(pedals)
        app.capture.record(app.source.read())
        app._refresh()
        assert app.status["text"] == "● CONECTADO"
        assert len(app._history["speed"]) == len(pedals) + 1
        assert view.span == 0.8 and view.start == pytest.approx(0.2)
        app.source.started -= 28
        app.capture.record(app.source.read())
        app._refresh()
        assert view.span == 0.8 and view.start == pytest.approx(0.2)
        live["rpm"].event_generate("<MouseWheel>", x=x, delta=-120)
        assert view == ChartViewport()

        app.notebook.select(app.analysis_tab)
        app.update()
        assert app._lap_checks[1].get() and not app._lap_checks[2].get()
        app._lap_rows[2].invoke()
        analysis["gear"].event_generate("<MouseWheel>", x=x, delta=120)
        assert view == ChartViewport()
        for chart in analysis.values():
            assert chart.viewport.span == 0.8
            assert [color for _, _, color in chart.series] == [app._lap_rows[i]["fg"] for i in (2, 1)]
        app._lap_rows[2].invoke()
        for chart in analysis.values():
            assert chart.viewport.span == 0.8
            assert [color for _, _, color in chart.series] == [app._lap_rows[1]["fg"]]
        app._lap_rows[1].invoke()
        app._refresh_laps()
        assert all(not chart.series for chart in analysis.values())
        app._lap_rows[2].invoke()
        for time in (1000, 1100):
            analysis["speed"].event_generate("<ButtonPress-1>", x=x, time=time)
            analysis["speed"].event_generate("<ButtonRelease-1>", x=x, time=time + 20)
        assert all(chart.viewport == ChartViewport() for chart in analysis.values())
        selected = {i for i, check in app._lap_checks.items() if check.get()}
        app.capture.record(replace(app.source.read(), completed_laps=4))
        timed = replace(app.source.read(), completed_laps=5, i_last_time=89543, i_best_time=89543)
        app.capture.record(timed)
        app.capture.standings = app.source.read_standings(timed)
        app._refresh()
        missing = replace(app.source.read(), completed_laps=5, is_in_pit=True, i_last_time=0, i_best_time=0)
        app.capture.record(missing)
        app.capture.standings = app.source.read_standings(missing)
        for tab in (app.standings_tab, app.live_tab, app.analysis_tab):
            app.notebook.select(tab)
            app.update()
            app._refresh()
        player = next(r for r in app.standings_tab.board["rows"] if r["player"])
        assert player["times"][-2]["text"] == "01:29.543"
        assert app._lap_rows[3]["text"].endswith("05")
        assert app._lap_rows[3].time_label["text"] == "01:29.543"
        assert {i for i, check in app._lap_checks.items() if check.get()} == selected
        app.capture.record(replace(sample, status=AC_OFF))
        app._refresh()
        assert app.status["text"] == "● SESIÓN FINALIZADA"
        assert not app._history
    finally:
        app.destroy()


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is required for the dashboard test")
def test_dashboard_zoom():
    subprocess.run(["node", str(Path(__file__).with_name("dashboard_zoom.js"))], check=True, timeout=15)
