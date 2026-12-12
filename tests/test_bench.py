"""Phase 3J bench tests: simulation, safety boundaries, protocol and records."""

import csv
import json
import time

import pytest
from PySide6.QtWidgets import QApplication

from hp_atp.acquisition.airflow import airflow_formula
from hp_atp.bench import BenchService
from hp_atp.bench.models import BenchState, DeviceKind, SimFault
from hp_atp.bench.protocol import SimulatedCodec, SimulatedPBoard
from hp_atp.bench.service import FanSimulator


def pump(seconds=0.2):
    app = QApplication.instance()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if app:
            app.processEvents()
        time.sleep(0.01)


@pytest.fixture
def bench(tmp_path):
    formula = airflow_formula("sa_fan", "rpm * 2")
    service = BenchService(tmp_path, airflow_provider=lambda kind: (
        formula if kind == DeviceKind.SA_FAN else None, (0, 2000)))
    service.start()
    yield service
    service.close()


def snapshot(service, kind):
    return service.snapshot()[0][kind]


def test_fans_are_independent_and_never_reuse_target_as_feedback(bench):
    bench.connect(DeviceKind.SA_FAN)
    bench.connect(DeviceKind.EA_FAN)
    bench.fan_target(DeviceKind.SA_FAN, 600)
    bench.fan_start(DeviceKind.SA_FAN)
    pump(2.4)
    sa, ea = snapshot(bench, DeviceKind.SA_FAN), snapshot(bench, DeviceKind.EA_FAN)
    assert sa.fan.feedback_rpm is not None and sa.fan.feedback_rpm > 0
    assert sa.fan.airflow_m3h == pytest.approx(sa.fan.feedback_rpm * 2, rel=1e-6)
    assert ea.fan.target_rpm == 0 and ea.fan.feedback_rpm is None
    assert ea.fan.airflow_m3h is None


def test_no_feedback_is_not_substituted(bench):
    bench.connect(DeviceKind.SA_FAN)
    pump(0.3)
    reading = snapshot(bench, DeviceKind.SA_FAN).fan
    assert reading.feedback_rpm is None and reading.valid is False
    assert reading.airflow_m3h is None


def test_step_response_delay_and_freeze(bench):
    fan = FanSimulator(DeviceKind.SA_FAN)
    fan.connect()
    fan.set_target(500)
    fan.start()
    fan.tick(0.1, __import__("datetime").datetime.now(__import__("datetime").UTC))
    assert fan.sent is None  # 800 ms apply delay not elapsed
    pump(1.0)
    bench.connect(DeviceKind.SA_FAN)
    bench.fan_target(DeviceKind.SA_FAN, 500)
    bench.fan_start(DeviceKind.SA_FAN)
    pump(2.2)
    before = snapshot(bench, DeviceKind.SA_FAN).fan.feedback_rpm
    bench.inject(DeviceKind.SA_FAN, SimFault.FREEZE)
    pump(0.6)
    frozen = snapshot(bench, DeviceKind.SA_FAN).fan
    assert frozen.feedback_rpm == pytest.approx(before)
    assert frozen.valid is False and frozen.reason == "bench_feedback_frozen"
    assert frozen.airflow_m3h is None


def test_timeout_disconnect_and_recovery(bench):
    bench.connect(DeviceKind.SA_FAN)
    bench.inject(DeviceKind.SA_FAN, SimFault.TIMEOUT)
    pump(0.4)
    timeout = snapshot(bench, DeviceKind.SA_FAN)
    assert timeout.state == BenchState.COMMUNICATION_ERROR and timeout.fan.feedback_rpm is None
    assert timeout.timeouts == 1
    bench.inject(DeviceKind.SA_FAN, SimFault.NONE)
    pump(0.5)
    assert snapshot(bench, DeviceKind.SA_FAN).state in (BenchState.CONNECTED, BenchState.RUNNING)
    bench.inject(DeviceKind.SA_FAN, SimFault.DISCONNECT)
    pump(0.3)
    assert snapshot(bench, DeviceKind.SA_FAN).fan.feedback_rpm is None
    bench.inject(DeviceKind.SA_FAN, SimFault.NONE)
    pump(0.4)
    assert snapshot(bench, DeviceKind.SA_FAN).connected is True


def test_blocked_service_refuses_actions(bench):
    bench.set_blocked_reason("実験実行中")
    bench.connect(DeviceKind.SA_FAN)
    pump(0.3)
    assert snapshot(bench, DeviceKind.SA_FAN).connected is False
    logs = bench.snapshot()[1]
    assert any("実験実行中" in item.text for item in logs)


def test_pboard_simulated_protocol_is_isolated():
    codec = SimulatedCodec()
    frame = codec.encode("SIM:READ")
    command, details = codec.decode(frame)
    assert command == "SIM:READ" and details["checksum"] is not None
    broken = frame[:2] + bytes((frame[2] ^ 0xFF,)) + frame[3:]
    with pytest.raises(ValueError, match="bench_pboard_checksum_mismatch"):
        codec.decode(broken)
    board = SimulatedPBoard()
    with pytest.raises(OSError):
        board.request("SIM:READ")
    board.connect()
    assert board.identify().startswith("SIM-PBOARD")
    assert board.request("SIM:READ").payload.startswith("ACK=SIM:READ")
    board.fault = "timeout"
    with pytest.raises(TimeoutError):
        board.request("SIM:READ")


