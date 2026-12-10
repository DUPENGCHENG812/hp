from datetime import UTC, datetime
from uuid import uuid4

from hp_atp.communication.devices import DeviceManager, LinkState
from hp_atp.communication.instrument_adapters import SimulatedBoard, SimulatedMeter
from hp_atp.communication.mock_client import MockClient
from hp_atp.communication.profiles import ConnectionProfiles
from hp_atp.models.command import CommandRequest
from hp_atp.simulation.config import SimulationConfig


def test_separate_board_and_meter_simulators_preserve_semantics():
    profiles = ConnectionProfiles()
    stamp = datetime.now(UTC)
    elapsed = [0.]
    client = MockClient(SimulationConfig.load(), clock=lambda: elapsed[0], utcnow=lambda: stamp)
    client.connect()
    client.set_running(True)
    board = SimulatedBoard(profiles.boards[0], client)
    meter = SimulatedMeter(profiles.meter, {"active_power": (1150., "W")}, lambda: stamp)
    power = meter.read()["active_power"]
    assert power.value == 1150 and power.received_at == stamp
    assert power.measured_at is None
    request = CommandRequest(uuid4(), "compressor", 25., stamp)
    board.send(request)
    board.cancel()
    elapsed[0] = 10.
    client.advance()
    assert [(event.request_id, str(event.status)) for event in board.updates()] == [(request.request_id, "CANCELLED")]
    assert "compressor" in board.feedback()
    manager = DeviceManager()
    manager.configure_passive(profiles)
    assert manager.snapshot("meter").state == LinkState.UNCONFIGURED
    assert manager.snapshot(f"board:{profiles.boards[0].identifier}").state == LinkState.UNCONFIGURED
