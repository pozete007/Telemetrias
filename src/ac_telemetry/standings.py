"""Live classification shared by the desktop and web views. Times are milliseconds."""
from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .source import Telemetry


SESSION_NAMES = {
    0: "Entrenamientos libres", 1: "Clasificación", 2: "Carrera", 3: "Hotlap",
    4: "Time Attack", 5: "Drift", 6: "Drag",
}
DASH = "—"
TIME_COLORS = {"fastest": "#c196ff", "personal": "#45e596", "slower": "#ffdb54", "missing": "#8592a6"}
COMPOUNDS = {
    "S": ("Blando", "#ff5265", ("soft", "blando")),
    "M": ("Medio", "#ffdb54", ("medium", "medio")),
    "H": ("Duro", "#f3f6fb", ("hard", "duro")),
    "I": ("Intermedio", "#45e596", ("inter", "intermediate", "intermedio")),
    "W": ("Lluvia", "#60a5fa", ("wet", "full wet", "rain", "lluvia")),
}


def compound(name: str | None, short: str | None = None) -> dict:
    name = (name or short or "").strip()
    # A mod can call a street tyre "S". Prefer its full name over the shorthand.
    match = re.fullmatch(r"(.+?)\s*\(([^()]+)\)", name)
    if match:
        name, short = match.groups()
    kind = re.sub(r"^slicks? | slicks?$", "", name.lower())
    for code, (label, color, aliases) in COMPOUNDS.items():
        if name.upper() == code or kind in aliases:
            return {"code": code, "label": label, "color": color}
    return {"code": short or (name if len(name) <= 3 else ""), "label": name or DASH, "color": "#a3afbf"}


def _number(value, minimum=0, maximum=86_400_000):
    if type(value) in (float, int) and minimum <= value < maximum:
        return int(value)
    return None


def lap_time(ms: int | None) -> str:
    if not _number(ms, 1):
        return DASH
    minutes, rest = divmod(ms, 60_000)
    return f"{minutes:02d}:{rest // 1000:02d}.{rest % 1000:03d}"


class StandingsCache:
    """Keep live timing separate from lap samples and from other game sessions."""

    def __init__(self) -> None:
        self._session = None
        self._graphics: dict[str, int] = {}
        self._times: dict[tuple, dict] = {}

    def observe(self, sample: Telemetry) -> None:
        # Graphics can publish a result between two 5 Hz classification reads.
        key = (sample.session, sample.track, sample.track_configuration, sample.car_model)
        if key != self._session:
            self._times.clear()
            self._graphics.clear()
            self._session = key
        if last := _number(sample.i_last_time, 1):
            self._graphics["last"] = last
        if best := _number(sample.i_best_time, 1):
            self._graphics["best"] = best

    def build(self, sample: Telemetry, drivers: list[dict], count: int, origin: str) -> dict:
        self.observe(sample)
        rows = []
        for driver in drivers:
            row = driver.copy()
            if origin == "player":
                row.update(self._graphics)
                rows.append(row)
                continue
            key = (origin, row["id"], row.get("driver"))
            times = self._times.setdefault(key, {})
            for field in ("last", "best"):
                if ms := _number(row.get(field), 1):
                    times[field] = ms
                    if field == "last":
                        times["valid"] = row.get("valid")
                else:
                    row[field] = times.get(field)
                    if field == "last":
                        row["valid"] = times.get("valid")
                    if row["id"] == 0 and not row[field]:
                        row[field] = self._graphics.get(field)
            rows.append(row)
        return build_standings(sample, rows, count, origin)


def _time(ms, personal, absolute, valid=True, sector=False):
    if not ms:
        return {"text": DASH, "tone": "missing"}
    tone = "slower"
    if valid and ms == absolute:
        tone = "fastest"
    elif valid and ms == personal:
        tone = "personal"
    elif personal is None:
        tone = "missing"
    text = f"{ms / 1000:.3f}" if sector and ms < 60_000 else lap_time(ms)
    return {"text": text, "tone": tone}


def _splits(values, count):
    values = values if isinstance(values, list) else []
    return [_number(values[i], 1) if i < len(values) else None for i in range(count)]


def _gap(ms):
    return f"+{ms / 1000:.3f}" if _number(ms) is not None else DASH


