from __future__ import annotations

import configparser
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from tkinter import Canvas, StringVar, ttk

try:
    from PIL import Image, ImageTk
except ImportError:
    Image = None
    ImageTk = None


@dataclass(frozen=True)
class MapTransform:
    width: float
    height: float
    margin: float
    scale_factor: float
    x_offset: float
    z_offset: float

    @classmethod
    def from_ini(cls, path: str | Path) -> MapTransform:
        parser = configparser.ConfigParser(interpolation=None)
        with Path(path).open("r", encoding="utf-8-sig") as file:
            parser.read_file(file)
        parameters = parser["PARAMETERS"]
        transform = cls(
            width=float(parameters["WIDTH"]),
            height=float(parameters["HEIGHT"]),
            margin=float(parameters.get("MARGIN", "0")),
            scale_factor=float(parameters["SCALE_FACTOR"]),
            x_offset=float(parameters.get("X_OFFSET", "0")),
            z_offset=float(parameters.get("Z_OFFSET", "0")),
        )
        if transform.width <= 0 or transform.height <= 0 or transform.scale_factor <= 0:
            raise ValueError(f"Invalid track map parameters in {path}")
        return transform

    def world_to_pixel(self, x: float, z: float) -> tuple[float, float]:
        px = (x - self.x_offset) * self.scale_factor + self.margin
        py = self.height - ((z - self.z_offset) * self.scale_factor + self.margin)
        return px, py

    def pixel_to_world(self, px: float, py: float) -> tuple[float, float]:
        x = (px - self.margin) / self.scale_factor + self.x_offset
        z = (self.height - py - self.margin) / self.scale_factor + self.z_offset
        return x, z


@dataclass(frozen=True)
class TrackMapFiles:
    image_path: Path
    ini_path: Path
    transform: MapTransform


class TrackMapLocator:
    """Finds original Assetto Corsa track maps without modifying game files."""

    def __init__(self, tracks_roots: list[str | Path] | None = None) -> None:
        self._provided_roots = [Path(path) for path in tracks_roots] if tracks_roots is not None else None

    @staticmethod
    def _safe_component(value: str) -> str | None:
        component = value.strip()
        if (not component or component in {".", ".."} or
                "\0" in component or
                Path(component).name != component or "/" in component or "\\" in component):
            return None
        return component

    @staticmethod
    def _steam_roots() -> list[Path]:
        roots: list[Path] = []
        env_steam = os.environ.get("STEAM_DIR")
        if env_steam:
            roots.append(Path(env_steam))
        try:
            import winreg

            keys = (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            )
            for hive, key_path, value_name in keys:
                try:
                    with winreg.OpenKey(hive, key_path) as key:
                        value, _ = winreg.QueryValueEx(key, value_name)
                    roots.append(Path(value))
                except OSError:
                    continue
        except ImportError:
            pass

        program_files = os.environ.get("PROGRAMFILES(X86)")
        if program_files:
            roots.append(Path(program_files) / "Steam")
        return roots

    @classmethod
    def discover_tracks_roots(cls) -> list[Path]:
        roots = cls._steam_roots()
        tracks_roots: list[Path] = []
        game_path = os.environ.get("ASSETTO_CORSA_PATH")
        if game_path:
            game_root = Path(game_path)
            if game_root.name.casefold() == "tracks":
                tracks_roots.append(game_root)
            elif game_root.name.casefold() == "content":
                tracks_roots.append(game_root / "tracks")
            else:
                tracks_roots.append(game_root / "content" / "tracks")
        for steam_root in roots:
            library_roots = [steam_root]
            vdf = steam_root / "steamapps" / "libraryfolders.vdf"
            try:
                content = vdf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                content = ""
            for match in re.finditer(r'"path"\s+"([^"]+)"', content):
                library_roots.append(Path(match.group(1).replace("\\\\", "\\")))
            for library in library_roots:
                tracks_roots.append(library / "steamapps" / "common" / "assettocorsa" / "content" / "tracks")
        unique_roots = list(dict.fromkeys(tracks_roots))
        return [root for root in unique_roots if root.is_dir()]

    def locate(self, track: str, configuration: str = "") -> TrackMapFiles | None:
        track_component = self._safe_component(track)
        if track_component is None:
            return None
        config_component = self._safe_component(configuration) if configuration.strip() else None
        roots = self._provided_roots if self._provided_roots is not None else self.discover_tracks_roots()
        for tracks_root in roots:
            track_dir = tracks_root / track_component
            candidates = ([track_dir / config_component] if config_component else []) + [track_dir]
            for directory in candidates:
                image_path = directory / "map.png"
                ini_path = directory / "data" / "map.ini"
                if not image_path.is_file() or not ini_path.is_file():
                    continue
                try:
                    transform = MapTransform.from_ini(ini_path)
                except (KeyError, OSError, ValueError, configparser.Error):
                    continue
                return TrackMapFiles(image_path, ini_path, transform)
        return None


