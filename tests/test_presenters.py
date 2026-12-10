from datetime import UTC, datetime
from types import SimpleNamespace

from hp_atp.communication.mock_client import MockClient
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.core.state_machine import SystemState
from hp_atp.gui.presenters import ControlPresenter, StatusPresenter
from hp_atp.simulation.config import SimulationConfig


class Readings:
    def has_fresh_source(self, source, now):
        return False


class Checks:
    def device_snapshot(self):
        return ()


def test_status_presenter_reports_offline_and_simulation_modes():
    presenter = StatusPresenter(lambda key: key, Checks())
    session = SimpleNamespace(
        connected=False, state=SystemState.DISCONNECTED, alarm=None, elapsed=None,
        measurements_fresh=False,
    )
    offline = presenter.snapshot(
        session=session, recorder=SimpleNamespace(state="idle"), recording_error=False,
        circuit_readings=Readings(), now=datetime.now(UTC),
    )
    assert offline.statuses["status"] == ("DISCONNECTED", "neutral")
    assert offline.mode == "mode_offline"
    assert offline.data_status == "data_offline"
    assert offline.footer_text == "mode_offline  ·  data_offline"

    connected = SimpleNamespace(
        connected=True, state=SystemState.RUNNING, alarm=None, elapsed=65.4,
        measurements_fresh=True,
    )
    running = presenter.snapshot(
        session=connected, recorder=SimpleNamespace(state="recording"), recording_error=False,
        circuit_readings=Readings(), now=datetime.now(UTC),
    )
    assert running.mode == "SIMULATION"
    assert running.data_status == "simulated_data"
    assert running.duration == "0:01:05"
    assert running.statuses["record"] == ("recording", "simulation")


def test_control_presenter_formats_manual_values_and_only_new_history():
    time = [0.0]
    session = SimulationSession(MockClient(SimulationConfig.load(), lambda: time[0]))
    presenter = ControlPresenter(lambda key: key)
    try:
        session.connect()
        session.tick()
        session.start()
        session.submit("compressor", 60)
        session.tick()
        snapshot = presenter.snapshot(session=session, manual_control=True)
        assert snapshot.buttons["start"] is False
        assert snapshot.buttons["stop"] is True
        assert snapshot.values["compressor"][1] == "60"
        assert snapshot.history_rows and snapshot.history_rows[0][1] == "compressor"
        assert presenter.snapshot(session=session, manual_control=True).history_rows is None
    finally:
        session.disconnect()