def build_standings(sample: Telemetry, drivers: list[dict], count: int, origin: str) -> dict:
    """Rank valid personal bests or preserve race positions, including holes in the feed."""
    count = _number(count, 1, 65) or 3
    ranked = sample.session in (0, 1, 3) and origin != "player"
    entries = []
    for driver in drivers:
        current = _splits(driver.get("current"), count)
        last = _splits(driver.get("sectors"), count)
        records = _splits(driver.get("records"), count)
        shown = []
        for i in range(count):
            value = current[i] or last[i]
            valid = driver.get("current_valid" if current[i] else "valid")
            if valid is True and value:
                records[i] = min(records[i] or value, value)
            shown.append((value, valid is not False))
        entries.append(dict(driver, best=_number(driver.get("best"), 1),
                            position=_number(driver.get("position"), 1, 10001),
                            shown=shown, records=records))

    entries.sort(key=lambda d: (d["position"] or math.inf, d["id"]))
    if ranked:
        entries.sort(key=lambda d: d["best"] or math.inf)
    absolute = min((d["best"] for d in entries if d["best"]), default=None)
    split_bests = [min((v for v in column if v), default=None) for column in zip(*(d["records"] for d in entries))]
    if origin == "player":
        # The player's PB alone does not establish a session record.
        absolute = None
        split_bests = [None] * count
    rows = []
    for index, d in enumerate(entries):
        best = d["best"]
        pos = d["position"]
        gap = interval = None
        if ranked:
            pos = index + 1 if best else None
            if index and best:
                gap = best - absolute
                interval = best - entries[index - 1]["best"]
        elif sample.session == 2 and pos and pos > 1:
            gap, interval = d.get("gap"), d.get("interval")
        times = [_time(value, d["records"][i], split_bests[i], valid, sector=True)
                 for i, (value, valid) in enumerate(d["shown"])]
        times.append(_time(_number(d.get("last"), 1), best, absolute, d.get("valid") is not False))
        times.append(_time(best, best, absolute))
        rows.append({
            "player": d["id"] == 0, "position": pos, "driver": d.get("driver") or DASH,
            "car": d.get("car") or DASH, "tyre": compound(d.get("tyre"), d.get("short")),
            "age": _number(d.get("age")), "laps": _number(d.get("laps")),
            "times": times, "gap": _gap(gap), "interval": _gap(interval),
            "state": {"pit": "Boxes", "track": "En pista", "retired": "Retirado"}.get(d.get("state"), DASH),
        })
    columns = ["POS", "PILOTO", "COCHE", "NEUMÁTICO", "EDAD", "VUELTAS",
               *(f"S{i + 1}" for i in range(count)), "ÚLTIMA", "MEJOR", "GAP", "INT", "ESTADO"]
    session = SESSION_NAMES.get(sample.session, DASH)
    detail = "Solo tu coche · Conecta ACTiming para ver la parrilla" if origin == "player" else (
        "1 piloto" if len(rows) == 1 else f"{len(rows)} pilotos")
    title = "  ·  ".join(filter(None, (session, sample.track.replace("_", " ").upper(), detail)))
    return {"title": title, "source": origin, "sectors": count, "columns": columns, "rows": rows}


# Sample field with established times, so the table is useful even on the first out-lap.
_FIELD = (
    ("Lucía Sanz", "Porsche 911 GT3 R", "Soft", 25143),
    ("Ari Costa", "Audi R8 LMS", "Medium", 25212),
    ("Leo Vidal", "AMG GT3", "Hard", 25448),
    ("Emma Silva", "BMW Z4 GT3", "Soft", 25631),
    ("Nora León", "McLaren 650S GT3", "Intermediate", 26252),
    ("Hugo Cruz", "Lamborghini Huracán", "Wet", 26583),
    ("Vera Ríos", "Lotus Evora", "Semi-Slicks (SM)", 27190),
    ("Ian Soto", "Nissan GT-R GT3", "Hard", 27912),
    ("Max Soler", "Audi R8 LMS", "Medium", 28500),
)


def simulated_standings(sample: Telemetry, elapsed: float, lap_ms: int, cache: StandingsCache) -> dict:
    def sectors(ms, seed):
        if not ms:
            return []
        a, b = ms // 3 + seed * 31, ms // 3 - seed * 39
        return [a, b, ms - a - b]

    current = sectors(lap_ms, 0)[:int(sample.normalized_car_position * 3)]
    player = dict(id=0, driver="Álex Vega", car="Ferrari 488 GT3", tyre=sample.tyre_compound,
                  laps=sample.completed_laps, age=sample.completed_laps, state="track",
                  last=sample.i_last_time, best=sample.i_best_time,
                  current=current, current_valid=True,
                  sectors=sectors(sample.i_last_time, 0), records=sectors(sample.i_best_time, 0))
    # Distances in laps let the field change order without reversing completed laps.
    field = [(sample.completed_laps + sample.normalized_car_position, player)]
    for i, (name, car, tyre, pace) in enumerate(_FIELD, 1):
        retired = i == len(_FIELD)
        pit = i == 7 and elapsed < 9
        running = 0 if retired else max(0, elapsed - (9 if i == 7 else 0))
        # Some opponents have already set a time, others are starting their out-lap.
        start = 1 if i == 7 else (1 if i <= 4 else 0) + (5 - i) * 0.035
        distance = start + running * 1000 / pace + 0.045 * math.sin(running / 3 + i)
        distance = max(0, distance)
        laps = int(distance)
        finished = sample.number_of_laps and laps >= sample.number_of_laps
        if finished:
            laps = sample.number_of_laps
        best = pace - 120 * (laps - 1) if laps else 0
        last = best if laps <= 1 or laps % 2 == i % 2 else best + 370
        current = sectors((best or pace) + (i % 3 - 1) * 270, i)
        completed_sectors = 0 if retired or pit or finished else int((distance - laps) * 3)
        switched = i == 7 and elapsed >= 9
        row = dict(id=i, driver=name, car=car, tyre="Street (ST)" if switched else tyre,
                   state="retired" if retired else "pit" if pit else "track",
                   laps=laps, age=laps - int(switched), best=best, last=last,
                   current=current[:completed_sectors], current_valid=True,
                   sectors=sectors(last, i), records=sectors(best, i))
        field.append((distance, row))
    field.sort(key=lambda pair: pair[0], reverse=True)
    for index, (distance, driver) in enumerate(field):
        driver["position"] = index + 1
        if index and driver["state"] != "retired":
            driver["gap"] = round((field[0][0] - distance) * lap_ms)
            driver["interval"] = round((field[index - 1][0] - distance) * lap_ms)
    return cache.build(sample, [row for _, row in field], 3, "simulate")
