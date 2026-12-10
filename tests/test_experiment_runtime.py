from dataclasses import replace
from threading import Timer
from time import monotonic, sleep

import pytest
from PySide6.QtWidgets import QApplication

from hp_atp.communication.mock_client import MockClient
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.core.state_machine import SystemState
from hp_atp.gui.main_window import MainWindow
from hp_atp.simulation.config import SimulationConfig


@pytest.mark.parametrize(("blocked", "fault", "reason"), [(1, "high", "high"), (3, "hot", "hot"), (5, "sensor", "sensor")])
def test_production_runtime_samples_and_stops_while_gui_is_blocked(tmp_path, blocked, fault, reason):
    app = QApplication.instance() or QApplication([])
    config = replace(SimulationConfig.load(), sample_ms=100)
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "records"))
    window = MainWindow(settings, SimulationSession(MockClient(config)), tmp_path / "refprop.json", background=True)
    window.timer.stop()
    engine = window.engine
    try:
        window.toggle_simulation()
        engine.invoke("control_action", "start", "manual")
        engine.invoke("recorder_start", {"name": "GUI block"}, origin="SIMULATION",
                      monitor_channels={"measurement:high": "High pressure"})
        engine.invoke("setpoint", "compressor", 30.)
        baseline = engine.snapshot["sequence"]
        fault_at = monotonic() + .05
        timer = Timer(.05, lambda: engine.invoke("inject", fault))
        timer.start()
        sleep(blocked)  # The GUI thread cannot process any Qt timer or event.
        timer.join()
        snapshot = engine.snapshot
        assert snapshot["sequence"] >= baseline + int(blocked / .1) - 2
        assert snapshot["session"]["state"] == SystemState.FAULT
        assert snapshot["session"]["alarm"] == reason
        observations = [event[4] for event in engine.take_events()]
        assert observations and any(snapshot["session"]["history"])
        assert engine.model.session.queue == engine.model.session.queue.__class__()
        assert engine.model.session.active is None
        assert monotonic() >= fault_at
        assert snapshot["record"]["state"] == "recording"
    finally:
        window.close()
        app.processEvents()
    assert not engine._thread.is_alive()


def test_real_window_mode_isolation_and_test_input_commands(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json", background=True)
    try:
        window.show()
        window.toggle_simulation()
        window.refresh()
        window.open_protection_test()
        assert window.run_modes.mode == "Test"
        window.protection_test.set_input("high", 11e6)
        with pytest.raises(ValueError, match="start_unavailable"):
            window.submit_setpoint("compressor", 40.)
        window.test_dialog.accept()
        window.refresh()
        assert window.run_modes.mode == "Simulation"
        assert not window.session.connected
        assert window.engine.snapshot["test"] is None
    finally:
        window.close()
        app.processEvents()
