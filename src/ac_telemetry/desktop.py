from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from .source import TelemetrySource


class TelemetryApp(tk.Tk):
    """Native Windows desktop application for live AC telemetry."""

    def __init__(self, source: TelemetrySource) -> None:
        super().__init__()
        self.source = source
        self.title("AC Telemetry")
        self.geometry("920x560")
        self.minsize(760, 460)
        self.configure(bg="#101216")
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self._vars: dict[str, tk.StringVar] = {}
        self._bars: dict[str, ttk.Progressbar] = {}
        self._build_ui()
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
        header.pack(fill="x", pady=(0, 20))
        ttk.Label(header, text="AC Telemetry", style="Title.TLabel").pack(side="left")
        self.status = ttk.Label(header, text="● CONECTADO", style="Green.TLabel")
        self.status.pack(side="right")

        grid = ttk.Frame(root, style="App.TFrame")
        grid.pack(fill="both", expand=True)
        for column in range(4):
            grid.columnconfigure(column, weight=1)
        for row in range(2):
            grid.rowconfigure(row, weight=1)

        cards = [
            ("speed", "VELOCIDAD", "km/h"), ("rpm", "RÉGIMEN", "rpm"),
            ("gear", "MARCHA", ""), ("fuel", "COMBUSTIBLE", "L"),
            ("throttle", "ACELERADOR", "%"), ("brake", "FRENO", "%"),
            ("latg", "G LATERAL", "g"), ("drs", "DRS", ""),
        ]
        for index, (key, label, unit) in enumerate(cards):
            card = ttk.Frame(grid, style="Card.TFrame", padding=18)
            card.grid(row=index // 4, column=index % 4, sticky="nsew", padx=6, pady=6)
            ttk.Label(card, text=label, style="CardLabel.TLabel").pack(anchor="w")
            value = tk.StringVar(value="—")
            self._vars[key] = value
            line = ttk.Frame(card, style="Card.TFrame")
            line.pack(anchor="w", pady=(12, 0))
            ttk.Label(line, textvariable=value, style="Value.TLabel").pack(side="left")
            if unit:
                ttk.Label(line, text=f" {unit}", style="CardLabel.TLabel").pack(side="left", anchor="s", pady=(0, 5))
            if key in {"throttle", "brake"}:
                bar = ttk.Progressbar(card, style="Telemetry.Horizontal.TProgressbar", maximum=100)
                bar.pack(fill="x", pady=(14, 0))
                self._bars[key] = bar

        footer = ttk.Frame(root, style="App.TFrame")
        footer.pack(fill="x", pady=(18, 0))
        self.packet = tk.StringVar(value="Paquete: —")
        ttk.Label(footer, textvariable=self.packet, style="Muted.TLabel").pack(side="left")
        ttk.Label(footer, text="Fuente: Assetto Corsa shared memory", style="Muted.TLabel").pack(side="right")

    def _refresh(self) -> None:
        try:
            telemetry = self.source.read()
            self._vars["speed"].set(f"{telemetry.speed_kmh:.1f}")
            self._vars["rpm"].set(f"{telemetry.rpm:,}".replace(",", "."))
            self._vars["gear"].set(str(telemetry.gear))
            self._vars["fuel"].set(f"{telemetry.fuel:.1f}")
            self._vars["throttle"].set(str(round(telemetry.throttle * 100)))
            self._vars["brake"].set(str(round(telemetry.brake * 100)))
            self._vars["latg"].set(f"{telemetry.lateral_g:.2f}")
            self._vars["drs"].set("ACTIVO" if telemetry.drs else "—")
            self._bars["throttle"]["value"] = telemetry.throttle * 100
            self._bars["brake"]["value"] = telemetry.brake * 100
            self.status.configure(text="● CONECTADO")
            self.packet.set(f"Paquete: {telemetry.packet_id}")
        except Exception as error:  # keep the window alive if AC closes
            self.status.configure(text="● SIN DATOS")
            self.packet.set(f"Error de lectura: {error}")
        self.after(100, self._refresh)


def run_desktop(source: TelemetrySource) -> None:
    TelemetryApp(source).mainloop()

