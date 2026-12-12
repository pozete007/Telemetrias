from __future__ import annotations

import tkinter as tk
from collections import deque
from tkinter import ttk

from .source import TelemetrySource
from .laps import LapStore


class TelemetryApp(tk.Tk):
    """Native Windows desktop application for live AC telemetry."""

    LAP_COLORS = ("#67e8a4", "#60a5fa", "#fb7185", "#fbbf24", "#c084fc", "#22d3ee")

    def __init__(self, source: TelemetrySource, lap_store: LapStore) -> None:
        super().__init__()
        self.source = source
        self.lap_store = lap_store
        self.lap_store.ensure_active()
        self.title("AC Telemetry")
        self.geometry("1080x760")
        self.minsize(900, 620)
        self.configure(bg="#101216")
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self._vars: dict[str, tk.StringVar] = {}
        self._bars: dict[str, ttk.Progressbar] = {}
        self._history: dict[str, deque[float]] = {
            "throttle": deque(maxlen=300), "brake": deque(maxlen=300), "rpm": deque(maxlen=300)
        }
        self._canvases: dict[str, tk.Canvas] = {}
        self._analysis_canvases: dict[str, tk.Canvas] = {}
        self._selected_lap_id = tk.StringVar(value="")
        self._compare_mode = tk.BooleanVar(value=False)
        self._lap_checks: dict[int, tk.BooleanVar] = {}
        self._build_ui()
        self._refresh_laps()
        self.after(100, self._refresh)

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
        ttk.Label(header, text="AC Telemetry", style="Title.TLabel").pack(side="left")
        self.status = ttk.Label(header, text="● CONECTADO", style="Green.TLabel")
        self.status.pack(side="right")

        notebook = ttk.Notebook(root)
        notebook.pack(fill="both", expand=True)
        live_tab = ttk.Frame(notebook, style="App.TFrame")
        analysis_tab = ttk.Frame(notebook, style="App.TFrame")
        notebook.add(live_tab, text="  EN VIVO  ")
        notebook.add(analysis_tab, text="  ANÁLISIS  ")
        self._build_live(live_tab)
        self._build_analysis(analysis_tab)

    def _build_live(self, parent: ttk.Frame) -> None:
        cards_frame = ttk.Frame(parent, style="App.TFrame")
        cards_frame.pack(fill="both", expand=True, pady=(12, 0))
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
        self.live_lap = ttk.Combobox(footer, textvariable=self._selected_lap_id, state="readonly", width=22)
        self.live_lap.pack(side="left")
        ttk.Button(footer, text="Nueva vuelta", command=self._start_lap).pack(side="left", padx=(8, 0))
        ttk.Button(footer, text="Finalizar vuelta", command=self._finish_lap).pack(side="left", padx=(6, 0))

        history = ttk.Frame(parent, style="App.TFrame")
        history.pack(fill="both", expand=True, pady=(10, 0))
        for index in range(3): history.columnconfigure(index, weight=1)
        self._build_chart_row(history, self._canvases, bind=False)

    def _build_analysis(self, parent: ttk.Frame) -> None:
        toolbar = ttk.Frame(parent, style="App.TFrame")
        toolbar.pack(fill="x", pady=(12, 8))
        ttk.Label(toolbar, text="Vuelta:", style="Muted.TLabel").pack(side="left")
        self.analysis_lap = ttk.Combobox(toolbar, textvariable=self._selected_lap_id, state="readonly", width=22)
        self.analysis_lap.pack(side="left", padx=(6, 10))
        ttk.Button(toolbar, text="Compare", command=self._toggle_compare).pack(side="left")

        self.compare_panel = ttk.Frame(parent, style="Card.TFrame", padding=8)
        self.compare_panel.pack(fill="x", pady=(0, 8))
        self.compare_panel.pack_forget()

        charts = ttk.Frame(parent, style="App.TFrame")
        charts.pack(fill="both", expand=True)
        for index in range(3): charts.columnconfigure(index, weight=1)
        self._build_chart_row(charts, self._analysis_canvases, bind=True)

    def _build_chart_row(self, parent: ttk.Frame, canvases: dict[str, tk.Canvas], bind: bool) -> None:
        specs = (("throttle", "ACELERADOR", "67e8a4", 100), ("brake", "FRENO", "fb7185", 100), ("rpm", "RÉGIMEN", "60a5fa", 10000))
        for index, (key, label, color, maximum) in enumerate(specs):
            frame = ttk.Frame(parent, style="Card.TFrame", padding=12)
            frame.grid(row=0, column=index, sticky="nsew", padx=6, pady=6)
            ttk.Label(frame, text=label, style="CardLabel.TLabel").pack(anchor="w")
            canvas = tk.Canvas(frame, height=150, bg="#191c22", highlightthickness=0)
            canvas.pack(fill="both", expand=True, pady=(8, 0))
            canvas.chart_key = key; canvas.chart_color = f"#{color}"; canvas.chart_maximum = maximum
            canvas.bind("<Configure>", lambda _event, c=canvas: self._draw_canvas(c))
            canvases[key] = canvas

    def _start_lap(self) -> None:
        lap = self.lap_store.start_lap()
        self._selected_lap_id.set(str(lap["id"]))
        self._refresh_laps()

    def _finish_lap(self) -> None:
        try: lap_id = int(self._selected_lap_id.get())
        except ValueError: return
        lap = self.lap_store.finish_lap(lap_id)
        if lap is not None:
            self.lap_store.start_lap()
        self._refresh_laps()

    def _toggle_compare(self) -> None:
        self._compare_mode.set(not self._compare_mode.get())
        if self._compare_mode.get():
            self.compare_panel.pack(fill="x", pady=(0, 8))
        else:
            self.compare_panel.pack_forget()
        self._refresh_laps()

    def _refresh_laps(self) -> None:
        laps = self.lap_store.list_laps()
        values = [str(lap["id"]) for lap in laps]
        if hasattr(self, "live_lap"):
            self.live_lap["values"] = values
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
            self.lap_store.record(telemetry)
            self._vars["speed"].set(f"{telemetry.speed_kmh:.1f}"); self._vars["rpm"].set(f"{telemetry.rpm:,}".replace(",", ".")); self._vars["gear"].set(str(telemetry.gear)); self._vars["fuel"].set(f"{telemetry.fuel:.1f}"); self._vars["throttle"].set(str(round(telemetry.throttle * 100))); self._vars["brake"].set(str(round(telemetry.brake * 100))); self._vars["latg"].set(f"{telemetry.lateral_g:.2f}"); self._vars["drs"].set("ACTIVO" if telemetry.drs else "—")
            self._bars["throttle"]["value"] = telemetry.throttle * 100; self._bars["brake"]["value"] = telemetry.brake * 100
            self.status.configure(text="● CONECTADO"); self.packet.set(f"Paquete: {telemetry.packet_id}")
            self._history["throttle"].append(telemetry.throttle * 100); self._history["brake"].append(telemetry.brake * 100); self._history["rpm"].append(float(telemetry.rpm))
            for canvas in self._canvases.values(): self._draw_canvas(canvas)
        except Exception as error:
            self.status.configure(text="● SIN DATOS"); self.packet.set(f"Error de lectura: {error}")
        self.after(100, self._refresh)

    def _draw_canvas(self, canvas: tk.Canvas) -> None:
        key = canvas.chart_key; maximum = canvas.chart_maximum
        if canvas in self._analysis_canvases.values():
            series = self._analysis_series(key)
        else:
            values = list(self._history[key])
            series = [("Actual", values, canvas.chart_color)] if values else []
        self._draw_chart(canvas, key, maximum, series)

    def _analysis_series(self, key: str) -> list[tuple[str, list[float], str]]:
        lap_ids: list[int] = []
        if self._compare_mode.get():
            lap_ids = [lap_id for lap_id, variable in self._lap_checks.items() if variable.get()]
        else:
            try: lap_ids = [int(self._selected_lap_id.get())]
            except ValueError: lap_ids = []
        series: list[tuple[str, list[float], str]] = []
        for index, lap_id in enumerate(lap_ids):
            lap = self.lap_store.get(lap_id)
            if lap is None: continue
            samples = lap.get("samples", [])
            if not isinstance(samples, list): continue
            values = []
            for sample in samples:
                if not isinstance(sample, dict): continue
                if key == "throttle": values.append(float(sample["throttle"]) * 100)
                elif key == "brake": values.append(float(sample["brake"]) * 100)
                else: values.append(float(sample["rpm"]))
            color = self.LAP_COLORS[index % len(self.LAP_COLORS)]
            series.append((str(lap["name"]), values, color))
        return series

    def _draw_analysis(self) -> None:
        for canvas in self._analysis_canvases.values(): self._draw_canvas(canvas)

    def _draw_chart(self, canvas: tk.Canvas, key: str, maximum: float, series: list[tuple[str, list[float], str]]) -> None:
        canvas.delete("all")
        width = max(canvas.winfo_width(), 220); height = max(canvas.winfo_height(), 120)
        padding_x = 8; padding_y = 8; plot_width = width - padding_x * 2; plot_height = height - padding_y * 2
        for fraction in (0.0, 0.25, 0.5, 0.75, 1.0):
            y = padding_y + plot_height * fraction
            canvas.create_line(padding_x, y, width - padding_x, y, fill="#2c313b", width=1)
        for index, (name, values, color) in enumerate(series):
            if len(values) >= 2:
                points: list[float] = []
                for value_index, value in enumerate(values):
                    x = padding_x + (value_index / max(1, len(values) - 1)) * plot_width
                    normalized = max(0.0, min(1.0, value / maximum))
                    y = padding_y + plot_height * (1 - normalized)
                    points.extend((x, y))
                canvas.create_line(*points, fill=color, width=2, smooth=True)
            canvas.create_text(padding_x + 4, 10 + index * 14, text=name, anchor="nw", fill=color, font=("Segoe UI", 8, "bold"))


def run_desktop(source: TelemetrySource, lap_store: LapStore) -> None:
    TelemetryApp(source, lap_store).mainloop()

