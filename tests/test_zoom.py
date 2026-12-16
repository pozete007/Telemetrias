import shutil
import subprocess
import tkinter as tk
from pathlib import Path

import pytest

from ac_telemetry.desktop import ChartViewport, PLOT_LEFT, PLOT_RIGHT, TelemetryApp
from ac_telemetry.laps import LapStore
from ac_telemetry.source import SimulatorSource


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


def test_mouse_navigation_syncs_only_one_tab_and_survives_refresh(tmp_path, monkeypatch):
    # Exercise Tk bindings without starting a background telemetry loop.
    monkeypatch.setattr(TelemetryApp, "after", lambda *args: None)
    try:
        app = TelemetryApp(SimulatorSource(), LapStore(tmp_path / "laps.json"))
    except tk.TclError as exc:
        if "display" in str(exc):
            pytest.skip("Tk display unavailable")
        raise
    try:
        app.attributes("-alpha", 0.0)
        app.update()
        app._refresh()
        live = app._canvases
        analysis = app._analysis_canvases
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
        app.source.started -= 28
        app._refresh()
        assert view.span == 0.8 and view.start == pytest.approx(0.2)
        live["rpm"].event_generate("<MouseWheel>", x=x, delta=-120)
        assert view == ChartViewport()

        app.notebook.select(app.analysis_tab)
        app._toggle_compare()
        app.update()
        analysis["gear"].event_generate("<MouseWheel>", x=x, delta=120)
        assert view == ChartViewport()
        for chart in analysis.values():
            assert chart.viewport.span == 0.8
            assert [color for _, _, color in chart.series] == list(app.LAP_COLORS[:2])
        for time in (1000, 1100):
            analysis["speed"].event_generate("<ButtonPress-1>", x=x, time=time)
            analysis["speed"].event_generate("<ButtonRelease-1>", x=x, time=time + 20)
        assert all(chart.viewport == ChartViewport() for chart in analysis.values())
    finally:
        app.destroy()


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is required for the dashboard test")
def test_dashboard_zoom():
    subprocess.run(["node", str(Path(__file__).with_name("dashboard_zoom.js"))], check=True, timeout=15)
