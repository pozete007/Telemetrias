from __future__ import annotations

import math
import tkinter as tk
import xml.etree.ElementTree as ET
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from operator import itemgetter
from pathlib import Path
from tkinter import font as tkfont, simpledialog, ttk

from PIL import Image, ImageDraw, ImageTk

from .capture import TelemetryCapture
from .source import SimulatorSource, Telemetry, TelemetrySource, TYRE_TEMP_THRESHOLDS, live_timing
from .laps import LapStore, lap_color
from .sessions import SessionManager, SessionState
from .standings import DASH, TIME_COLORS
from .track_map import TrackMapView


BG, HEADER, CARD, EDGE = "#0b0e13", "#10141b", "#151a23", "#29313e"
TEXT, MUTED, ACCENT, FASTEST = "#f3f6fb", "#a3afbf", "#ff4759", "#c196ff"
CHANNELS = {
    "speed": ("Velocidad", "km/h", "#22d3ee", 360),
    "steering": ("Volante", "°", "#ff9f43", 45),
    "throttle": ("Acelerador", "%", "#45e596", 100),
    "brake": ("Freno", "%", "#ff5265", 100),
    "rpm": ("Régimen", "rpm", "#60a5fa", 10000),
    "gear": ("Marcha", "", "#bc8aff", 9),
}
PLOT_LEFT, PLOT_RIGHT = 48, 9
Point = tuple[float, float]
Series = list[tuple[str, list[Point], str]]
TYRE_STATES = (("Frío", "#60a5fa"), ("Óptimo", "#45e596"), ("Caliente", "#ffcd47"),
               ("Sobrecalentamiento", "#ff5265"))
TYRE_POSITIONS = (("FL", 89, 145), ("FR", 461, 145), ("RL", 89, 453), ("RR", 461, 453))


@lru_cache(maxsize=1)
def _car_shapes():
    """The shared SVG uses only filled polygons and stroked polylines on one side."""
    root = ET.parse(Path(__file__).with_name("tyre-car.svg"))
    side = root.find(".//*[@id='side']")
    if side is None:
        raise ValueError("Falta la silueta del coche en tyre-car.svg")
    shapes = []
    for shape in side:
        points = [tuple(map(int, point.split(","))) for point in shape.attrib["points"].split()]
        shapes.append((points, shape.get("fill"), shape.get("stroke"), int(shape.get("stroke-width", 0))))
    return shapes


@lru_cache(maxsize=2)
def _car_overlay(height: int) -> Image.Image:
    # Render the two mirrored halves at double resolution for smooth edges.
    width = round(height * 550 / 600)
    scale = height / 300
    image = Image.new("RGBA", (width * 2, height * 2))
    draw = ImageDraw.Draw(image)
    for outline, fill, stroke, weight in _car_shapes():
        for direction in (-1, 1):
            points = [(width + direction * round(x * scale), round(y * scale)) for x, y in outline]
            if fill:
                draw.polygon(points, fill=fill)
            else:
                draw.line(points, fill=stroke, width=max(1, round(weight * scale)), joint="curve")
    return image.resize((width, height), Image.Resampling.LANCZOS)


def _best_lap(laps: list[dict]) -> dict | None:
    timed = [lap for lap in laps if lap["completed"] and lap["time"] != "--:--.---"]
    return min(timed, key=lambda lap: (lap.get("time_source") == "elapsed",
                                       len(lap["time"]), lap["time"], lap["id"]), default=None)


def _display_time(lap: dict) -> str:
    return ("≈" if lap.get("time_source") == "elapsed" else "") + lap["time"]


def _icon(name: str, color: str, size: int = 18) -> ImageTk.PhotoImage:
    """Draw small, antialiased controls once, outside the telemetry refresh."""
    image = Image.new("RGBA", (80, 80))
    draw = ImageDraw.Draw(image)
    if name == "live":
        draw.line((2, 42, 18, 42, 30, 12, 47, 68, 59, 30, 66, 42, 78, 42), color, 7, "curve")
    elif name == "standings":
        draw.ellipse((10, 15, 70, 75), outline=color, width=7)
        draw.line((30, 4, 50, 4), color, 7)
        draw.line((40, 4, 40, 15), color, 7)
        draw.line((40, 44, 54, 30), color, 7)
    elif name == "analysis":
        for x, y in ((9, 44), (34, 10), (59, 27)):
            draw.rounded_rectangle((x, y, x + 12, 70), 3, color)
    elif name == "tyre":
        for radius in (34, 20, 5):
            draw.ellipse((40 - radius, 40 - radius, 40 + radius, 40 + radius), outline=color, width=6)
    elif name == "map":
        draw.line((8, 24, 21, 10, 70, 10, 73, 21, 46, 40, 35, 67, 17, 69, 8, 24),
                  color, 7, "curve")
    elif name == "reset":
        for x, y, dx, dy in ((10, 10, 20, 20), (70, 10, -20, 20),
                             (10, 70, 20, -20), (70, 70, -20, -20)):
            draw.line((x + dx, y, x, y, x, y + dy), color, 7)
    else:
        checked = name == "checked"
        draw.rounded_rectangle((5, 5, 75, 75), 15, fill=color if checked else None,
                               outline=color if checked else "#647187", width=5)
        if checked:
            draw.line((21, 40, 35, 54, 60, 26), BG, 8, "curve")
    return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS))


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


class Trace(list[Point]):
    """Full precision sorted samples and one disposable screen projection."""

    def __init__(self):
        super().__init__()
        self.peak = 0.0
        self.projection = None
        self.revision = 0

    def add(self, position: float, value: float) -> None:
        self.peak = max(self.peak, abs(value))
        if self and position < self[-1][0]:
            self.insert(bisect_right(self, position, key=itemgetter(0)), (position, value))
            self.projection = None
            self.revision += 1
        else:
            self.append((position, value))

    def project(self, view: ChartViewport, width: int, stepped: bool) -> tuple[list[Point], int]:
        """Return points and length of the unchanged prefix since the last paint."""
        key = (view.start, view.span, width)
        if view.span != 1:
            visible = view.visible_points(self, stepped)
            self.projection = None
            if view.span <= .01 or len(visible) <= max(128, 2 * width):
                return visible, 0
            return _envelope(visible, view, width, stepped, [], 0)[0], 0
        if len(self) <= max(128, 2 * width):
            self.projection = None
            return self, len(self)
        # Revisit the final pixel when a new batch extends the same column.
        if self.projection and self.projection[0] == key:
            _, points, start, unchanged = self.projection
            del points[unchanged:]
        else:
            points, start, unchanged = [], 0, 0
        points, last, keep = _envelope(self, view, width, stepped, points, start)
        self.projection = key, points, last, keep
        return points, unchanged


def _envelope(values, view, width, stepped, points, start):
    """Keep first, min, max and last in source order. Never average pedal peaks."""
    if stepped:
        # A horizontal run needs only its first point. The renderer draws
        # the previous gear up to the exact distance of the next change.
        for i in range(start, len(values) - 1):
            if not i or values[i][1] != values[i-1][1]:
                points.append(values[i])
        points.append(values[-1])
        return points, len(values) - 1, len(points) - 1
    scale = width / view.span
    length = len(values)
    while start < length:
        keep = len(points)
        column = int((values[start][0] - view.start) * scale)
        low = high = start
        end = start + 1
        while end < length and int((values[end][0] - view.start) * scale) == column:
            value = values[end][1]
            if value < values[low][1]:
                low = end
            if value > values[high][1]:
                high = end
            end += 1
        points.append(values[start])
        if high < low:
            low, high = high, low
        if start < low < end - 1:
            points.append(values[low])
        if start < high < end - 1:
            points.append(values[high])
        if end > start + 1:
            points.append(values[end - 1])
        if end == length:
            return points, start, keep
        start = end


