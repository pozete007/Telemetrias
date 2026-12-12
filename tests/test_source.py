from ac_telemetry.source import SimulatorSource


def test_simulator_returns_valid_telemetry() -> None:
    telemetry = SimulatorSource().read()
    assert telemetry.packet_id == 1
    assert 0 <= telemetry.throttle <= 1
    assert telemetry.speed_kmh > 0

