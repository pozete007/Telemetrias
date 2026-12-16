from __future__ import annotations

import math
import tkinter as tk
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from operator import itemgetter
from tkinter import simpledialog, ttk

from .source import SimulatorSource, Telemetry, TelemetrySource, TYRE_TEMP_THRESHOLDS
from .laps import LapStore
from .sessions import SessionManager
from .track_map import TrackMapView


PLOT_LEFT, PLOT_RIGHT = 24, 8
Point = tuple[float, float]
Series = list[tuple[str, list[Point], str]]


@dataclass
class ChartViewport:
    """Horizontal interval shared by all charts in one tab, in fractions of a lap."""

    start: float = 0.0
    span: float = 1.0

    def reset(self) -> None:
        self.start, self.span = 0.0, 1.0

    def move_to(self, start: float) -> None:
        self.start = max(0.0, min(1.0 - self.span, start))

    def zoom(self, anchor: float, zoom_in: bool) -> None:
        anchor = max(0.0, min(1.0, anchor))
        old_span = self.span
        self.span = max(0.01, min(1.0, old_span * (0.8 if zoom_in else 1.25)))
        self.move_to(self.start + anchor * (old_span - self.span))

    def visible_points(self, values: list[Point], stepped: bool) -> list[Point]:
        """Clip a sorted line at the plot edges without changing the source samples."""
        if self.span == 1.0:
            return values
        end = self.start + self.span
        first = bisect_left(values, self.start, key=itemgetter(0))
        last = bisect_right(values, end, key=itemgetter(0))
        visible = values[first:last]

        def edge(index: int, x: float) -> Point:
            x0, y0 = values[index - 1]
            x1, y1 = values[index]
            return x, y0 if stepped else y0 + (y1 - y0) * (x - x0) / (x1 - x0)

        if 0 < first < len(values) and values[first][0] > self.start:
            visible.insert(0, edge(first, self.start))
        if 0 < last < len(values) and values[last - 1][0] < end:
            visible.append(edge(last, end))
        return visible