class _StandingsView(ttk.Frame):
    """Scrollable live grid with a fixed heading and individually coloured splits."""

    def __init__(self, parent):
        super().__init__(parent)
        self.board = None
        self._layout = None
        self._cells = {}
        self._driver_font = tkfont.Font(family="Segoe UI", size=-14, weight="bold")
        self._body = tkfont.Font(family="Segoe UI", size=-13)
        self.heading = ttk.Label(self, text="Esperando datos de sesión", style="Title.TLabel")
        self.heading.pack(anchor="w", padx=5, pady=(4, 12))
        legend = ttk.Frame(self)
        legend.pack(side="bottom", anchor="w", pady=9)
        for tone, text in (("fastest", "Mejor de sesión"), ("personal", "Mejor personal"),
                           ("slower", "Sin mejora"), ("missing", "Sin datos")):
            tk.Label(legend, text="●  " + text, fg=TIME_COLORS[tone], bg=BG,
                     font=("Segoe UI", -13)).pack(side="left", padx=(5, 16))

        panel = ttk.Frame(self, style="Card.TFrame", padding=5)
        panel.pack(fill="both", expand=True, padx=4)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        self.head = tk.Canvas(panel, width=1, height=36, bg=CARD, highlightthickness=0)
        self.body = tk.Canvas(panel, width=1, height=1, bg=CARD, highlightthickness=0)
        self.head.grid(row=0, column=0, sticky="ew")
        self.body.grid(row=1, column=0, sticky="nsew")
        self.horizontal = ttk.Scrollbar(panel, orient="horizontal", command=self.body.xview)
        self.vertical = ttk.Scrollbar(panel, orient="vertical", command=self.body.yview)
        self.horizontal.grid(row=2, column=0, sticky="ew")
        self.vertical.grid(row=1, column=1, sticky="ns")

        def scroll_x(start, end):
            self.horizontal.set(start, end)
            self.head.xview_moveto(start)

        self.body.configure(xscrollcommand=scroll_x, yscrollcommand=self.vertical.set)
        self.body.bind("<MouseWheel>", lambda e: self.body.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.body.bind("<Shift-MouseWheel>", lambda e: self.body.xview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.body.bind("<Configure>", lambda _: self._draw())

    def display(self, board):
        if self.board != board:
            self.board = board
            self._draw()

    def _draw(self):
        board = self.board
        if not board:
            self._layout = None
            self._cells.clear()
            self.head.delete("all")
            self.body.delete("all")
            self.heading.configure(text="Esperando datos de sesión")
            self.horizontal.grid_remove()
            self.vertical.grid_remove()
            return
        if self.heading["text"] != board["title"]:
            self.heading.configure(text=board["title"])
        available = self.body.winfo_width()
        layout = (available, self.body.winfo_height(), board["columns"], len(board["rows"]))
        rebuild = self._layout != layout
        if rebuild:
            self._layout = layout
            self.head.delete("all")
            self.body.delete("all")
            self._cells.clear()
            self._row_styles = {}
        widths = [46, 145, 148, 129, 51, 65] + [74] * board["sectors"] + [91, 91, 72, 72, 90]
        extra = max(0, available - sum(widths))
        for i in (1, 2, 3):
            widths[i] += extra // 3
        width = max(sum(widths), available)
        height = len(board["rows"]) * 44
        if rebuild:
            self.head.configure(scrollregion=(0, 0, width, 36))
            self.body.configure(scrollregion=(0, 0, width, height))
            if width > available:
                self.horizontal.grid()
            else:
                self.horizontal.grid_remove()
            if height > self.body.winfo_height():
                self.vertical.grid()
            else:
                self.vertical.grid_remove()
        centers = []
        x = 0
        for i, (label, size) in enumerate(zip(board["columns"], widths)):
            centers.append(x + size // 2)
            left = i in (1, 2, 3)
            if rebuild:
                self.head.create_text(x + 7 if left else centers[i], 17, text=label, fill=MUTED,
                                      anchor="w" if left else "center", font=("Segoe UI", -11, "bold"))
            x += size

        for index, row in enumerate(board["rows"]):
            style = row["player"], row["tyre"]
            tag = f"driver{index}"
            new_row = self._row_styles.get(index) != style
            if new_row:
                self._row_styles[index] = style
                if not rebuild:
                    self.body.delete(tag)
                    for column in range(-3, len(widths)):
                        self._cells.pop((index, column), None)
            y = index * 44 + 22
            bg = "#30202b" if row["player"] else (HEADER if index % 2 else CARD)
            if new_row:
                self.body.create_rectangle(0, y - 22, width, y + 22, fill=bg, outline="", tags=tag)
            if new_row and row["player"]:
                self.body.create_rectangle(0, y - 22, 4, y + 22, fill=ACCENT, outline="", tags=tag)

            def cell(column, text, color=TEXT, font=("Consolas", -14, "bold"), inset=None):
                if text is None or text == DASH:
                    text, color = DASH, TIME_COLORS["missing"]
                cached = self._cells.get((index, column))
                original = text
                if cached and cached[1:] == (text, color):
                    return
                cx = centers[column]
                if inset is not None:
                    cx += inset - widths[column] // 2
                    if font.measure(text) > widths[column] - inset - 6:
                        while text and font.measure(text + "…") > widths[column] - inset - 6:
                            text = text[:-1]
                        text += "…"
                if cached:
                    item = cached[0]
                    self.body.itemconfigure(item, text=text, fill=color)
                else:
                    item = self.body.create_text(cx, y, text=text, fill=color, font=font, tags=tag,
                                                 anchor="center" if inset is None else "w")
                self._cells[index, column] = item, original, color

            cell(0, row["position"], ACCENT if row["player"] else TEXT, ("Consolas", -17, "bold"))
            cell(1, row["driver"], TEXT, self._driver_font, 7)
            cell(2, row["car"], MUTED, self._body, 7)
            tyre = row["tyre"]
            if tyre["code"] and len(tyre["code"]) <= 3:
                cx = centers[3] - widths[3] // 2 + 19
                if new_row:
                    self.body.create_oval(cx - 12, y - 12, cx + 12, y + 12, width=2, tags=tag,
                                          outline=tyre["color"], fill=BG)
                    self.body.create_text(cx, y, text=tyre["code"], fill=tyre["color"], tags=tag,
                                          font=("Consolas", -14 if len(tyre["code"]) == 1 else -11, "bold"))
                cell(3, tyre["label"], TEXT, self._body, 39)
            else:
                cell(3, tyre["label"], MUTED, self._body, 7)
            cell(4, row["age"])
            cell(5, row["laps"])
            for i, value in enumerate(row["times"], 6):
                cell(i, value["text"], TIME_COLORS[value["tone"]])
            cell(-3, row["gap"])
            cell(-2, row["interval"], MUTED)
            color = {"En pista": "#45e596", "Boxes": "#ffdb54", "Retirado": MUTED}.get(row["state"], MUTED)
            cell(-1, row["state"], color, self._body)


class TelemetryApp(tk.Tk):
    """Native Windows desktop application for live AC telemetry."""

    def __init__(self, source: TelemetrySource, lap_store: LapStore, sessions: SessionManager | None = None) -> None:
        super().__init__()
        self.source = source
        self.lap_store = lap_store
        self.sessions = sessions
        if self.sessions is None:
            self.lap_store.ensure_active()
        self.title("AC Telemetry")
        self.geometry(f"{min(1360, self.winfo_screenwidth()-60)}x{min(840, self.winfo_screenheight()-90)}")
        self.minsize(900, 620)
        self.configure(bg=BG)
        self.protocol("WM_DELETE_WINDOW", self._request_close)
        self._closing = False
        self._vars: dict[str, tk.StringVar] = {}
        self._bars: dict[str, ttk.Progressbar] = {}
        self._history: dict[str, Trace] = {}
        self._comparison = {}
        self._comparison_store = None
        self._preparing = False
        self._jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sessions")
        self._live_lap_id: int | None = None
        self._canvases: dict[str, tk.Canvas] = {}
        self._analysis_canvases: dict[str, tk.Canvas] = {}
        self._lap_checks: dict[int, tk.BooleanVar] = {}
        self._lap_rows: dict[int, tk.Checkbutton] = {}
        self._tyre_temperatures = (0.0, 0.0, 0.0, 0.0)
        self._tyre_compound = "MEDIUM"
        self._build_ui()
        self._build_session_menu()
        self._refresh_laps()
        self.capture = TelemetryCapture(source, lap_store, sessions)
        self.capture.start()
        self.after(100, self._refresh)
        self.after(1000, self._refresh_analysis)

    def _request_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self.status.configure(text="● GUARDANDO", fg=MUTED)
        self._background(self.capture.stop, lambda _: self.destroy(), closing=True)

    def _background(self, operation, complete, *, closing=False) -> None:
        """Only dispatch the result to Tk from its event loop."""
        if self._closing and not closing:
            return
        future = self._jobs.submit(operation)

        def poll():
            if not future.done():
                self.after(25, poll)
                return
            try:
                result = future.result()
            except Exception as exc:
                self.packet.set(f"Error de sesión: {exc}")
                if closing:
                    self._closing = False
                    self.status.configure(text="● ERROR DE GRABACIÓN", fg=ACCENT)
                return
            complete(result)

        self.after(1, poll)

    def destroy(self) -> None:
        close_source = getattr(self.source, "close", None)
        try:
            self._jobs.shutdown(wait=True, cancel_futures=False)
            if not self._closing:
                self.capture.stop()
            if callable(close_source):
                close_source()
        finally:
            super().destroy()

    def _build_session_menu(self) -> None:
        if self.sessions is not None:
            self._recording_id = self.sessions.active_session_id
            if hasattr(self, "session_label"):
                self.session_name.set(self._current_session_name())
                self._background(self.sessions.list_sessions, self._set_recent)
                return
            self.session_name = tk.StringVar(value=self._current_session_name())
            self.session_label = tk.Menubutton(self.header, textvariable=self.session_name, width=17,
                                                bg=CARD, fg=TEXT, activebackground=EDGE, activeforeground=TEXT,
                                                font=("Segoe UI", 9), padx=10, pady=6, indicatoron=True,
                                                bd=0, cursor="hand2", relief="flat", takefocus=True)
            self.session_label.pack(side="right", padx=(6, 14))
            sessions_menu = tk.Menu(self.session_label, tearoff=False)
            self.session_label.configure(menu=sessions_menu)
            sessions_menu.add_command(label="Nueva sesión", command=self._new_session)
            sessions_menu.add_command(label="Abrir sesión...", command=self._open_session_dialog)
            sessions_menu.add_separator()
            recent_menu = tk.Menu(sessions_menu, tearoff=False)
            sessions_menu.add_cascade(label="Recientes", menu=recent_menu)
            self._recent = recent_menu
            self._background(self.sessions.list_sessions, self._set_recent)
            sessions_menu.add_command(label="Renombrar sesión...", command=self._rename_session)
            sessions_menu.add_command(label="Cerrar sesión activa", command=self._close_active_session)

    def _set_recent(self, sessions):
        self._recent.delete(0, "end")
        for session in sessions:
            self._recent.add_command(label=session["name"], command=lambda sid=session["id"]: self._open_session(sid))

    def _current_session_name(self) -> str:
        if self.sessions is None:
            return "Sesión local"
        session_id = self.sessions.viewed_session_id
        if session_id is None:
            return "Sin sesión seleccionada"
        metadata = self.sessions.viewed_lap_store.metadata
        if metadata is None:
            return "Sesión desconocida"
        suffix = " [grabación]" if session_id == self.sessions.active_session_id else " [histórica]"
        return str(metadata["name"]) + suffix

    def _new_session(self) -> None:
        name = simpledialog.askstring("Nueva sesión", "Nombre:", parent=self)
        if name is None:
            return
        self._background(lambda: self.sessions.create_session(name.strip() or "Sesión nueva"), self._apply_session)

    def _open_session(self, session_id: str) -> None:
        self._background(lambda: self.sessions.open_session(session_id), self._apply_session)

    def _apply_session(self, result=None) -> None:
        if self._closing:
            return
        if self._recording_id != self.sessions.active_session_id and self.sessions.active_session_id:
            self._live_lap_id = None
            self._history.clear()
        if self.lap_store is not self.sessions.viewed_lap_store:
            self.lap_store = self.sessions.viewed_lap_store
            self._lap_checks.clear()
            self._comparison.clear()
            self._comparison_store = None
            for canvas in self._analysis_canvases.values():
                canvas.series = []
                canvas.grid_key = None
                canvas.traces = {}
        self._build_session_menu()
        self._refresh_laps()

    def _open_session_dialog(self) -> None:
        self._background(self.sessions.list_sessions, self._show_sessions)

    def _show_sessions(self, sessions) -> None:
        if not sessions:
            return
        dialog = tk.Toplevel(self)
        dialog.title("Abrir sesión")
        dialog.configure(bg=BG)
        dialog.transient(self)
        dialog.grab_set()
        listbox = tk.Listbox(dialog, width=60, bg=CARD, fg=TEXT, font=("Segoe UI", 10),
                             selectbackground="#324057", selectforeground=TEXT, bd=0,
                             highlightthickness=1, highlightbackground=EDGE)
        listbox.pack(fill="both", expand=True, padx=12, pady=12)
        for session in sessions:
            listbox.insert("end", f"{session['name']} | {session['created_at']}")
        listbox.selection_set(0)

        def open_selected() -> None:
            selection = listbox.curselection()
            if selection:
                self._open_session(str(sessions[selection[0]]["id"]))
            dialog.destroy()

        ttk.Button(dialog, text="Abrir", command=open_selected).pack(pady=(0, 12))

    def _rename_session(self) -> None:
        if self.sessions is None or self.sessions.viewed_session_id is None:
            return
        session_id = self.sessions.viewed_session_id
        current = self.sessions.viewed_lap_store.metadata
        if current is None:
            return
        name = simpledialog.askstring("Renombrar sesión", "Nombre:", initialvalue=str(current["name"]), parent=self)
        if name is not None:
            self._background(lambda: self.sessions.rename_session(session_id, name.strip() or str(current["name"])),
                             self._apply_session)

    def _close_active_session(self) -> None:
        if self.sessions is not None:
            self._background(self.sessions.close_active_session, self._apply_session)

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background=BG, foreground=TEXT, borderwidth=0)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("TFrame", background=BG)
        style.configure("Muted.TLabel", foreground=MUTED, font=("Segoe UI", 9))
        style.configure("CardLabel.TLabel", background=CARD, foreground=MUTED, font=("Segoe UI", 8, "bold"))
        style.configure("Title.TLabel", font=("Segoe UI", 14, "bold"))
        style.configure("TButton", background=CARD, padding=(10, 6), font=("Segoe UI", 9), borderwidth=1,
                        bordercolor=EDGE, lightcolor=CARD, darkcolor=CARD)
        style.map("TButton", background=[("active", EDGE)])
        style.configure("Vertical.TScrollbar", troughcolor=CARD, background=EDGE, arrowcolor=MUTED,
                        bordercolor=CARD, lightcolor=EDGE, darkcolor=EDGE, arrowsize=11)
        style.map("Vertical.TScrollbar", background=[("active", "#465369")])
        # Tk tiles the centre of a nine-slice image. Keep the centre large so a
        # resize doesn't issue thousands of tiny drawing operations per card.
        tile = Image.new("RGB", (480, 288), BG)
        ImageDraw.Draw(tile).rounded_rectangle((0, 0, 479, 287), 24, fill=CARD, outline=EDGE, width=3)
        self._card_image = ImageTk.PhotoImage(tile.resize((160, 96), Image.Resampling.LANCZOS))
        style.element_create("Card.border", "image", self._card_image, border=10, sticky="nsew")
        style.layout("Card.TFrame", [("Card.border", {"sticky": "nsew", "children": [
            ("Frame.padding", {"sticky": "nsew"})]})])
        style.configure("Card.TFrame", background=CARD)
        style.configure("Interior.TFrame", background=CARD)
        self._reset_icon = _icon("reset", MUTED, 15)
        self._unchecked = _icon("empty", MUTED)
        self._checks = {}

        self.header = tk.Frame(self, bg=HEADER, height=58)
        self.header.pack(fill="x")
        self.header.pack_propagate(False)
        mark = tk.Canvas(self.header, width=35, height=24, highlightthickness=0, bg=HEADER)
        mark.pack(side="left", padx=(20, 7))
        for x in (0, 10, 20):
            mark.create_polygon(x, 21, x+8, 3, x+15, 3, x+7, 21, fill=ACCENT)
        tk.Label(self.header, text="AC TELEMETRY", bg=HEADER, fg=TEXT,
                 font=("Segoe UI", 13, "bold italic")).pack(side="left", padx=(0, 21))
        self.status = tk.Label(self.header, text="● SIN CONEXIÓN", bg=HEADER, fg=MUTED,
                               font=("Segoe UI", 9, "bold"))
        self.status.pack(side="right", padx=(0, 19))
        tk.Frame(self, bg=EDGE, height=1).pack(fill="x")
        style.layout("Dashboard.TNotebook.Tab", [])
        style.configure("Dashboard.TNotebook", background=BG, bordercolor=BG, lightcolor=BG, darkcolor=BG)
        notebook = ttk.Notebook(self, style="Dashboard.TNotebook", padding=0)
        notebook.pack(fill="both", expand=True, padx=15, pady=(13, 12))
        self.notebook = notebook
        self.live_tab, self.analysis_tab, self.tyre_tab, self.track_map_tab = (
            ttk.Frame(notebook) for _ in range(4))
        self.standings_tab = _StandingsView(notebook)
        tabs = [(self.live_tab, "En vivo", "live"), (self.standings_tab, "Tiempos", "standings"),
                (self.analysis_tab, "Análisis", "analysis"),
                (self.tyre_tab, "Neumáticos", "tyre"), (self.track_map_tab, "Track Map", "map")]
        buttons = []
        for tab, title, symbol in tabs:
            notebook.add(tab, text=title)
            item = tk.Frame(self.header, bg=HEADER)
            item.pack(side="left", fill="y")
            line = tk.Frame(item, height=3, bg=HEADER)
            line.pack(side="bottom", fill="x")
            button = tk.Button(item, text="  " + title, compound="left", font=("Segoe UI", 10, "bold"),
                               activebackground=CARD, activeforeground=TEXT, cursor="hand2",
                               bd=0, highlightthickness=0, padx=12, command=lambda t=tab: notebook.select(t))
            button.pack(fill="both", expand=True)
            buttons.append((button, line, _icon(symbol, MUTED), _icon(symbol, ACCENT)))

        def show_active_tab(_event=None):
            for i, (button, line, normal, active) in enumerate(buttons):
                selected = i == notebook.index("current")
                icon = active if selected else normal
                button.configure(image=icon if self.header.winfo_width() >= 980 else "", fg=TEXT if selected else MUTED,
                                 bg="#21191f" if selected else HEADER)
                line.configure(bg=ACCENT if selected else HEADER)

        notebook.bind("<<NotebookTabChanged>>", show_active_tab)
        notebook.enable_traversal()
        show_active_tab()

        def resize_header(event):
            compact = event.width < 1150
            for button, _, _, _ in buttons:
                button.configure(padx=3 if compact else 12, font=("Segoe UI", 9 if compact else 10, "bold"))
            show_active_tab()

        self.header.bind("<Configure>", resize_header)
        self._build_live(self.live_tab)
        self.live_tab.bind("<Map>", lambda _event: self._draw_live())
        self._build_analysis(self.analysis_tab)
        self.analysis_tab.bind("<Map>", lambda _event: self._refresh_laps())
        self._build_tyre_monitor(self.tyre_tab)
        self.track_map = TrackMapView(self.track_map_tab, background=self._background)
        self.track_map.configure(style="Card.TFrame", padding=10)
        self.track_map.canvas.configure(bg=CARD)
        self.track_map.pack(fill="both", expand=True, padx=5, pady=5)

    def _build_live(self, parent: ttk.Frame) -> None:
        timing = ttk.Frame(parent, style="Card.TFrame", padding=(12, 7))
        timing.pack(fill="x", padx=5, pady=(3, 7))
        tk.Frame(timing, bg=ACCENT, width=4).grid(row=0, column=0, sticky="ns", pady=4)
        fields = (("session", "Sesión"), ("lap", "Vuelta"), ("remaining", "Tiempo restante"),
                  ("current", "Vuelta actual"), ("last", "Última vuelta"), ("best", "Mejor vuelta"))
        for column, (key, title) in enumerate(fields, 1):
            cell = tk.Frame(timing, bg=CARD)
            cell.grid(row=0, column=column, sticky="ew", padx=8)
            if key == "remaining":
                self._remaining_cell = cell
                cell.grid_remove()
            else:
                timing.columnconfigure(column, weight=1)
            color = FASTEST if key == "best" else TEXT
            tk.Label(cell, text=title.upper(), bg=CARD, fg=FASTEST if key == "best" else MUTED,
                     font=("Segoe UI", -11, "bold")).pack(anchor="w")
            self._vars[key] = tk.StringVar(value="" if key == "remaining" else "—")
            font = ("Segoe UI", -17, "bold") if key == "session" else ("Consolas", -20, "bold")
            tk.Label(cell, textvariable=self._vars[key], bg=CARD, fg=color, font=font).pack(anchor="w")

        metrics = ttk.Frame(parent)
        metrics.pack(fill="x")
        cards = []
        extras = {"fuel": ("Combustible", "L", MUTED, 0), "latg": ("G lateral", "g", MUTED, 0),
                  "drs": ("DRS", "", MUTED, 0)}
        for key in ("speed", "rpm", "gear", "fuel", "throttle", "brake", "latg", "drs"):
            title, unit, color, _ = CHANNELS.get(key) or extras[key]
            card = ttk.Frame(metrics, style="Card.TFrame", padding=(12, 8))
            cards.append(card)
            tk.Label(card, text=title.upper(), font=("Segoe UI", 8, "bold"), anchor="w",
                     bg=CARD, fg=color).pack(fill="x")
            line = ttk.Frame(card, style="Interior.TFrame")
            line.pack(anchor="w", fill="x", pady=(1, 0))
            self._vars[key] = tk.StringVar(value="—")
            if unit:
                tk.Label(line, text=unit, bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(side="right", anchor="s", pady=3)
            tk.Label(line, textvariable=self._vars[key], bg=CARD, fg=TEXT, anchor="w",
                     font=("Segoe UI", 16, "bold")).pack(side="left", fill="x", expand=True)
            if key in {"throttle", "brake"}:
                bar_style = key + ".Horizontal.TProgressbar"
                ttk.Style(self).configure(bar_style, troughcolor=EDGE, background=color, thickness=4,
                                          bordercolor=EDGE, lightcolor=color, darkcolor=color)
                track = tk.Frame(card, height=5, bg=EDGE)
                track.pack(fill="x", pady=(3, 0))
                bar = ttk.Progressbar(track, style=bar_style, maximum=100, length=1)
                bar.place(relwidth=1, relheight=1)
                self._bars[key] = bar

        def arrange_metrics(event):
            columns = 8 if event.width >= 1100 else 4
            if columns == getattr(metrics, "columns", None):
                return
            metrics.columns = columns
            for i, card in enumerate(cards):
                metrics.columnconfigure(i, weight=int(i < columns), uniform="metric" if i < columns else "")
                card.grid(row=i // columns, column=i % columns, padx=5, pady=3, sticky="nsew")

        metrics.bind("<Configure>", arrange_metrics)
        footer = ttk.Frame(parent)
        footer.pack(fill="x", padx=5, pady=(10, 6))
        ttk.Label(footer, text="Telemetría", style="Title.TLabel").pack(side="left", padx=(0, 14))
        self.packet = tk.StringVar(value="Paquete: —")
        ttk.Label(parent, textvariable=self.packet, style="Muted.TLabel").pack(side="bottom", anchor="e", padx=6)
        history = ttk.Frame(parent)
        history.pack(fill="both", expand=True)
        self._build_chart_row(history, self._canvases, footer)

    def _build_analysis(self, parent: ttk.Frame) -> None:
        panel = ttk.Frame(parent, style="Card.TFrame", padding=(11, 12))
        panel.pack(side="left", fill="y", padx=5, pady=5)
        tk.Label(panel, text="Vueltas", font=("Segoe UI", 13, "bold"), bg=CARD, fg=TEXT).pack(anchor="w", padx=4)
        self._best_label = tk.Label(panel, font=("Segoe UI", 9, "bold"), fg=FASTEST,
                                    bg="#261e39", pady=7, anchor="w", padx=8)
        self._best_label.pack(fill="x", pady=(10, 12))
        header = ttk.Frame(panel, style="Interior.TFrame")
        header.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Label(header, text="VUELTA", style="CardLabel.TLabel").pack(side="left", padx=27)
        ttk.Label(header, text="TIEMPO", style="CardLabel.TLabel").pack(side="right", padx=15)
        scroll = tk.Canvas(panel, width=194, height=1, highlightthickness=0, bg=CARD, yscrollincrement=12)
        scrollbar = ttk.Scrollbar(panel, orient="vertical", command=scroll.yview)
        scrollbar.pack(side="right", fill="y")
        scroll.configure(yscrollcommand=scrollbar.set)
        scroll.pack(side="left", fill="both", expand=True)
        self.compare_panel = ttk.Frame(scroll, style="Interior.TFrame")
        scroll.create_window(0, 0, anchor="nw", window=self.compare_panel, width=194)
        self.compare_panel.bind("<Configure>", lambda _: scroll.configure(scrollregion=scroll.bbox("all")))
        self._lap_scroll = scroll
        self._bind_lap_scroll(scroll)

        right = ttk.Frame(parent)
        right.pack(side="left", fill="both", expand=True)
        toolbar = ttk.Frame(right)
        toolbar.pack(fill="x", padx=6, pady=(5, 6))
        ttk.Label(toolbar, text="Comparativa", style="Title.TLabel").pack(side="left", padx=(0, 12))
        self._selection_label = ttk.Label(toolbar, style="Muted.TLabel")
        self._selection_label.pack(side="left")
        charts = ttk.Frame(right)
        charts.pack(fill="both", expand=True)
        self._build_chart_row(charts, self._analysis_canvases, toolbar)

    def _bind_lap_scroll(self, widget: tk.Widget) -> None:
        def wheel(event: tk.Event) -> str:
            up = event.num == 4 or (event.num != 5 and event.delta > 0)
            self._lap_scroll.yview_scroll(-3 if up else 3, "units")
            return "break"

        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(event, wheel)

    def _build_tyre_monitor(self, parent: ttk.Frame) -> None:
        title = ttk.Frame(parent)
        title.pack(fill="x", padx=6, pady=(6, 12))
        ttk.Label(title, text="Monitor de neumáticos", style="Title.TLabel").pack(side="left")
        self.tyre_compound_label = ttk.Label(title, style="Muted.TLabel", foreground=TEXT)
        self.tyre_compound_label.pack(side="right")
        ttk.Label(title, text="COMPUESTO", style="Muted.TLabel").pack(side="right", padx=10)

        panel = ttk.Frame(parent, style="Card.TFrame", padding=10)
        panel.pack(fill="both", expand=True, padx=5, pady=5)
        legend = ttk.Frame(panel, style="Interior.TFrame")
        legend.pack(side="bottom", pady=(9, 1))
        self._tyre_legend = []
        for label, color in TYRE_STATES:
            tk.Label(legend, text="●", font=("Segoe UI", 10), bg=CARD, fg=color).pack(side="left", padx=(11, 3))
            tk.Label(legend, text=label, font=("Segoe UI", 9), bg=CARD, fg=TEXT).pack(side="left")
            value = tk.Label(legend, font=("Consolas", 9), bg=CARD, fg=MUTED)
            value.pack(side="left", padx=(3, 11))
            self._tyre_legend.append(value)

        self.tyre_canvas = tk.Canvas(panel, width=1, height=1, bg=HEADER, highlightthickness=0)
        self.tyre_canvas.pack(fill="both", expand=True)
        self._tyre_size = None
        self._tyre_pending = False
        self._displayed_compound = None
        self.tyre_canvas.bind("<Configure>", lambda _: self._draw_tyre_monitor())
        self.tyre_canvas.bind("<Map>", lambda _: self._draw_tyre_monitor())

    def _tyre_colour(self, temperature: float) -> str:
        thresholds = TYRE_TEMP_THRESHOLDS.get(self._tyre_compound, TYRE_TEMP_THRESHOLDS["MEDIUM"])
        if temperature < thresholds["cold"]:
            return TYRE_STATES[0][1]
        if temperature < thresholds["optimal"]:
            return TYRE_STATES[1][1]
        if temperature < thresholds["hot"]:
            return TYRE_STATES[2][1]
        return TYRE_STATES[3][1]

    def _tyre_text(self, temperature: float, color: str) -> str:
        # A cold 79.98 °C must not look like a reading in the 80 °C band.
        for digits in (1, 2):
            reading = f"{temperature:.{digits}f}"
            if self._tyre_colour(float(reading)) == color:
                return reading + "°C"
        return f"<{temperature:.0f}°C"

    def _layout_tyres(self, width: int, height: int, overlay: Image.Image) -> None:
        canvas = self.tyre_canvas
        canvas.delete("all")
        self._tyre_size = (width, height)
        self._tyre_readings = {}
        car_height = overlay.height
        scale = car_height / 600
        cx, cy = width / 2, height / 2
        spacing = max(28, round(42 * scale))
        for x in range(width // 2 % spacing, width, spacing):
            canvas.create_line(x, 0, x, height, fill="#181e28")
        for y in range(height // 2 % spacing, height, spacing):
            canvas.create_line(0, y, width, y, fill="#181e28")
        for axle in (145, 453):
            y = cy + (axle - 300) * scale
            canvas.create_line(0, y, width, y, fill=EDGE, dash=(5, 6))

        self._car_image = ImageTk.PhotoImage(overlay, master=self)
        canvas.create_image(cx, cy, image=self._car_image, tags="body")
        for name, x, y in TYRE_POSITIONS:
            x, y = cx + (x - 275) * scale, cy + (y - 300) * scale
            canvas.create_rectangle(x - 56 * scale, y - 80 * scale, x + 56 * scale, y + 80 * scale,
                                    fill=EDGE, outline="", tags=("rubber", name))
            canvas.create_text(x, y - 20 * scale, text=name, fill="#13202b",
                               font=("Segoe UI", -max(10, round(17 * scale)), "bold"))
            canvas.create_text(x, y + 11 * scale, tags="temp" + name, fill="#08111c",
                               font=("Segoe UI", -max(11, round(22 * scale)), "bold"))
        canvas.tag_lower("rubber", "body")

    def _draw_tyre_monitor(self) -> None:
        canvas = self.tyre_canvas
        if not canvas.winfo_ismapped():
            return
        size = canvas.winfo_width(), canvas.winfo_height()
        if size != self._tyre_size:
            if self._tyre_pending or min(size) < 10:
                return
            self._tyre_pending = True
            height = int(min(size[1] - 8, (size[0] - 8) * 600 / 550))

            def ready(overlay):
                self._tyre_pending = False
                if canvas.winfo_ismapped() and size == (canvas.winfo_width(), canvas.winfo_height()):
                    self._layout_tyres(*size, overlay)
                self._draw_tyre_monitor()

            self._background(lambda: _car_overlay(height), ready)
            return
        if self._displayed_compound != self._tyre_compound:
            self._displayed_compound = self._tyre_compound
            self.tyre_compound_label.configure(text=self._tyre_compound)
            limits = TYRE_TEMP_THRESHOLDS.get(self._tyre_compound, TYRE_TEMP_THRESHOLDS["MEDIUM"])
            cold, optimal, hot = (f"{limits[key]:g}" for key in ("cold", "optimal", "hot"))
            ranges = (f"<{cold}", f"{cold}–{optimal}", f"{optimal}–{hot}", f"≥{hot}")
            for label, interval in zip(self._tyre_legend, ranges):
                label.configure(text=interval + " °C")

        for (name, _, _), temperature in zip(TYRE_POSITIONS, self._tyre_temperatures):
            color = self._tyre_colour(temperature) if temperature is not None else MUTED
            text = self._tyre_text(temperature, color) if temperature is not None else DASH
            if self._tyre_readings.get(name) != (color, text):
                old_color, old_text = self._tyre_readings.get(name, (None, None))
                if old_color != color:
                    canvas.itemconfigure(name, fill=color)
                if old_text != text:
                    canvas.itemconfigure("temp" + name, text=text)
                self._tyre_readings[name] = color, text

    def _build_chart_row(self, parent: ttk.Frame, canvases: dict[str, tk.Canvas], toolbar: ttk.Frame) -> None:
        view = ChartViewport()
        drag_origin: tuple[int, float] | None = None

        def redraw() -> None:
            nonlocal pending
            if not pending:
                pending = True
                self.after(16, paint)

        pending = False

        def paint() -> None:
            nonlocal pending
            pending = False
            if not parent.winfo_ismapped():
                return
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

        ttk.Button(toolbar, text="  Restablecer zoom", image=self._reset_icon, compound="left",
                   command=reset, cursor="hand2").pack(side="right")
        ttk.Label(toolbar, text="Distancia de vuelta (%)", style="Muted.TLabel").pack(side="right", padx=14)
        frames = []
        for key, (label, unit, color, maximum) in CHANNELS.items():
            frame = ttk.Frame(parent, style="Card.TFrame", padding=(12, 9))
            frames.append(frame)
            heading = tk.Frame(frame, bg=CARD)
            heading.pack(fill="x")
            tk.Frame(heading, width=4, height=13, bg=color).pack(side="left", padx=(0, 6))
            tk.Label(heading, text=label, bg=CARD, fg=TEXT, font=("Segoe UI", 10, "bold")).pack(side="left")
            tk.Label(heading, text=unit, bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(side="right")
            canvas = tk.Canvas(frame, width=1, height=1, bg=CARD, highlightthickness=0)
            canvas.pack(fill="both", expand=True, pady=(4, 0))
            canvas.chart_key = key
            canvas.chart_color = color
            canvas.chart_maximum = maximum
            canvas.viewport = view
            canvas.series = []
            canvas.bind("<Configure>", lambda e: self._paint_canvas(e.widget) if e.widget.winfo_ismapped() else None)
            canvas.bind("<MouseWheel>", wheel)
            canvas.bind("<Button-4>", wheel)
            canvas.bind("<Button-5>", wheel)
            canvas.bind("<ButtonPress-1>", press)
            canvas.bind("<B1-Motion>", drag)
            canvas.bind("<ButtonRelease-1>", release)
            canvas.bind("<Double-Button-1>", reset)
            canvases[key] = canvas

        def reflow(event):
            # Keep each plot wider than it is tall, including with the lap panel open.
            columns = 3 if event.width >= 800 and event.width > event.height * 1.65 else 2
            if getattr(parent, "columns", None) == columns:
                return
            parent.columns = columns
            for i in range(3):
                parent.columnconfigure(i, weight=int(i < columns), uniform="x" if i < columns else "")
                parent.rowconfigure(i, weight=int(i < 6 // columns), uniform="y" if i < 6 // columns else "")
            for i, frame in enumerate(frames):
                frame.grid(row=i // columns, column=i % columns, sticky="nsew", padx=5, pady=5)

        parent.bind("<Configure>", reflow)

    def _style_lap_time(self, lap_id: int) -> None:
        row = self._lap_rows[lap_id]
        row.time_label.configure(bg=row["selectcolor"] if self._lap_checks[lap_id].get() else row["bg"])

    def _refresh_laps(self, periodic: bool = False) -> None:
        laps = self.lap_store.list_laps()
        self._lap_counts = {lap["id"]: lap["sample_count"] for lap in laps}
        ids = [int(lap["id"]) for lap in laps]
        changed = ids != list(self._lap_checks) or len(ids) != len(self._lap_rows)
        if changed:
            initial = not self._lap_checks
            for lap_id in list(self._lap_rows):
                if initial or lap_id not in ids:
                    self._lap_rows.pop(lap_id).destroy()
            previous = self._lap_checks
            self._lap_checks = {}
            for index, lap in enumerate(laps):
                lap_id = int(lap["id"])
                checked = previous.get(lap_id) or tk.BooleanVar(value=initial and index < 2)
                self._lap_checks[lap_id] = checked
                if lap_id in self._lap_rows:
                    continue
                color = lap["color"]
                if color not in self._checks:
                    self._checks[color] = _icon("checked", color)
                row = tk.Checkbutton(self.compare_panel, variable=checked, command=self._request_analysis,
                                     compound="left", image=self._unchecked,
                                     selectimage=self._checks[color], indicatoron=False, anchor="w",
                                     font=("Consolas", 11, "bold"), fg=color, bg=CARD, activeforeground=color,
                                     activebackground="#242d3c", selectcolor="#222a38", bd=0, relief="flat",
                                     offrelief="flat", highlightthickness=0, cursor="hand2", padx=7, pady=9)
                following = next((self._lap_rows[i] for i in ids[index + 1:] if i in self._lap_rows), None)
                row.pack(fill="x", pady=1, before=following)
                row.time_label = tk.Label(row, font=("Consolas", 11, "bold"), cursor="hand2")
                row.time_label.place(relx=1, x=-8, rely=0.5, anchor="e")
                row.time_label.bind("<Button-1>", lambda _, r=row: r.invoke())
                self._bind_lap_scroll(row)
                self._bind_lap_scroll(row.time_label)
                self._lap_rows[lap_id] = row
            if initial:
                self._lap_scroll.yview_moveto(0)
        best = _best_lap(laps)
        title = f"◆  Mejor  ·  V{best['lap_number']:02d}   {_display_time(best)}" if best else "◆  Mejor vuelta    —"
        if self._best_label["text"] != title:
            self._best_label.configure(text=title)
        for lap in laps:
            row = self._lap_rows[int(lap["id"])]
            display = lap["lap_number"], _display_time(lap), lap is best
            if getattr(row, "display", None) == display:
                continue
            row.display = display
            row.time_label.configure(text=_display_time(lap), fg=FASTEST if lap is best else TEXT)
            row.configure(text=f"  ▌ {lap['lap_number']:02d}",
                          selectcolor="#302543" if lap is best else "#222a38",
                          bg="#261e39" if lap is best else CARD)
            self._style_lap_time(int(lap["id"]))
        if self.analysis_tab.winfo_ismapped() and (changed or not periodic or any(
                not lap["completed"] and self._lap_checks[int(lap["id"])].get() for lap in laps)):
            self._request_analysis()

    def _refresh_analysis(self) -> None:
        if self.analysis_tab.winfo_ismapped() and (
            self.sessions is None or self.sessions.viewed_session_id == self.sessions.active_session_id
        ):
            self._refresh_laps(periodic=True)
        self.after(1000, self._refresh_analysis)

    def _update_timing(self, sample: dict | None) -> None:
        timing = live_timing(sample)
        if bool(timing["remaining"]) != bool(self._vars["remaining"].get()):
            if timing["remaining"]:
                self._remaining_cell.grid()
            else:
                self._remaining_cell.grid_remove()
        for key, value in timing.items():
            if self._vars[key].get() != value:
                self._vars[key].set(value)

    def _clear_live(self) -> None:
        self._live_lap_id = None
        self._history.clear()
        if self.live_tab.winfo_ismapped():
            self._draw_live()
        self._update_timing(None)
        for key in ("speed", "rpm", "gear", "fuel", "latg", "drs", "throttle", "brake"):
            self._vars[key].set(DASH)
        for bar in self._bars.values():
            bar["value"] = 0
        self.packet.set("Paquete: —")
        self._tyre_temperatures = (None,) * 4
        self._tyre_compound = DASH
        self._draw_tyre_monitor()
        self.track_map.clear()

    def _refresh(self) -> None:
        if self._closing:
            return
        try:
            state = self.capture.state
            label, color = self.capture.indicator
            if self.status["text"] != f"● {label}":
                self.status.configure(text=f"● {label}", fg=color)
            if self.sessions and self._recording_id != self.sessions.active_session_id:
                self._apply_session()
            if self.standings_tab.winfo_ismapped():
                self.standings_tab.display(self.capture.standings)
            lap_id, samples = self.capture.since(self._live_lap_id, len(self._history.get("speed", [])))
            if not samples:
                if state == SessionState.FINISHED and self._live_lap_id is not None:
                    self._clear_live()
                elif self.capture.error and state != SessionState.FINISHED:
                    self.packet.set(f"Error de lectura: {self.capture.error}")
                return
            for sample in samples:
                self._update_history(sample, lap_id)
            telemetry = Telemetry(**samples[-1])
            self._update_timing(samples[-1])
            self._tyre_temperatures = telemetry.tyre_core_temperature
            self._tyre_compound = telemetry.tyre_compound.upper() or DASH
            self._draw_tyre_monitor()
            self.track_map.update_telemetry(telemetry, simulated=isinstance(self.source, SimulatorSource))
            if (lap_id > 0 and lap_id not in self._lap_checks
                    and (self.sessions is None or self.sessions.viewed_session_id == self.sessions.active_session_id)):
                self._refresh_laps()
            self._vars["speed"].set(f"{telemetry.speed_kmh:.1f}")
            self._vars["rpm"].set(f"{telemetry.rpm:,}".replace(",", "."))
            self._vars["gear"].set(self._gear_label(telemetry.gear))
            self._vars["fuel"].set(f"{telemetry.fuel:.1f}")
            self._vars["latg"].set(f"{telemetry.lateral_g:.2f}")
            self._vars["drs"].set("ACTIVO" if telemetry.drs else "—")
            for key, value in (("throttle", telemetry.throttle), ("brake", telemetry.brake)):
                self._vars[key].set(f"{value * 100:.2f}")
                self._bars[key]["value"] = value * 100
            self.packet.set(f"Paquete: {telemetry.packet_id}")
            if self.live_tab.winfo_ismapped():
                self._draw_live()
        except Exception as error:
            self.status.configure(text="● SIN DATOS", fg=ACCENT)
            self.packet.set(f"Error de lectura: {error}")
        finally:
            self.after(100, self._refresh)

    def _update_history(self, telemetry: Telemetry | dict, lap_id: int) -> None:
        if lap_id != self._live_lap_id:
            self._history.clear()
            self._live_lap_id = lap_id
        if not self._history:
            self._history.update({key: Trace() for key in CHANNELS})
        sample = telemetry if isinstance(telemetry, dict) else telemetry.to_dict()
        self._add_sample(self._history, sample)

    @staticmethod
    def _add_sample(channels, sample, speed=True):
        x = max(0.0, min(1.0, float(sample.get("normalized_car_position", 0))))
        if speed:
            channels["speed"].add(x, float(sample.get("speed_kmh", 0)))
        channels["steering"].add(x, math.degrees(float(sample.get("steering", 0))))
        channels["brake"].add(x, float(sample.get("brake", 0)) * 100)
        channels["throttle"].add(x, float(sample.get("throttle", 0)) * 100)
        channels["rpm"].add(x, float(sample.get("rpm", 0)))
        channels["gear"].add(x, float(sample.get("gear", 0)))
        return x

    def _draw_live(self) -> None:
        for key, canvas in self._canvases.items():
            values = self._history.get(key)
            canvas.series = [("Actual", values, canvas.chart_color)] if values else []
            self._paint_canvas(canvas)

    def _paint_canvas(self, canvas: tk.Canvas) -> None:
        # Mouse gestures and resizes only need the latest plotted series.
        self._draw_chart(canvas, canvas.chart_key, canvas.chart_maximum, canvas.series)

    @staticmethod
    def _extend_comparison(lap, cached=None):
        if cached is None:
            cached = {"name": lap["name"], "id": lap["id"], "offset": 0, "last": 0,
                      "speed": True, "channels": {key: Trace() for key in CHANNELS}}
        for sample in lap["samples"]:
            if not isinstance(sample, dict):
                continue
            if float(sample.get("normalized_car_position", 0)) < cached["last"] - .5:
                cached["speed"] = False  # Old files can contain extra crossings.
            cached["last"] = TelemetryApp._add_sample(cached["channels"], sample, cached["speed"])
        cached["offset"] += len(lap["samples"])
        return cached

    def _request_analysis(self) -> None:
        if self._closing or not self.analysis_tab.winfo_ismapped():
            return
        store = self.lap_store
        missing = [i for i, check in self._lap_checks.items() if check.get() and i not in self._comparison
                   and self._lap_counts.get(i, 0) > 1000]
        if not missing:
            self._draw_analysis()
            return
        if self._preparing:
            return
        self._preparing = True
        self._selection_label.configure(text="Cargando vueltas…")
        widths = {k: c.winfo_width() - PLOT_LEFT - PLOT_RIGHT for k, c in self._analysis_canvases.items()}

        def prepare():
            result = {}
            for lap_id in missing:
                cached = TelemetryApp._extend_comparison(store.read_since(lap_id))
                for key, trace in cached["channels"].items():
                    if widths[key] > 0:
                        trace.project(ChartViewport(), widths[key], key == "gear")
                result[lap_id] = cached
            return result

        def ready(result):
            self._preparing = False
            if self.lap_store is store:
                self._comparison_store = store
                self._comparison.update(result)
            self._request_analysis()

        self._background(prepare, ready)

    def _analysis_laps(self) -> list[dict]:
        if self.__dict__.get("_comparison_store") is not self.lap_store:
            self._comparison_store = self.lap_store
            self._comparison = {}
        selected = [i for i, check in self._lap_checks.items() if check.get()]
        result = []
        for lap_id in selected:
            cached = self._comparison.get(lap_id)
            lap = self.lap_store.read_since(lap_id, cached["offset"] if cached else 0)
            if lap is None:
                continue
            result.append(self._extend_comparison(lap, cached))
        self._comparison = {lap["id"]: lap for lap in result}
        return result

    def _analysis_series(self, key: str, laps: list[dict] | None = None) -> Series:
        if laps is None:
            laps = self._analysis_laps()
        return [(str(lap["name"]), lap["channels"][key], lap_color(int(lap["id"]))) for lap in laps]

    def _draw_analysis(self) -> None:
        laps = self._analysis_laps()
        for lap_id in self._lap_rows:
            self._style_lap_time(lap_id)
        self._selection_label.configure(text="1 vuelta seleccionada" if len(laps) == 1
                                        else f"{len(laps)} vueltas seleccionadas")
        for key, canvas in self._analysis_canvases.items():
            canvas.series = self._analysis_series(key, laps)
            self._paint_canvas(canvas)

    def _draw_chart(self, canvas: tk.Canvas, key: str, maximum: float, series: Series) -> None:
        view = getattr(canvas, "viewport", ChartViewport())
        width = max(canvas.winfo_width(), PLOT_LEFT + PLOT_RIGHT + 1); height = max(canvas.winfo_height(), 48)
        # Keep the vertical scale stable as the horizontal interval moves.
        if key in {"steering", "gear", "speed"}:
            peak = max((points.peak if isinstance(points, Trace) else
                        max((abs(y) for _, y in points), default=0) for _, points, _ in series), default=0)
            if key == "steering":
                maximum = max(maximum, peak)
            elif key == "gear":
                maximum = max(maximum, math.ceil(peak))
            else:
                maximum = max(maximum, math.ceil(peak / 40) * 40)
        padding_x, padding_y = PLOT_LEFT, 9
        plot_width = width - padding_x - PLOT_RIGHT
        plot_height = max(1, height - 31)
        grid_key = (width, height, key, maximum)
        interval = (view.start, view.span)
        moved = getattr(canvas, "interval", None) != interval
        if getattr(canvas, "grid_key", None) != grid_key:
            canvas.delete("all")
            self._draw_grid(canvas, key, maximum, view, padding_x, padding_y, plot_width, plot_height)
            canvas.grid_key = grid_key
            canvas.traces = {}
        elif moved:
            digits = 0 if view.span == 1 else (2 if view.span < .1 else 1)
            for item, fraction in canvas.distance_labels:
                position = view.start + view.span * fraction
                canvas.itemconfigure(item, text=f"{position:.{digits}%}")
        canvas.interval = interval
        active = {color for _, _, color in series}
        for color in list(canvas.traces):
            if color not in active:
                for item in canvas.traces.pop(color)[-1]:
                    canvas.delete(item)
        # A completed block is immutable until a resize, zoom or out-of-order
        # position. Only replace coordinates for the tail of a growing series.
        block = 128
        for _, source, color in series:
            previous, revision, count, old_smooth, items = canvas.traces.get(color, (None, None, 0, None, []))
            if isinstance(source, Trace):
                same = not moved and previous is source and revision == source.revision
                if same and count == len(source):
                    continue
                values, prefix = source.project(view, plot_width, key == "gear")
                prefix = min(count, prefix) if same else 0
            else:
                values = view.visible_points(source, stepped=key == "gear")
                prefix = 0
            blocks = max(0, (len(values) - 2 + block) // block)
            # A spline would round off the extrema selected for a dense trace.
            smooth = key in {"steering", "rpm"} and len(source) <= max(128, 2 * plot_width)
            if old_smooth != smooth:
                for item in items:
                    canvas.itemconfigure(item, smooth=smooth)
            while len(items) > blocks:
                canvas.delete(items.pop())
            for index in range(max(0, (prefix - 1) // block), blocks):
                points: list[float] = []
                previous_y: float | None = None
                for position, measured in values[index * block:index * block + block + 1]:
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
                if index < len(items):
                    canvas.coords(items[index], *points)
                else:
                    items.append(canvas.create_line(*points, fill=color, width=2, tags="trace", smooth=smooth))
            canvas.traces[color] = source, getattr(source, "revision", None), len(source), smooth, items

    def _draw_grid(self, canvas: tk.Canvas, key: str, maximum: float, view: ChartViewport,
                   padding_x: int, padding_y: int, plot_width: int, plot_height: int) -> None:
        width, height = canvas.winfo_width(), canvas.winfo_height()
        axis_font = ("Consolas", -12 if plot_height > 145 else -11)
        digits = 0 if view.span == 1 else (2 if view.span < 0.1 else 1)
        intervals = 4 if plot_width >= 260 else 2
        canvas.distance_labels = []
        for i in range(intervals + 1):
            fraction = i / intervals
            x = padding_x + plot_width * fraction
            position = view.start + view.span * fraction
            anchor = "w" if i == 0 else "e" if i == intervals else "center"
            if width > 240 and 0 < i < intervals:
                canvas.create_rectangle(x, padding_y, x + 1, padding_y + plot_height,
                                        fill="#212937", outline="")
            item = canvas.create_text(x, height - 7, text=f"{position:.{digits}%}", anchor=anchor,
                                      fill=MUTED, font=axis_font)
            canvas.distance_labels.append((item, fraction))
        pedals = key in {"throttle", "brake"}
        if pedals:
            maximum = 100
        divisions = 10 if pedals else int(maximum) if key == "gear" else 4
        step = 1 if plot_height >= divisions * 14 else 2
        if plot_height < divisions * 7:
            step = 5 if pedals else max(2, math.ceil(divisions / 2))
        if plot_height < 35:
            step = divisions
        for i in range(divisions + 1):
            fraction = i / divisions
            y = padding_y + plot_height * (1 - fraction)
            grid = "#455368" if key == "steering" and i == 2 else "#2b3442"
            canvas.create_line(padding_x, y, width - PLOT_RIGHT, y, fill=grid, width=1)
            if i % step:
                continue
            if key == "gear":
                label = self._gear_label(i)
            elif key == "steering":
                label = f"{round((2 * fraction - 1) * maximum, 1):g}°"
            elif key == "rpm":
                label = f"{maximum * fraction / 1000:g}k" if i else "0"
            else:
                label = f"{maximum * fraction:.0f}" + ("%" if pedals else "")
            canvas.create_text(padding_x - 7, y, text=label, anchor="e", fill=MUTED, font=axis_font)

    @staticmethod
    def _gear_label(gear: int) -> str:
        if gear == 0:
            return "R"
        if gear == 1:
            return "N"
        return str(gear - 1) if gear > 1 else str(gear)


def run_desktop(source: TelemetrySource, lap_store: LapStore,
                sessions: SessionManager | None = None) -> None:
    TelemetryApp(source, lap_store, sessions).mainloop()

