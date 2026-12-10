from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from hp_atp.acquisition.circuit_readings import CircuitReadings
from hp_atp.acquisition.registry import MeasurementRegistry
from hp_atp.core.config_manager import ConfigError
from hp_atp.simulation.config import load_channels
from hp_atp.core.run_mode import RunMode, RunModeManager
from hp_atp.models.measurement import DataSource, Measurement, RunOrigin
from hp_atp.storage.circuit_layout import SensorBinding


def test_registry_binding_round_trip_duplicate_and_expiry(tmp_path):
    channels = load_channels()
    registry = MeasurementRegistry(tmp_path / "measurements.json", channels, str)
    registry.load()
    high, low = registry.items[:2]
    binding = SensorBinding("high", "logger", input_channel="CH1_1", input_unit="MPa", scale=1e6)
    registry.set_item(replace(high, binding=binding, period=0.5))
    with pytest.raises(ConfigError, match="duplicate"):
        registry.set_item(replace(low, binding=replace(binding, display_channel="low")))
    with pytest.raises(ConfigError, match="units"):
        registry.set_item(replace(low, binding=replace(binding, input_channel="CH1_2", input_unit="K")))
    registry.save()
    registry.read(registry.path)
    assert registry.items[0].period == 0.5
    readings = CircuitReadings(channels)
    now = datetime.now(UTC)
    readings.set_device_value("logger", "", "CH1_1", 2.5, "MPa", now, 1)
    virtual = Measurement("high", now, 1, "Pa", RunOrigin.SIMULATION, DataSource.SIMULATED)
    view = registry.view()
    actual = readings.resolve(view, {"high": virtual}, False, now)
    assert actual["high"].value_si == 2.5e6
    assert readings.resolve(view, {"high": virtual}, True, now)["high"].value_si == 1
    effective = readings.with_test_inputs(view, actual, {"high": (3e6, now)})
    assert effective["high"].source == DataSource.TEST_INPUT
    assert actual["high"].value_si == 2.5e6
    assert readings.resolve(view, {"high": virtual}, False, now + timedelta(seconds=2))["high"].invalid_reason == "stale"


def test_mode_transition_clears_before_publishing_and_fails_closed():
    manager = RunModeManager()
    operations = []
    manager.switch(RunMode.HARDWARE, stop_recording=lambda: operations.append("recording"),
                   disconnect=lambda: operations.append("disconnect"), clear=lambda: operations.append(manager.mode))
    assert operations == ["recording", "disconnect", RunMode.SIMULATION]
    assert manager.mode == RunMode.HARDWARE

    def fail():
        raise OSError("Cannot finalize recording")

    with pytest.raises(OSError):
        manager.switch(RunMode.TEST, stop_recording=fail, disconnect=lambda: None, clear=lambda: None)
    assert manager.mode == RunMode.HARDWARE


def test_hardware_and_test_modes_cannot_authorize_control(tmp_path):
    from PySide6.QtWidgets import QApplication

    from hp_atp.communication.mock_client import MockClient
    from hp_atp.core.config_manager import ConfigManager
    from hp_atp.core.simulation_session import SimulationSession
    from hp_atp.gui.main_window import MainWindow
    from hp_atp.simulation.config import SimulationConfig

    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "records"))
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(settings, session, tmp_path / "refprop.json")
    try:
        assert window.active_circuit is None
        assert window.home.row_ids
        window.toggle_simulation()
        window.refresh()
        assert window.monitor_frame["measurement:high"].source == "SIMULATED"
        window.experiment.fields["name"].setText("Without schematic")
        window.experiment.start()
        assert window.recorder.state == "recording"
        window.switch_run_mode(RunMode.HARDWARE)
        window.refresh()
        assert window.recorder.state == "idle"
        assert not session.connected
        assert window.monitor_frame["measurement:high"].value is None
        assert not window.control_output_allowed("compressor", 10)
        window.open_protection_test()
        assert window.run_modes.mode == RunMode.TEST
        assert not window.experiment.can_start()
        assert not window.control_output_allowed("compressor", 10)
        window.test_dialog.reject()
        assert window.run_modes.mode == RunMode.HARDWARE
    finally:
        window.close()
        app.processEvents()