class TrackMapView(ttk.Frame):
    """Responsive original track map with a real-time car marker."""

    _SIMULATED_MONZA_ROUTE = (
        (0.22, 0.96), (0.13, 0.96), (0.06, 0.92), (0.02, 0.85),
        (0.02, 0.72), (0.05, 0.48), (0.08, 0.36), (0.11, 0.34),
        (0.11, 0.30), (0.10, 0.26), (0.13, 0.19), (0.19, 0.14),
        (0.29, 0.11), (0.52, 0.09), (0.67, 0.08), (0.73, 0.06),
        (0.78, 0.03), (0.88, 0.01), (0.96, 0.04), (0.99, 0.10),
        (0.99, 0.16), (0.96, 0.20), (0.86, 0.26), (0.74, 0.32),
        (0.62, 0.39), (0.50, 0.47), (0.40, 0.55), (0.35, 0.61),
        (0.34, 0.66), (0.31, 0.70), (0.28, 0.77), (0.26, 0.87),
        (0.24, 0.95), (0.22, 0.96),
    )

    def __init__(self, master, locator: TrackMapLocator | None = None) -> None:
        super().__init__(master)
        self.locator = locator or TrackMapLocator()
        self._track_key: tuple[str, str] | None = None
        self._files: TrackMapFiles | None = None
        self._original_image = None
        self._display_image = None
        self._scaled_size: tuple[int, int] | None = None
        self._map_position: tuple[float, float] | None = None
        self._scale = 1.0
        self.message = StringVar(value="Esperando datos del circuito...")
        ttk.Label(self, textvariable=self.message, anchor="center").pack(fill="x", pady=(8, 4))
        self.canvas = Canvas(self, background="#101216", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._render)

    @classmethod
    def _simulated_monza_position(cls, position: float, transform: MapTransform) -> tuple[float, float]:
        points = [(x * transform.width, y * transform.height) for x, y in cls._SIMULATED_MONZA_ROUTE]
        lengths = [math.dist(start, end) for start, end in zip(points, points[1:])]
        total_length = sum(lengths)
        distance = (position % 1.0) * total_length
        for index, (start, end, segment_length) in enumerate(zip(points, points[1:], lengths)):
            if distance <= segment_length or index == len(lengths) - 1:
                fraction = distance / segment_length if segment_length else 0.0
                px = start[0] + (end[0] - start[0]) * fraction
                py = start[1] + (end[1] - start[1]) * fraction
                return transform.pixel_to_world(px, py)
            distance -= segment_length
        return transform.pixel_to_world(*points[-1])

    def update_telemetry(self, telemetry: object, simulated: bool = False) -> None:
        track = str(getattr(telemetry, "track", ""))
        configuration = str(getattr(telemetry, "track_configuration", ""))
        key = (track.casefold(), configuration.casefold())
        if key != self._track_key:
            self._load_track(track, configuration)
            self._track_key = key
        if self._files is None:
            return

        if simulated and track.casefold() == "monza":
            x, z = self._simulated_monza_position(
                float(getattr(telemetry, "normalized_car_position", 0.0)), self._files.transform
            )
        else:
            coordinates = getattr(telemetry, "car_coordinates", (0.0, 0.0, 0.0))
            if len(coordinates) < 3:
                self._map_position = None
                self._render()
                return
            x, z = float(coordinates[0]), float(coordinates[2])
        self._map_position = self._files.transform.world_to_pixel(x, z)
        self._render()

    def _load_track(self, track: str, configuration: str) -> None:
        self._files = None
        self._original_image = None
        self._display_image = None
        self._scaled_size = None
        self._map_position = None
        files = self.locator.locate(track, configuration)
        if files is None:
            self.message.set(f"Mapa no disponible para {track or 'circuito desconocido'}"
                             f"{' / ' + configuration if configuration else ''}")
            self._render()
            return
        if Image is None:
            self.message.set("Para mostrar el mapa instala las dependencias del proyecto (Pillow).")
            return
        try:
            with Image.open(files.image_path) as image:
                self._original_image = image.convert("RGBA")
        except OSError as error:
            self.message.set(f"No se pudo cargar el mapa: {error}")
            return
        self._files = files
        self.message.set(f"{track}{' / ' + configuration if configuration else ''}")
        self._render()

    def _render(self, _event=None) -> None:
        self.canvas.delete("all")
        if self._original_image is None:
            return
        canvas_width = max(self.canvas.winfo_width() - 24, 1)
        canvas_height = max(self.canvas.winfo_height() - 24, 1)
        image_width, image_height = self._original_image.size
        self._scale = min(canvas_width / image_width, canvas_height / image_height)
        display_size = (max(1, round(image_width * self._scale)),
                        max(1, round(image_height * self._scale)))
        if display_size != self._scaled_size:
            resized = self._original_image.resize(display_size, Image.Resampling.LANCZOS)
            self._display_image = ImageTk.PhotoImage(resized, master=self)
            self._scaled_size = display_size
        center_x = self.canvas.winfo_width() / 2
        center_y = self.canvas.winfo_height() / 2
        left = center_x - display_size[0] / 2
        top = center_y - display_size[1] / 2
        self.canvas.create_image(center_x, center_y, image=self._display_image)
        if self._map_position is not None:
            marker_x = left + self._map_position[0] * self._scale
            marker_y = top + self._map_position[1] * self._scale
            radius = 8
            self.canvas.create_oval(marker_x - radius, marker_y - radius, marker_x + radius, marker_y + radius,
                                   fill="#ff3b30", outline="#ffffff", width=2)
