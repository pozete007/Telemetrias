from __future__ import annotations

import configparser
import math
import os
import re
from dataclasses import dataclass
from functools import lru_cache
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
        # Offsets already include the map margin. Scale is metres per pixel;
        # positive world Z points down the PNG.
        px = (x + self.x_offset) / self.scale_factor
        py = (z + self.z_offset) / self.scale_factor
        return px, py

    def pixel_to_world(self, px: float, py: float) -> tuple[float, float]:
        x = px * self.scale_factor - self.x_offset
        z = py * self.scale_factor - self.z_offset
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

    # Normalized waypoints along Monza's racing line, starting at the timing line.
    _SIMULATED_MONZA_ROUTE = (
        (0.0200, 0.7759), (0.0836, 0.3665), (0.0903, 0.3571), (0.1145, 0.3509),
        (0.1214, 0.3424), (0.0992, 0.2778), (0.1031, 0.2156), (0.1172, 0.1819),
        (0.1480, 0.1485), (0.1768, 0.1290), (0.2127, 0.1123), (0.2537, 0.0987),
        (0.3011, 0.0885), (0.3950, 0.0795), (0.6374, 0.0710), (0.6535, 0.0672),
        (0.6703, 0.0533), (0.6860, 0.0475), (0.8757, 0.0118), (0.9118, 0.0095),
        (0.9419, 0.0163), (0.9628, 0.0309), (0.9725, 0.0513), (0.9854, 0.1370),
        (0.9824, 0.1491), (0.9725, 0.1593), (0.9482, 0.1708), (0.7739, 0.2266),
        (0.6910, 0.2583), (0.3561, 0.4291), (0.3330, 0.4454), (0.3223, 0.4907),
        (0.2818, 0.5252), (0.2664, 0.5534), (0.2043, 0.9426), (0.1986, 0.9610),
        (0.1873, 0.9746), (0.1725, 0.9834), (0.1547, 0.9887), (0.1129, 0.9886),
        (0.0700, 0.9744), (0.0386, 0.9500), (0.0242, 0.9251), (0.0180, 0.8940),
        (0.0200, 0.7759),
    )

    def __init__(self, master, locator: TrackMapLocator | None = None, *, background=None) -> None:
        super().__init__(master)
        self._background = background
        self._resize_pending = False
        self._latest = None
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
        self.canvas.bind("<Map>", self._render)

    @classmethod
    @lru_cache(maxsize=4)
    def _route(cls, transform: MapTransform):
        points = [(x * transform.width, y * transform.height) for x, y in cls._SIMULATED_MONZA_ROUTE]
        lengths = [math.dist(start, end) for start, end in zip(points, points[1:])]
        return points, lengths, sum(lengths)

    @classmethod
    def _simulated_monza_position(cls, position: float, transform: MapTransform) -> tuple[float, float]:
        points, lengths, total_length = cls._route(transform)
        distance = (position % 1.0) * total_length
        for index, (start, end, segment_length) in enumerate(zip(points, points[1:], lengths)):
            if distance <= segment_length or index == len(lengths) - 1:
                fraction = distance / segment_length if segment_length else 0.0
                px = start[0] + (end[0] - start[0]) * fraction
                py = start[1] + (end[1] - start[1]) * fraction
                return transform.pixel_to_world(px, py)
            distance -= segment_length
        return transform.pixel_to_world(*points[-1])

    @classmethod
    def marker_position(cls, transform: MapTransform, track: str, coordinates: tuple[float, ...],
                        progress: float, simulated: bool) -> tuple[float, float] | None:
        if simulated and track.casefold() == "monza":
            x, z = cls._simulated_monza_position(progress, transform)
        elif len(coordinates) >= 3:
            x, z = float(coordinates[0]), float(coordinates[2])
        else:
            return None
        return transform.world_to_pixel(x, z)

    def clear(self) -> None:
        self._track_key = None
        self._latest = None
        self._image_id = self._marker_id = None
        self.canvas.delete("all")
        self._files = self._original_image = self._display_image = None
        self._map_position = self._scaled_size = None
        self.message.set("Esperando datos del circuito...")
        self._render()

    def update_telemetry(self, telemetry: object, simulated: bool = False) -> None:
        track = str(getattr(telemetry, "track", ""))
        configuration = str(getattr(telemetry, "track_configuration", ""))
        key = (track.casefold(), configuration.casefold())
        self._latest = telemetry, simulated
        if key != self._track_key:
            self._track_key = key
            self._load_track(track, configuration)
            return
        if self._files is None:
            return

        self._map_position = self.marker_position(
            self._files.transform, track, getattr(telemetry, "car_coordinates", ()),
            float(getattr(telemetry, "normalized_car_position", 0.0)), simulated,
        )
        self._render()

    def _load_track(self, track: str, configuration: str) -> None:
        self._files = None
        self._original_image = None
        self._display_image = None
        self._scaled_size = None
        self._map_position = None
        self._image_id = self._marker_id = None
        self.canvas.delete("all")
        key = self._track_key
        name = (track or "circuito desconocido") + (" / " + configuration if configuration else "")

        def load():
            files = self.locator.locate(track, configuration)
            if files is None:
                return None, None, f"Mapa no disponible para {name}"
            if Image is None:
                return None, None, "Para mostrar el mapa instala las dependencias del proyecto (Pillow)."
            try:
                with Image.open(files.image_path) as image:
                    return files, image.convert("RGBA"), name
            except OSError as error:
                return None, None, f"No se pudo cargar el mapa: {error}"

        def loaded(result):
            if key == self._track_key:
                self._files, self._original_image, message = result
                self.message.set(message)
                self.update_telemetry(*self._latest)

        if self._background:
            self._background(load, loaded)
        else:
            loaded(load())

    def _render(self, _event=None) -> None:
        if self._original_image is None or (hasattr(self.canvas, "winfo_ismapped") and not self.canvas.winfo_ismapped()):
            return
        canvas_width = max(self.canvas.winfo_width() - 24, 1)
        canvas_height = max(self.canvas.winfo_height() - 24, 1)
        image_width, image_height = self._original_image.size
        self._scale = min(canvas_width / image_width, canvas_height / image_height)
        display_size = (max(1, round(image_width * self._scale)),
                        max(1, round(image_height * self._scale)))
        if display_size != self._scaled_size:
            if self._resize_pending:
                return
            original = self._original_image
            self._resize_pending = True

            def resized(image):
                self._resize_pending = False
                if original is self._original_image:
                    self._display_image = ImageTk.PhotoImage(image, master=self)
                    self._scaled_size = display_size
                    if self._image_id:
                        self.canvas.itemconfigure(self._image_id, image=self._display_image)
                self._render()

            def resize():
                return original.resize(display_size, Image.Resampling.LANCZOS)

            if self._background:
                self._background(resize, resized)
            else:
                resized(resize())
            return
        left = (self.canvas.winfo_width() - display_size[0]) // 2
        top = (self.canvas.winfo_height() - display_size[1]) // 2
        if not getattr(self, "_image_id", None):
            self._image_id = self.canvas.create_image(left, top, anchor="nw", image=self._display_image)
        elif self._origin != (left, top):
            self.canvas.coords(self._image_id, left, top)
        self._origin = left, top
        if self._map_position is not None:
            marker_x = left + self._map_position[0] * display_size[0] / image_width
            marker_y = top + self._map_position[1] * display_size[1] / image_height
            radius = 8
            bounds = marker_x - radius, marker_y - radius, marker_x + radius, marker_y + radius
            if getattr(self, "_marker_id", None):
                self.canvas.coords(self._marker_id, *bounds)
            else:
                self._marker_id = self.canvas.create_oval(*bounds, fill="#ff3b30", outline="#ffffff", width=2)
        elif getattr(self, "_marker_id", None):
            self.canvas.delete(self._marker_id)
            self._marker_id = None
