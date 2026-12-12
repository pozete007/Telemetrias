from ac_telemetry.source import SimulatorSource
from ac_telemetry.laps import LapStore
import json


def test_simulator_returns_valid_telemetry() -> None:
    telemetry = SimulatorSource().read()
    assert telemetry.packet_id == 1
    assert 0 <= telemetry.throttle <= 1
    assert telemetry.speed_kmh > 0


def test_lap_store_persists_multiple_laps_without_overwriting(tmp_path) -> None:
    store = LapStore(tmp_path / "laps.json")
    lap_one = store.start_lap("Vuelta uno")
    store.record({"rpm": 5000, "throttle": 0.8, "brake": 0.1})
    store.finish_lap(int(lap_one["id"]))

    lap_two = store.start_lap("Vuelta dos")
    store.record({"rpm": 6000, "throttle": 0.9, "brake": 0.0})

    reloaded = LapStore(tmp_path / "laps.json")
    laps = reloaded.list_laps()
    assert len(laps) == 2
    assert reloaded.get(int(lap_one["id"]))["samples"][-1]["rpm"] == 5000
    assert reloaded.get(int(lap_two["id"]))["samples"][-1]["rpm"] == 6000
    assert json.loads((tmp_path / "laps.json").read_text(encoding="utf-8"))