class TelemetryApp(tk.Tk):
    """Native Windows desktop application for live AC telemetry."""

    LAP_COLORS = ("#67e8a4", "#60a5fa", "#fb7185", "#fbbf24", "#c084fc", "#22d3ee")

    def __init__(self, source: TelemetrySource, lap_store: LapStore, sessions: SessionManager | None = None) -> None:
        super().__init__()
        self.source = source
        self.lap_store = lap_store
        self.sessions = sessions
        if self.sessions is None:
            self.lap_store.ensure_active()
        self.title("AC Telemetry")
        self.geometry("1080x760")
        self.minsize(900, 620)
        self.configure(bg="#101216")
        self.protocol("WM_DELETE_WINDOW", self._close_app)
        self._vars: dict[str, tk.StringVar] = {}
        self._bars: dict[str, ttk.Progressbar] = {}
        self._history: dict[str, list[tuple[float, float]]] = {}
        self._live_lap_id: int | None = None
        self._canvases: dict[str, tk.Canvas] = {}
        self._analysis_canvases: dict[str, tk.Canvas] = {}
        self._selected_lap_id = tk.StringVar(value="")
        self._compare_mode = tk.BooleanVar(value=False)
        self._lap_checks: dict[int, tk.BooleanVar] = {}
        self._lap_ids_seen: set[int] = set()
        self._tyre_temperatures = (0.0, 0.0, 0.0, 0.0)
        self._tyre_compound = "MEDIUM"
        self._build_ui()
        self._build_session_menu()
        self._refresh_laps()
        self.after(100, self._refresh)

    def _close_app(self) -> None:
        close_source = getattr(self.source, "close", None)
        try:
            if callable(close_source):
                close_source()
        finally:
            self.destroy()

    def _build_session_menu(self) -> None:
        if hasattr(self, "session_label"):
            self.session_label.destroy()
        menu = tk.Menu(self)
        navigation_menu = tk.Menu(menu, tearoff=False)
        navigation_menu.add_command(label="En vivo", command=lambda: self.notebook.select(self.live_tab))
        navigation_menu.add_command(label="Análisis", command=lambda: self.notebook.select(self.analysis_tab))
        navigation_menu.add_command(label="Neumáticos", command=lambda: self.notebook.select(self.tyre_tab))
        navigation_menu.add_command(label="Track Map", command=lambda: self.notebook.select(self.track_map_tab))
        menu.add_cascade(label="Navegación", menu=navigation_menu)
        if self.sessions is not None:
            sessions_menu = tk.Menu(menu, tearoff=False)
            menu.add_cascade(label="Sesiones", menu=sessions_menu)
            sessions_menu.add_command(label="Nueva sesión", command=self._new_session)
            sessions_menu.add_command(label="Abrir sesión...", command=self._open_session_dialog)
            sessions_menu.add_separator()
            recent_menu = tk.Menu(sessions_menu, tearoff=False)
            sessions_menu.add_cascade(label="Recientes", menu=recent_menu)
            for session in self.sessions.list_sessions():
                session_id = str(session["id"])
                name = str(session["name"])
                recent_menu.add_command(label=name, command=lambda sid=session_id: self._open_session(sid))
            sessions_menu.add_command(label="Renombrar sesión...", command=self._rename_session)
            sessions_menu.add_command(label="Cerrar sesión activa", command=self._close_active_session)
        self.config(menu=menu)

        if self.sessions is not None:
            self.session_name = tk.StringVar(value=self._current_session_name())
            self.session_label = ttk.Label(self.header, textvariable=self.session_name, style="Muted.TLabel")
            self.session_label.pack(side="right", padx=(12, 12))

    def _current_session_name(self) -> str:
        if self.sessions is None:
            return "Sesión local"
        session_id = self.sessions.viewed_session_id
        if session_id is None:
            return "Sin sesión seleccionada"
        metadata = next((item for item in self.sessions.list_sessions() if item["id"] == session_id), None)
        if metadata is None:
            return "Sesión desconocida"
        suffix = " [grabación]" if session_id == self.sessions.active_session_id else " [histórica]"
        return str(metadata["name"]) + suffix

    def _new_session(self) -> None:
        name = simpledialog.askstring("Nueva sesión", "Nombre:", parent=self)
        if name is None:
            return
        result = self.sessions.create_session(name.strip() or "Sesión nueva")
        self.lap_store = result["lap_store"]
        self._lap_ids_seen = set()
        self.session_name.set(self._current_session_name())
        self._refresh_laps()
        self._build_session_menu()

    def _open_session(self, session_id: str) -> None:
        result = self.sessions.open_session(session_id)
        if result is None:
            return
        self.lap_store = result["lap_store"]
        self._lap_ids_seen = set()
        self._lap_checks = {}
        self.session_name.set(self._current_session_name())
        self._refresh_laps()

    def _open_session_dialog(self) -> None:
        sessions = self.sessions.list_sessions()
        if not sessions:
            return
        dialog = tk.Toplevel(self)
        dialog.title("Abrir sesión")
        dialog.transient(self)
        dialog.grab_set()
        listbox = tk.Listbox(dialog, width=50)
        listbox.pack(fill="both", expand=True, padx=12, pady=12)
        for session in sessions:
            listbox.insert("end", f"{session['name']} | {session['created_at']}")
        listbox.selection_set(0)

        def open_selected() -> None:
            selection = listbox.curselection()
            if selection:
                self._open_session(str(sessions[selection[0]]["id"]))
            dialog.destroy()

        tk.Button(dialog, text="Abrir", command=open_selected).pack(pady=(0, 12))

    def _rename_session(self) -> None:
        if self.sessions is None or self.sessions.viewed_session_id is None:
            return
        session_id = self.sessions.viewed_session_id
        current = next((item for item in self.sessions.list_sessions() if item["id"] == session_id), None)
        if current is None:
            return
        name = simpledialog.askstring("Renombrar sesión", "Nombre:", initialvalue=str(current["name"]), parent=self)
        if name is not None:
            self.sessions.rename_session(session_id, name.strip() or str(current["name"]))
            self.session_name.set(self._current_session_name())
            self._build_session_menu()

    def _close_active_session(self) -> None:
        if self.sessions is not None:
            self.sessions.close_active_session()
            self.session_name.set(self._current_session_name())

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("App.TFrame", background="#101216")
        style.configure("Card.TFrame", background="#191c22")
        style.configure("Title.TLabel", background="#101216", foreground="#eef1f5", font=("Segoe UI", 22, "bold"))
        style.configure("Muted.TLabel", background="#101216", foreground="#9ca6b7", font=("Segoe UI", 10))
        style.configure("CardLabel.TLabel", background="#191c22", foreground="#9ca6b7", font=("Segoe UI", 9))
        style.configure("Value.TLabel", background="#191c22", foreground="#eef1f5", font=("Segoe UI", 24, "bold"))
        style.configure("Green.TLabel", background="#191c22", foreground="#67e8a4", font=("Segoe UI", 18, "bold"))
        style.configure("Telemetry.Horizontal.TProgressbar", troughcolor="#2c313b", background="#67e8a4", bordercolor="#2c313b", lightcolor="#67e8a4", darkcolor="#67e8a4")

        root = ttk.Frame(self, style="App.TFrame", padding=24)
        root.pack(fill="both", expand=True)
        header = ttk.Frame(root, style="App.TFrame")
        header.pack(fill="x", pady=(0, 12))
        self.header = header
        ttk.Label(header, text="AC Telemetry", style="Title.TLabel").pack(side="left")
        self.status = ttk.Label(header, text="● CONECTADO", style="Green.TLabel")
        self.status.pack(side="right")

        notebook = ttk.Notebook(root)
        notebook.pack(fill="both", expand=True)
        self.notebook = notebook
        self.live_tab = ttk.Frame(notebook, style="App.TFrame")
        self.analysis_tab = ttk.Frame(notebook, style="App.TFrame")
        self.tyre_tab = ttk.Frame(notebook, style="App.TFrame")
        self.track_map_tab = ttk.Frame(notebook, style="App.TFrame")
        notebook.add(self.live_tab, text="  EN VIVO  ")
        notebook.add(self.analysis_tab, text="  ANÁLISIS  ")
        notebook.add(self.tyre_tab, text="  NEUMÁTICOS  ")
        notebook.add(self.track_map_tab, text="  TRACK MAP  ")
        self._build_live(self.live_tab)
        self._build_analysis(self.analysis_tab)
        self.analysis_tab.bind("<Map>", lambda _event: self._draw_analysis())
        self._build_tyre_monitor(self.tyre_tab)
        self.track_map = TrackMapView(self.track_map_tab)
        self.track_map.pack(fill="both", expand=True, padx=12, pady=8)

    def _build_live(self, parent: ttk.Frame) -> None:
        cards_frame = ttk.Frame(parent, style="App.TFrame")
        cards_frame.pack(fill="x", expand=False, pady=(12, 0))
        for column in range(4): cards_frame.columnconfigure(column, weight=1)
        for row in range(2): cards_frame.rowconfigure(row, weight=1)
        cards = [("speed", "VELOCIDAD", "km/h"), ("rpm", "RÉGIMEN", "rpm"), ("gear", "MARCHA", ""), ("fuel", "COMBUSTIBLE", "L"), ("throttle", "ACELERADOR", "%"), ("brake", "FRENO", "%"), ("latg", "G LATERAL", "g"), ("drs", "DRS", "")]
        for index, (key, label, unit) in enumerate(cards):
            card = ttk.Frame(cards_frame, style="Card.TFrame", padding=18)
            card.grid(row=index // 4, column=index % 4, sticky="nsew", padx=6, pady=6)
            ttk.Label(card, text=label, style="CardLabel.TLabel").pack(anchor="w")
            value = tk.StringVar(value="—")
            self._vars[key] = value
            line = ttk.Frame(card, style="Card.TFrame")
            line.pack(anchor="w", pady=(12, 0))
            ttk.Label(line, textvariable=value, style="Value.TLabel").pack(side="left")
            if unit: ttk.Label(line, text=f" {unit}", style="CardLabel.TLabel").pack(side="left", anchor="s", pady=(0, 5))
            if key in {"throttle", "brake"}:
                bar = ttk.Progressbar(card, style="Telemetry.Horizontal.TProgressbar", maximum=100)
                bar.pack(fill="x", pady=(14, 0)); self._bars[key] = bar

        footer = ttk.Frame(parent, style="App.TFrame")
        footer.pack(fill="x", pady=(10, 0))
        self.packet = tk.StringVar(value="Paquete: —")
        ttk.Label(footer, textvariable=self.packet, style="Muted.TLabel").pack(side="left")
        ttk.Label(footer, text="Vuelta:", style="Muted.TLabel").pack(side="left", padx=(30, 6))
        self.live_lap = ttk.Combobox(footer, state="readonly", width=22)
        self.live_lap.pack(side="left")
        self.live_lap.bind("<<ComboboxSelected>>", lambda _event: self._selected_lap_id.set(self.live_lap.get()))

        ttk.Label(footer, text="Detección automática", style="Muted.TLabel").pack(side="left", padx=(8, 0))

        history = ttk.Frame(parent, style="App.TFrame")
        history.pack(fill="both", expand=True, pady=(10, 0))
        for index in range(6): history.columnconfigure(index, weight=1)
        history.rowconfigure(0, weight=1)
        self._build_chart_row(history, self._canvases, footer)

    def _build_analysis(self, parent: ttk.Frame) -> None:
        toolbar = ttk.Frame(parent, style="App.TFrame")
        toolbar.pack(fill="x", pady=(12, 8))
        ttk.Label(toolbar, text="Vuelta:", style="Muted.TLabel").pack(side="left")
        self.analysis_lap = ttk.Combobox(toolbar, textvariable=self._selected_lap_id, state="readonly", width=22)
        self.analysis_lap.pack(side="left", padx=(6, 10))
        self.analysis_lap.bind("<<ComboboxSelected>>", lambda _event: self._draw_analysis())
        ttk.Button(toolbar, text="Compare", command=self._toggle_compare).pack(side="left")

        self.compare_panel = ttk.Frame(parent, style="Card.TFrame", padding=8)
        self.compare_panel.pack(fill="x", pady=(0, 8))
        self.compare_panel.pack_forget()

        charts = ttk.Frame(parent, style="App.TFrame")
        charts.pack(fill="both", expand=True)
        for index in range(6): charts.columnconfigure(index, weight=1)
        charts.rowconfigure(0, weight=1)
        self._build_chart_row(charts, self._analysis_canvases, toolbar)

    def _build_tyre_monitor(self, parent: ttk.Frame) -> None:
        title = ttk.Frame(parent, style="App.TFrame")
        title.pack(fill="x", pady=(14, 8))
        ttk.Label(title, text="MONITOR DE NEUMÁTICOS", style="Title.TLabel").pack(side="left")
        self.tyre_compound_label = ttk.Label(title, text="COMPUESTO: MEDIUM", style="CardLabel.TLabel")
        self.tyre_compound_label.pack(side="right")

        canvas = tk.Canvas(parent, width=520, height=500, bg="#101216", highlightthickness=0)
        canvas.pack(expand=True)
        self.tyre_canvas = canvas
        canvas.bind("<Configure>", lambda _event: self._draw_tyre_monitor())

        legend = ttk.Frame(parent, style="App.TFrame")
        legend.pack(fill="x", pady=(8, 0))
        for label, color in (("FRÍO", "#60a5fa"), ("ÓPTIMO", "#67e8a4"), ("CALIENTE", "#fbbf24"), ("SOBRECALENTAMIENTO", "#fb7185")):
            ttk.Label(legend, text=f"● {label}", style="CardLabel.TLabel").pack(side="left", padx=12)

    def _tyre_colour(self, temperature: float) -> str:
        thresholds = TYRE_TEMP_THRESHOLDS.get(self._tyre_compound, TYRE_TEMP_THRESHOLDS["MEDIUM"])
        if temperature < thresholds["cold"]:
            return "#60a5fa"
        if temperature < thresholds["optimal"]:
            return "#67e8a4"
        if temperature < thresholds["hot"]:
            return "#fbbf24"
        return "#fb7185"

    def _draw_tyre_monitor(self) -> None:
        canvas = getattr(self, "tyre_canvas", None)
        if canvas is None:
            return
        canvas.delete("all")
        width = max(canvas.winfo_width(), 520)
        height = max(canvas.winfo_height(), 500)
        cx = width // 2
        canvas.create_polygon(cx - 58, 125, cx + 58, 125, cx + 76, 350, cx + 38, 405,
                              cx - 38, 405, cx - 76, 350, fill="#242936", outline="#4b5563", width=3)
        canvas.create_line(cx, 145, cx, 365, fill="#67e8a4", width=3)
        positions = ((cx - 100, 190, "FL"), (cx + 100, 190, "FR"),
                     (cx - 100, 330, "RL"), (cx + 100, 330, "RR"))
        for index, (x, y, label) in enumerate(positions):
            temperature = float(self._tyre_temperatures[index])
            color = self._tyre_colour(temperature)
            canvas.create_oval(x - 38, y - 62, x + 38, y + 62, fill=color, outline="#eef1f5", width=3)
            canvas.create_text(x, y - 14, text=label, fill="#101216", font=("Segoe UI", 10, "bold"))
            canvas.create_text(x, y + 10, text=f"{temperature:.0f}°C", fill="#101216", font=("Segoe UI", 14, "bold"))

    def _build_chart_row(self, parent: ttk.Frame, canvases: dict[str, tk.Canvas], toolbar: ttk.Frame) -> None:
        view = ChartViewport()
        drag_origin: tuple[int, float] | None = None

        def redraw() -> None:
            for chart in canvases.values():
                self._paint_canvas(chart)

        def reset(_event=None) -> None:
            nonlocal drag_origin
            drag_origin = None
            view.reset()
            redraw()

        def wheel(event: tk.Event) -> str:
            nonlocal drag_origin
            drag_origin = None
            width = max(1, event.widget.winfo_width() - PLOT_LEFT - PLOT_RIGHT)
            zoom_in = event.num == 4 or (event.num != 5 and event.delta > 0)
            view.zoom((event.x - PLOT_LEFT) / width, zoom_in)
            redraw()
            return "break"

        def press(event: tk.Event) -> None:
            nonlocal drag_origin
            drag_origin = event.x, view.start

        def drag(event: tk.Event) -> None:
            if drag_origin is None or view.span == 1.0:
                return
            x, start = drag_origin
            width = max(1, event.widget.winfo_width() - PLOT_LEFT - PLOT_RIGHT)
            view.move_to(start - (event.x - x) * view.span / width)
            redraw()

        def release(_event: tk.Event) -> None:
            nonlocal drag_origin
            drag_origin = None

        ttk.Button(toolbar, text="Reset Zoom", command=reset).pack(side="right")
        specs = (
            ("speed", "Speed (km/h)", "22d3ee", 360),
            ("steering", "Steering Angle (°)", "f59e0b", 45),
            ("throttle", "ACELERADOR", "67e8a4", 100),
            ("brake", "FRENO", "fb7185", 100),
            ("rpm", "RÉGIMEN", "60a5fa", 10000),
            ("gear", "MARCHA", "c084fc", 9),
        )
        for index, (key, label, color, maximum) in enumerate(specs):
            frame = ttk.Frame(parent, style="Card.TFrame", padding=12)
            frame.grid(row=0, column=index, sticky="nsew", padx=6, pady=6)
            ttk.Label(frame, text=label, style="CardLabel.TLabel").pack(anchor="w")
            canvas = tk.Canvas(frame, height=150, bg="#191c22", highlightthickness=0)
            canvas.pack(fill="both", expand=True, pady=(8, 0))
            canvas.chart_key = key; canvas.chart_color = f"#{color}"; canvas.chart_maximum = maximum
            canvas.viewport = view
            canvas.series = []
            canvas.bind("<Configure>", lambda event: self._paint_canvas(event.widget))
            canvas.bind("<MouseWheel>", wheel)
            canvas.bind("<Button-4>", wheel)
            canvas.bind("<Button-5>", wheel)
            canvas.bind("<ButtonPress-1>", press)
            canvas.bind("<B1-Motion>", drag)
            canvas.bind("<ButtonRelease-1>", release)
            canvas.bind("<Double-Button-1>", reset)
            canvases[key] = canvas

    def _refresh_laps(self) -> None:
        laps = self.lap_store.list_laps()
        self._lap_ids_seen = {int(lap["id"]) for lap in laps}
        values = [str(lap["id"]) for lap in laps]
        if hasattr(self, "live_lap"):
            self.live_lap["values"] = values
            self.live_lap.set(values[0] if values else "")
            self.analysis_lap["values"] = values
        if values:
            if self._selected_lap_id.get() not in values:
                self._selected_lap_id.set(values[0])
        for child in self.compare_panel.winfo_children(): child.destroy()
        for lap in laps:
            lap_id = int(lap["id"])
            if lap_id not in self._lap_checks: self._lap_checks[lap_id] = tk.BooleanVar(value=False)
            ttk.Checkbutton(self.compare_panel, text=str(lap["name"]), variable=self._lap_checks[lap_id], command=self._draw_analysis).pack(side="left", padx=8, pady=4)
        self._draw_analysis()

    def _refresh(self) -> None:
        try:
            telemetry = self.source.read()
            self._tyre_temperatures = telemetry.tyre_core_temperature
            self._tyre_compound = telemetry.tyre_compound.upper()
            self.tyre_compound_label.configure(text=f"COMPUESTO: {self._tyre_compound}")
            self._draw_tyre_monitor()
            self.track_map.update_telemetry(telemetry, simulated=isinstance(self.source, SimulatorSource))
            lap = (self.sessions.record_telemetry(telemetry) if self.sessions is not None
                   else self.lap_store.record_lap(telemetry))
            lap_id = int(lap["id"]) if lap is not None else telemetry.lap_number
            self._update_history(telemetry, lap_id)
            if (lap is not None and lap_id not in self._lap_ids_seen
                    and (self.sessions is None or self.sessions.viewed_session_id == self.sessions.active_session_id)):
                self._refresh_laps()
            self._vars["speed"].set(f"{telemetry.speed_kmh:.1f}"); self._vars["rpm"].set(f"{telemetry.rpm:,}".replace(",", ".")); self._vars["gear"].set(self._gear_label(telemetry.gear)); self._vars["fuel"].set(f"{telemetry.fuel:.1f}"); self._vars["throttle"].set(str(round(telemetry.throttle * 100))); self._vars["brake"].set(str(round(telemetry.brake * 100))); self._vars["latg"].set(f"{telemetry.lateral_g:.2f}"); self._vars["drs"].set("ACTIVO" if telemetry.drs else "—")
            self._bars["throttle"]["value"] = telemetry.throttle * 100; self._bars["brake"]["value"] = telemetry.brake * 100
            self.status.configure(text="● CONECTADO"); self.packet.set(f"Paquete: {telemetry.packet_id}")
            for canvas in self._canvases.values(): self._draw_canvas(canvas)
        except Exception as error:
            self.status.configure(text="● SIN DATOS"); self.packet.set(f"Error de lectura: {error}")
        self.after(100, self._refresh)

    def _update_history(self, telemetry: Telemetry, lap_id: int) -> None:
        position = max(0.0, min(1.0, telemetry.normalized_car_position))
        speed = self._history.get("speed")
        if lap_id != self._live_lap_id or (speed and position < speed[-1][0] - 0.5):
            self._history.clear()
            self._live_lap_id = lap_id
        for key, value in (
            ("speed", telemetry.speed_kmh), ("steering", math.degrees(telemetry.steering)),
            ("throttle", telemetry.throttle * 100), ("brake", telemetry.brake * 100),
            ("rpm", telemetry.rpm), ("gear", telemetry.gear),
        ):
            points = self._history.setdefault(key, [])
            if points and points[-1][0] == position:
                points[-1] = (position, value)
            else:
                points.append((position, value))

    def _draw_canvas(self, canvas: tk.Canvas) -> None:
        key = canvas.chart_key
        if canvas in self._analysis_canvases.values():
            canvas.series = self._analysis_series(key)
        else:
            values = sorted(self._history.get(key, []), key=lambda point: point[0])
            canvas.series = [("Actual", values, canvas.chart_color)] if values else []
        self._paint_canvas(canvas)

    def _paint_canvas(self, canvas: tk.Canvas) -> None:
        # Mouse gestures and resizes only need the latest plotted series.
        self._draw_chart(canvas, canvas.chart_key, canvas.chart_maximum, canvas.series)

    def _analysis_series(self, key: str) -> Series:
        lap_ids: list[int] = []
        if self._compare_mode.get():
            lap_ids = [lap_id for lap_id, variable in self._lap_checks.items() if variable.get()]
        else:
            try: lap_ids = [int(self._selected_lap_id.get())]
            except ValueError: lap_ids = []
        series: Series = []
        for index, lap_id in enumerate(lap_ids):
            lap = self.lap_store.get(lap_id)
            if lap is None: continue
            samples = lap.get("samples", [])
            if not isinstance(samples, list): continue
            points: list[tuple[float, float]] = []
            previous_position: float | None = None
            for sample in samples:
                if not isinstance(sample, dict): continue
                position = max(0.0, min(1.0, float(sample.get("normalized_car_position", 0.0))))
                if (key == "speed" and previous_position is not None
                        and position < previous_position - 0.5):
                    break
                if key == "speed": value = float(sample.get("speed_kmh", 0))
                elif key == "steering": value = math.degrees(float(sample.get("steering", 0)))
                elif key == "gear": value = float(sample.get("gear", 0))
                elif key == "throttle": value = float(sample["throttle"]) * 100
                elif key == "brake": value = float(sample["brake"]) * 100
                else: value = float(sample["rpm"])
                points.append((position, value))
                previous_position = position
            points.sort(key=lambda point: point[0])
            color = self.LAP_COLORS[index % len(self.LAP_COLORS)]
            series.append((str(lap["name"]), points, color))
        return series

    def _draw_analysis(self) -> None:
        for canvas in self._analysis_canvases.values(): self._draw_canvas(canvas)

    def _draw_chart(self, canvas: tk.Canvas, key: str, maximum: float, series: Series) -> None:
        canvas.delete("all")
        view = getattr(canvas, "viewport", ChartViewport())
        width = max(canvas.winfo_width(), 32); height = max(canvas.winfo_height(), 48)
        # Keep the vertical scale stable as the horizontal interval moves.
        if key in {"steering", "gear", "speed"}:
            values = (value for _, points, _ in series for _, value in points)
            if key == "steering":
                maximum = max(maximum, max(map(abs, values), default=0))
            elif key == "gear":
                maximum = max(maximum, math.ceil(max(values, default=0)))
            else:
                maximum = max(maximum, math.ceil(max(values, default=0) / 40) * 40)
        padding_x = PLOT_LEFT
        padding_y = 8; plot_width = width - padding_x - PLOT_RIGHT; plot_height = height - padding_y * 2
        if key == "speed" or view.span < 1:
            plot_height -= 16
            digits = 0 if view.span == 1 else (2 if view.span < 0.1 else 1)
            for fraction, anchor in ((0, "w"), (0.5, "center"), (1, "e")):
                if fraction == 0.5 and view.span < 1 and plot_width < 140:
                    continue
                position = view.start + view.span * fraction
                canvas.create_text(padding_x + plot_width * fraction, height - 8,
                                   text=f"{position:.{digits}%}", anchor=anchor, fill="#9ca6b7", font=("Segoe UI", 7))
        if key == "steering":
            for value in (-maximum, -maximum / 2, 0.0, maximum / 2, maximum):
                y = padding_y + plot_height * (1 - (value + maximum) / (2 * maximum))
                canvas.create_line(padding_x, y, width - 8, y,
                                   fill="#667085" if value == 0 else "#2c313b", width=1)
            canvas.create_text(2, padding_y + plot_height / 2, text="0°", anchor="w",
                               fill="#9ca6b7", font=("Segoe UI", 7))
        elif key == "gear":
            label_step = math.ceil(12 * maximum / plot_height)
            for gear in range(int(maximum) + 1):
                y = padding_y + plot_height * (1 - gear / maximum)
                canvas.create_line(padding_x, y, width - 8, y, fill="#2c313b", width=1)
                if gear % label_step == 0:
                    canvas.create_text(2, y, text=self._gear_label(gear), anchor="w",
                                       fill="#9ca6b7", font=("Segoe UI", 7))
        else:
            for fraction in (0.0, 0.25, 0.5, 0.75, 1.0):
                y = padding_y + plot_height * fraction
                canvas.create_line(padding_x, y, width - 8, y, fill="#2c313b", width=1)
                if key == "speed" and (plot_height >= 48 or fraction in (0, 0.5, 1)):
                    canvas.create_text(2, y, text=f"{maximum * (1 - fraction):.0f}", anchor="w",
                                       fill="#9ca6b7", font=("Segoe UI", 7))
        for index, (name, values, color) in enumerate(series):
            values = view.visible_points(values, stepped=key == "gear")
            if len(values) >= 2:
                points: list[float] = []
                previous_y: float | None = None
                for position, measured in values:
                    x = padding_x + (position - view.start) / view.span * plot_width
                    normalized = (
                        (measured + maximum) / (2 * maximum)
                        if key == "steering" else measured / maximum
                    )
                    normalized = max(0.0, min(1.0, normalized))
                    y = padding_y + plot_height * (1 - normalized)
                    if key == "gear" and previous_y is not None:
                        points.extend((x, previous_y))
                    points.extend((x, y))
                    previous_y = y
                canvas.create_line(*points, fill=color, width=2,
                                   smooth=key not in {"gear", "speed"})
            canvas.create_text(padding_x + 4, 10 + index * 14, text=name, anchor="nw", fill=color, font=("Segoe UI", 8, "bold"))

    @staticmethod
    def _gear_label(gear: int) -> str:
        if gear == 0:
            return "R"
        if gear == 1:
            return "N"
        return str(gear - 1) if gear > 1 else str(gear)

    def _toggle_compare(self) -> None:
        self._compare_mode.set(not self._compare_mode.get())
        if self._compare_mode.get():
            selected = [lap_id for lap_id, variable in self._lap_checks.items() if variable.get()]
            if not selected:
                for lap_id in list(self._lap_checks)[:2]:
                    self._lap_checks[lap_id].set(True)
            self.compare_panel.pack(fill="x", pady=(0, 8))
        else:
            self.compare_panel.pack_forget()
        self._draw_analysis()


def run_desktop(source: TelemetrySource, lap_store: LapStore,
                sessions: SessionManager | None = None) -> None:
    TelemetryApp(source, lap_store, sessions).mainloop()

