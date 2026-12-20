"""Reproducible, isolated workloads. Run each mode in a fresh Python process."""
import ctypes
import gc
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ac_telemetry.capture import TelemetryCapture
from ac_telemetry import server
from ac_telemetry.desktop import TelemetryApp
from ac_telemetry.laps import LapStore
from ac_telemetry.sessions import SessionManager
from ac_telemetry.source import SimulatorSource


def memory():
    if sys.platform == "win32":
        counters = (ctypes.c_size_t * 10)()
        if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(counters), ctypes.sizeof(counters)):
            raise ctypes.WinError()
        return round(counters[1] / 2**20, 1)  # PeakWorkingSetSize, Win64
    import resource
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def series(n, start=0):
    sample = SimulatorSource().read()
    for i in range(start, start + n):
        x = i / 6200
        sample.packet_id = i + 1
        sample.normalized_car_position = x
        sample.speed_kmh = 200 + 80 * math.sin(50 * x)
        sample.steering = math.sin(20 * x)
        sample.rpm = round(sample.speed_kmh * 30)
        sample.gear = int(sample.speed_kmh // 50)
        sample.brake = max(0, math.cos(40 * x))
        sample.throttle = 1 - sample.brake
        sample.i_current_time = i * 10
        yield sample


def measure(label, function, count):
    times = []
    cpu = time.process_time()
    for i in range(count):
        begin = time.perf_counter()
        function(i)
        times.append((time.perf_counter() - begin) * 1000)
    print(label, "median_ms", round(statistics.median(times), 2), "max_ms", round(max(times), 2),
          "cpu_ms", round((time.process_time() - cpu) * 1000), "peak_MiB", memory(), flush=True)


def disk(root):
    sessions = SessionManager(root, root / "absent")
    store = sessions.create_session()["lap_store"]

    def record(lap):
        for sample in series(6000):
            sample.packet_id += 6000 * lap
            sample.completed_laps = sample.lap_number = lap
            sample.i_last_time = 60000 if lap else 0
            sessions.record_telemetry(sample)

    measure("6 x 6000", record, 6)
    measure("flush", lambda _: sessions.close_active_session(), 1)
    measure("list", lambda _: sessions.list_sessions(), 5)
    saved = LapStore(store.path)
    assert [s["packet_id"] for i in range(1, 7) for s in saved.get(i)["samples"]] == list(range(1, 36001))
    assert all(lap["time"] == "01:00.000" for lap in saved.list_laps()[1:])


def long_session(root):
    """Accelerated hour at 100 Hz, with the real capture queues and journal."""
    sessions = SessionManager(root, root / "absent")
    store = sessions.create_session()["lap_store"]
    path = store.path
    before = time.perf_counter()
    cpu = time.process_time()

    def replay():
        from dataclasses import replace
        for lap in range(60):
            for sample in series(6000):
                capture._queue.put((replace(sample, packet_id=lap*6000 + sample.packet_id,
                                            lap_number=lap, completed_laps=lap,
                                            i_last_time=60000 if lap else 0), None, ""))
            # Keep the synthetic producer from outrunning memory at unlimited speed.
            while capture._queue.qsize() > 12000:
                time.sleep(.005)

    with patch.object(TelemetryCapture, "_read", lambda self: replay()):
        # Reader target is assigned in __init__.
        capture = TelemetryCapture(SimulatorSource(), store, sessions)
        capture.start()
        capture.stop()
    print("360000 samples through shutdown", round(time.perf_counter()-before, 2),
          "cpu_s", round(time.process_time()-cpu, 2), "peak_MiB", memory(), flush=True)
    del sessions, store, capture
    gc.collect()
    before = time.perf_counter()
    saved = LapStore(path)
    assert len(saved.list_laps()) == 60
    assert all(lap["time"] == "01:00.000" for lap in saved.list_laps()[1:])
    for lap in range(60):
        samples = saved.get(lap + 1)["samples"]
        assert len(samples) == 6000
        for sample, expected in zip(samples, series(6000)):
            assert sample["packet_id"] == lap*6000 + expected.packet_id
            assert (sample["brake"], sample["throttle"]) == (expected.brake, expected.throttle)
    print("reopen and validate", round(time.perf_counter()-before, 2), "peak_MiB", memory())


def desktop(root):
    source = SimulatorSource()
    store = LapStore(root / "laps.json")
    # Exclude setup and disk from GUI measurements.
    with patch.object(TelemetryCapture, "start", lambda self: None):
        app = TelemetryApp(source, store)
    app.attributes("-alpha", 0)
    app.geometry("1280x800")
    app.update()
    for sample in series(6000):
        app._update_history(sample, 1)

    def frame(i):
        for sample in series(10, 6000 + 10 * i):
            app._update_history(sample, 1)
        app._draw_live()
        app.update_idletasks()

    measure("live", frame, 20)
    for lap in range(4):
        data = [s.to_dict() for s in series(6000)]
        if lap:
            store._start_lap()
        store._laps[-1].update(samples=data, completed=True)
    app.notebook.select(app.analysis_tab)
    app.update_idletasks()
    app._refresh_laps()
    for check in app._lap_checks.values():
        check.set(True)
    measure("overlay first", lambda i: (app._draw_analysis(), app.update_idletasks()), 1)
    measure("overlay refresh", lambda i: (app._draw_analysis(), app.update_idletasks()), 6)

    def zoom(i):
        charts = app._analysis_canvases
        charts["speed"].viewport.zoom(.5, True)
        for chart in charts.values():
            app._paint_canvas(chart)
        app.update_idletasks()

    measure("zoom", zoom, 12)
    board = source.read_standings(source.read())
    app.notebook.select(app.standings_tab)
    app.update_idletasks()

    def standings(i):
        app.standings_tab.display({**board, "title": str(i)})
        app.update_idletasks()

    measure("standings", standings, 30)
    app.destroy()


def capture(root):
    source = SimulatorSource()
    store = LapStore(root / "laps.json")
    app = TelemetryApp(source, store)
    app.attributes("-alpha", 0)
    app.geometry("1280x800")
    begin = time.perf_counter()
    cpu = time.process_time()
    app.after(5000, app.quit)
    app.mainloop()
    elapsed = time.perf_counter() - begin
    packets = source.packet_id
    print("Hz", round(packets / elapsed, 2), "cpu_pct_core", round(100 * (time.process_time() - cpu) / elapsed, 2),
          "peak_MiB", memory())
    app.destroy()
    assert len(LapStore(store.path).get(1)["samples"]) == source.packet_id


def web(root):
    # Run the actual canvas code in a fresh headless browser, without network or timers.
    html = (ROOT / "src/ac_telemetry/dashboard.html").read_text(encoding="utf-8")
    js = Path(__file__).with_name("benchmark_dashboard.js").read_text(encoding="utf-8")
    page = root / "index.html"
    page.write_text(html.replace("<script>", "<script>window.setInterval=()=>{};window.fetch=()=>new Promise(()=>{});")
                    .replace("</script>", js + "</script>"), encoding="utf-8")
    print(json.loads(chrome_dom(root, page.as_uri()).split(b"BENCH:", 1)[1].split(b"</body>", 1)[0]))


def chrome_dom(root, url, *options):
    chrome = os.environ.get("CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    result = subprocess.run([chrome, "--headless", "--no-first-run", "--disable-background-networking", "--enable-precise-memory-info",
                             "--window-size=1280,800", "--user-data-dir=" + str(root / "profile"),
                             "--dump-dom", *options, url], capture_output=True, timeout=60, check=True)
    return result.stdout