def test_bench_records_are_isolated_and_exportable(bench, tmp_path):
    bench.connect(DeviceKind.SA_FAN)
    bench.fan_target(DeviceKind.SA_FAN, 300)
    bench.start_record(DeviceKind.SA_FAN, note="unit")
    pump(0.8)
    bench.stop_record("done")
    pump(0.5)
    sessions = list((tmp_path / "bench").glob("*/samples.csv"))
    assert sessions, "no bench session directory"
    with sessions[0].open(encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) >= 2
    assert rows[0]["source"] == "SIMULATED" and all(row["session_id"] for row in rows)
    assert (sessions[0].parent / "comm.log").exists()
    session = json.loads((sessions[0].parent / "session.json").read_text(encoding="utf-8"))
    assert session["ended_at"] and session["stop_reason"] == "done"
    assert not (tmp_path / "runtime").exists()


def test_connection_dialog_exposes_bench_entry(tmp_path):
    from hp_atp.communication.profiles import ConnectionProfileStore
    from hp_atp.gui.connections import ConnectionDialog

    app = QApplication.instance() or QApplication([])
    store = ConnectionProfileStore(tmp_path / "connections.json")
    dialog = ConnectionDialog(lambda key: key, store)
    try:
        assert dialog.bench_button.isEnabled()
        dialog.bench_button.click()
        app.processEvents()
        assert dialog.result() == ConnectionDialog.bench_requested
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_gui_static_pages_expose_existing_diagnostics(tmp_path):
    app = QApplication.instance() or QApplication([])
    from hp_atp.communication.profiles import AnalogProfile, ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    profiles = ConnectionProfiles(
        flow=AnalogProfile(channel="CH1", low_v=1.0, high_v=5.0, unit="kg/h"))
    service = BenchService(tmp_path)
    dialog = DeviceBenchDialog(lambda key: key, service, profiles, open_logger=lambda: None,
                               open_connections=lambda: None)
    try:
        dialog.show()
        for row in range(dialog.devices.count()):
            if dialog._kind_of(dialog.devices.item(row)) == DeviceKind.FLOW:
                dialog.devices.setCurrentRow(row)
                break
        assert "CH1" in dialog.static_text.text() and "kg/h" in dialog.static_text.text()
        assert not dialog.open_logger_button.isEnabled()
        for row in range(dialog.devices.count()):
            if dialog._kind_of(dialog.devices.item(row)) == DeviceKind.LOGGER:
                dialog.devices.setCurrentRow(row)
                break
        assert dialog.open_logger_button.isEnabled()
        assert "Logger" in dialog.static_text.text()
    finally:
        dialog.close()
        app.processEvents()


def test_gui_text_does_not_claim_real_fan_writes(tmp_path):
    app = QApplication.instance() or QApplication([])
    from hp_atp.communication.profiles import ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    service = BenchService(tmp_path)
    dialog = DeviceBenchDialog(lambda key: key, service, ConnectionProfiles())
    try:
        assert any("実機制御は無効" in child.text() for child in dialog.findChildren(type(dialog.pboard_state))
                   if child.objectName() == "alarmBanner")
        page = dialog.fan_pages[DeviceKind.SA_FAN].w
        assert page["validity"].text() == "—"
    finally:
        dialog.close()
        app.processEvents()


def test_main_window_bench_guard_and_open(tmp_path, monkeypatch):
    from dataclasses import replace

    from PySide6.QtWidgets import QMessageBox

    import hp_atp.gui.main_window as window_module
    from hp_atp.communication.mock_client import MockClient
    from hp_atp.core.config_manager import ConfigManager
    from hp_atp.core.simulation_session import SimulationSession
    from hp_atp.gui.main_window import MainWindow
    from hp_atp.simulation.config import SimulationConfig

    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "records"))
    window = MainWindow(settings, SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        warnings = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
        original = window.recorder
        window.recorder = type("Rec", (), {"state": "recording"})()
        window.open_device_bench()
        assert window.bench is None and warnings
        window.recorder = original

        captured = {}

        class FakeDialog:
            def __init__(self, tr, service, profiles, **kwargs):
                captured["service"] = service
                captured["profiles"] = profiles

            def exec(self):
                return 0

            def deleteLater(self):
                pass

        monkeypatch.setattr(window_module, "DeviceBenchDialog", FakeDialog)
        window.open_device_bench()
        assert window.bench is None
        assert captured["service"]._thread is None
        assert captured["profiles"].logger.protocol == "hioki"
    finally:
        window.close()
        app.processEvents()


def test_gui_shows_independent_fan_readings(tmp_path):
    app = QApplication.instance() or QApplication([])
    from hp_atp.communication.profiles import ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    formula = airflow_formula("sa_fan", "rpm * 2")
    service = BenchService(tmp_path, airflow_provider=lambda kind: (
        formula if kind == DeviceKind.SA_FAN else None, (0, 2000)))
    dialog = DeviceBenchDialog(lambda key: key, service, ConnectionProfiles())
    try:
        dialog.show()
        dialog.devices.setCurrentRow(0)
        page = dialog.fan_pages[DeviceKind.SA_FAN].w
        page["connect"].click()
        pump(0.3)
        page["target"].setValue(400)
        page["apply"].click()
        page["start"].click()
        pump(2.2)
        dialog.refresh()
        sa = dialog.fan_pages[DeviceKind.SA_FAN].w
        assert sa["feedback"].text() not in ("—", "未取得")
        assert sa["airflow"].text() != "—"
        assert dialog.log.rowCount() > 0
        dialog.devices.setCurrentRow(1)
        pump(0.2)
        dialog.refresh()
        ea = dialog.fan_pages[DeviceKind.EA_FAN].w
        assert ea["feedback"].text() == "未取得"
        assert set(dialog.variables) >= {"sa_fan:target", "ea_fan:feedback"}
    finally:
        dialog.close()
        app.processEvents()