def browser(root):
    source = SimulatorSource()
    sessions = SessionManager(root, root / "absent")
    store = sessions.create_session()["lap_store"]
    app = server.TelemetryServer(source, ("127.0.0.1", 0), store, sessions)
    for sample in series(6000):
        app.capture.record(sample)
    source.packet_id = 6000
    source.started -= 27.1
    script = """
    (async()=>{
      const wait=async fn=>{
        for(let i=0;i<200;i++){
          if(fn())return;
          await new Promise(resolve=>setTimeout(resolve,25));
        }
        throw Error(String(fn));
      };
      await wait(()=>liveLap.samples.length>0);
      $('analysisTab').click();
      const chart=$('analysisCharts').querySelector('canvas');
      await wait(()=>chart.series.length===2);
      if(chart.series[1].values.length!==6000)throw Error('Missing lap samples');
      chart.dispatchEvent(new WheelEvent('wheel',{deltaY:-1,clientX:500}));
      $('tyreTab').click();
      await wait(()=>$('tempFL').textContent.includes('°C'));
      $('standingsTab').click();
      await wait(()=>$('standingsRows').children.length===10);
      $('mapTab').click();
      await wait(()=>$('mapTitle').textContent.includes('monza'));
      $('liveTab').click();
      $('analysisTab').click();
      await wait(()=>chart.viewport.span===.8&&chart.series.length===2);
      document.body.dataset.test='passed';
    })().catch(error=>document.body.dataset.test=String(error));
    """
    thread = threading.Thread(target=app.httpd.serve_forever, args=(.01,))
    thread.start()
    begin = time.perf_counter()
    cpu = time.process_time()
    app.capture.start()
    try:
        with patch.object(server, "HTML", server.HTML.replace("</script>", script + "</script>")):
            dom = chrome_dom(root, "http://127.0.0.1:" + str(app.httpd.server_port), "--virtual-time-budget=8000")
        print("Chrome", dom.partition(b"<body")[2][:160])
        assert b'data-test="passed"' in dom
    finally:
        elapsed = time.perf_counter() - begin
        print("server Hz", round((source.packet_id-6000)/elapsed, 2), "cpu_pct_core",
              round(100*(time.process_time()-cpu)/elapsed, 2), "peak_MiB", memory())
        app.httpd.shutdown()
        thread.join()
        app.httpd.server_close()
        app.capture.stop()
    assert sum(lap["sample_count"] for lap in LapStore(store.path).list_laps()) == source.packet_id


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        {"disk": disk, "desktop": desktop, "capture": capture, "web": web,
         "long": long_session, "browser": browser}[sys.argv[1]](Path(folder))
