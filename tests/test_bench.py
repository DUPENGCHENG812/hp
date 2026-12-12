"""Phase 3J bench tests: simulation, safety boundaries, protocol and records."""

import csv
import json
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication

from hp_atp.acquisition.airflow import airflow_formula
from hp_atp.bench import BenchService
from hp_atp.bench.models import BenchState, DeviceKind, SimFault
from hp_atp.bench.protocol import SimulatedCodec, SimulatedPBoard
from hp_atp.bench.service import FanSimulator


def wait_until(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        pump(0.05)
    return predicate()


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
        flow=AnalogProfile(channel="CH1", low_v=1.0, high_v=5.0, low_flow=0.0, high_flow=100.0, unit="kg/h"))
    service = BenchService(tmp_path, profiles=profiles)
    dialog = DeviceBenchDialog(lambda key: key, service, profiles, open_logger=lambda: None,
                               open_connections=lambda: None)
    try:
        dialog.show()
        for row in range(dialog.devices.count()):
            if dialog._kind_of(dialog.devices.item(row)) == DeviceKind.FLOW:
                dialog.devices.setCurrentRow(row)
                break
        pump(0.5)
        dialog.refresh()
        assert dialog.flow_labels["channel"].text() == "CH1"
        assert dialog.flow_labels["unit"].text() == "kg/h"
        assert dialog.flow_labels["value"].text() != "未取得"
        assert not dialog.open_logger_button.isEnabled()
        for row in range(dialog.devices.count()):
            if dialog._kind_of(dialog.devices.item(row)) == DeviceKind.LOGGER:
                dialog.devices.setCurrentRow(row)
                break
        pump(0.2)
        dialog.refresh()
        assert dialog.open_logger_button.isEnabled()
        assert "HIOKI" in dialog.static_text.text()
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


def test_target_before_start_does_not_drive_fan():
    fan = FanSimulator(DeviceKind.SA_FAN)
    fan.connect()
    fan.set_target(600)
    now = __import__("datetime").datetime.now(__import__("datetime").UTC)
    for _ in range(10):
        fan.tick(0.1, now)
    assert fan.feedback is None and fan.sent is None and fan.acknowledged is False
    assert fan.run_requested is False
    fan.start()
    fan.pending_since = 0
    fan.tick(0.2, now)
    assert fan.sent == 600 and fan.acknowledged is True
    for _ in range(20):
        fan.tick(0.1, now)
    assert fan.feedback is not None and fan.feedback > 0


def test_timeout_reset_requires_explicit_restart():
    fan = FanSimulator(DeviceKind.SA_FAN)
    fan.connect()
    fan.set_target(500)
    fan.start()
    fan.pending_since = 0
    for _ in range(20):
        fan.tick(0.1, __import__("datetime").datetime.now(__import__("datetime").UTC))
    assert fan.feedback and fan.feedback > 0
    fan.inject(SimFault.TIMEOUT)
    fan.tick(0.1, __import__("datetime").datetime.now(__import__("datetime").UTC))
    assert fan.connected is False and fan.feedback is None
    fan.inject(SimFault.NONE)
    fan.tick(0.1, __import__("datetime").datetime.now(__import__("datetime").UTC))
    assert fan.connected is True and fan.feedback is None
    assert fan.sent is None and fan.acknowledged is False and fan.run_requested is False
    fan.start()
    assert fan.sent is None and fan.acknowledged is False


def test_disconnect_reset_requires_explicit_restart():
    fan = FanSimulator(DeviceKind.SA_FAN)
    fan.connect()
    fan.set_target(400)
    fan.start()
    fan.pending_since = 0
    fan.tick(0.2, __import__("datetime").datetime.now(__import__("datetime").UTC))
    fan.inject(SimFault.DISCONNECT)
    assert fan.feedback is None and fan.connected is False
    fan.inject(SimFault.NONE)
    fan.tick(0.2, __import__("datetime").datetime.now(__import__("datetime").UTC))
    assert fan.connected is True and fan.feedback is None
    assert fan.run_requested is False and fan.sent is None


def test_fault_reset_clears_feedback_and_waits_for_start():
    fan = FanSimulator(DeviceKind.SA_FAN)
    fan.connect()
    fan.set_target(700)
    fan.start()
    fan.pending_since = 0
    for _ in range(20):
        fan.tick(0.1, __import__("datetime").datetime.now(__import__("datetime").UTC))
    assert fan.feedback and fan.feedback > 0
    fan.inject(SimFault.FAULT)
    assert fan.feedback is None
    fan.inject(SimFault.NONE)
    now = __import__("datetime").datetime.now(__import__("datetime").UTC)
    for _ in range(10):
        fan.tick(0.1, now)
    assert fan.feedback is None and fan.run_requested is False
    fan.start()
    fan.pending_since = 0
    fan.tick(0.2, now)
    assert fan.sent == 700


def test_stop_allows_deceleration_and_old_ack_is_not_reused():
    fan = FanSimulator(DeviceKind.SA_FAN)
    fan.connect()
    fan.set_target(600)
    fan.start()
    fan.pending_since = 0
    for _ in range(10):
        fan.tick(0.1, __import__("datetime").datetime.now(__import__("datetime").UTC))
    assert fan.acknowledged is True
    fan.stop()
    assert fan.acknowledged is False and fan.sent is None
    speed = fan.feedback
    fan.tick(0.1, __import__("datetime").datetime.now(__import__("datetime").UTC))
    assert fan.feedback is not None and 0 <= fan.feedback < speed
    fan.set_target(900)
    fan.start()
    assert fan.acknowledged is False and fan.sent is None
    fan.pending_since = 0
    fan.tick(0.1, __import__("datetime").datetime.now(__import__("datetime").UTC))
    assert fan.acknowledged is True and fan.sent == 900


def test_freeze_keeps_value_invalid_and_keeps_last_success_separate():
    fan = FanSimulator(DeviceKind.SA_FAN)
    fan.connect()
    fan.set_target(300)
    fan.start()
    fan.pending_since = 0
    for _ in range(10):
        fan.tick(0.1, __import__("datetime").datetime.now(__import__("datetime").UTC))
    reading = fan.reading(airflow_m3h=99)
    assert reading.valid is True and reading.airflow_m3h == 99
    last_success = reading.last_success_at
    fan.inject(SimFault.FREEZE)
    later = __import__("datetime").datetime.now(__import__("datetime").UTC)
    fan.tick(0.1, later)
    frozen = fan.reading(airflow_m3h=99)
    assert frozen.valid is False and frozen.airflow_m3h is None
    assert frozen.feedback_rpm == pytest.approx(reading.feedback_rpm)
    assert frozen.refreshed_at is not None and frozen.last_success_at == last_success


def test_record_metadata_parameters_and_events(bench, tmp_path):
    bench.connect(DeviceKind.SA_FAN)
    bench.start_record(DeviceKind.SA_FAN, note="metadata", parameters={"airflow_formula": "rpm * 2",
                                                                     "airflow_range": [0, 2000]})
    pump(0.3)
    bench.inject(DeviceKind.SA_FAN, SimFault.TIMEOUT)
    pump(0.3)
    bench.stop_record("faulted")
    pump(0.4)
    data = json.loads(next((tmp_path / "bench").glob("*/session.json")).read_text(encoding="utf-8"))
    assert data["parameters"]["airflow_formula"] == "rpm * 2"
    assert data["config_version"].startswith("phase3j")
    assert data["ended_at"] and data["stop_reason"] == "faulted"
    assert any("fault" in event["text"] for event in data["events"])


def test_gui_export_success_and_failure(bench, tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    from PySide6.QtWidgets import QMessageBox

    from hp_atp.communication.profiles import ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    bench.start_record(DeviceKind.SA_FAN, note="export")
    pump(0.3)
    bench.stop_record("export")
    pump(0.4)
    dialog = DeviceBenchDialog(lambda key: key, bench, ConnectionProfiles())
    try:
        dialog.devices.setCurrentRow(0)
        page = dialog.fan_pages[DeviceKind.SA_FAN]
        dialog.refresh_sessions(DeviceKind.SA_FAN, page)
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
        target = tmp_path / "exported.csv"
        monkeypatch.setattr("hp_atp.gui.device_bench.QFileDialog.getSaveFileName",
                            lambda *args, **kwargs: (str(target), "CSV (*.csv)"))
        dialog.export_record(DeviceKind.SA_FAN, page, "csv")
        assert target.is_file() and target.stat().st_size > 0
        assert "書き出しました" in page.w["message"].text()
        bad = tmp_path / "directory.csv"
        bad.mkdir()
        monkeypatch.setattr("hp_atp.gui.device_bench.QFileDialog.getSaveFileName",
                            lambda *args, **kwargs: (str(bad), "CSV (*.csv)"))
        dialog.export_record(DeviceKind.SA_FAN, page, "csv")
        assert "失敗" in page.w["message"].text()
    finally:
        dialog.close()
        app.processEvents()


def test_reject_releases_service(bench):
    app = QApplication.instance() or QApplication([])
    from hp_atp.communication.profiles import ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    dialog = DeviceBenchDialog(lambda key: key, bench, ConnectionProfiles())
    dialog.show()
    bench.connect(DeviceKind.SA_FAN)
    pump(0.3)
    dialog.reject()
    app.processEvents()
    assert bench._closed is True and bench._thread is None


def test_main_window_real_bench_dialog_closes(tmp_path):
    from dataclasses import replace

    from PySide6.QtCore import QTimer

    from hp_atp.communication.mock_client import MockClient
    from hp_atp.core.config_manager import ConfigManager
    from hp_atp.core.simulation_session import SimulationSession
    from hp_atp.gui.device_bench import DeviceBenchDialog
    from hp_atp.gui.main_window import MainWindow
    from hp_atp.simulation.config import SimulationConfig

    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "records"))
    window = MainWindow(settings, SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        QTimer.singleShot(400, lambda: [dialog.close() for dialog in window.findChildren(DeviceBenchDialog)])
        window.open_device_bench()
        app.processEvents()
        from PySide6.QtCore import QEvent

        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert window.bench is None
        assert not window.findChildren(DeviceBenchDialog)
    finally:
        window.close()
        app.processEvents()


class FailingCsvWriter:
    def writerow(self, row):
        raise OSError("disk full (injected)")

    def writerows(self, rows):
        raise OSError("disk full (injected)")


def test_record_write_failure_keeps_service_alive(bench, tmp_path):
    bench.connect(DeviceKind.SA_FAN)
    bench.start_record(DeviceKind.SA_FAN, note="fail")
    pump(0.4)
    bench._writer = FailingCsvWriter()
    pump(0.8)
    status = bench.record_status()
    assert status["state"] == "failed"
    assert "disk full" in status["error"]
    assert bench._thread is not None and bench._thread.is_alive()
    bench.stop_record("after failure")
    pump(0.4)
    assert bench._thread.is_alive()
    bench.start_record(DeviceKind.SA_FAN, note="retry")
    assert wait_until(lambda: bench.record_status()["state"] == "recording")
    bench.stop_record("retry done")
    pump(0.4)
    assert bench.record_status()["state"] in ("stopped", "failed")


def test_record_start_failure_is_reported_and_retryable(bench, tmp_path):
    blocker = tmp_path / "bench"
    blocker.write_text("not a directory", encoding="utf-8")
    bench.start_record(DeviceKind.SA_FAN, note="should fail")
    assert wait_until(lambda: bench.record_status()["state"] == "failed")
    status = bench.record_status()
    assert status["state"] == "failed" and status["error"]
    assert bench._thread is not None and bench._thread.is_alive()
    blocker.unlink()
    bench.start_record(DeviceKind.SA_FAN, note="retry")
    assert wait_until(lambda: bench.record_status()["state"] == "recording")
    bench.stop_record("done")
    pump(0.4)


def test_sa_record_ignores_ea_events(bench, tmp_path):
    bench.connect(DeviceKind.SA_FAN)
    bench.start_record(DeviceKind.SA_FAN, note="isolation")
    pump(0.3)
    bench.connect(DeviceKind.EA_FAN)
    bench.fan_target(DeviceKind.EA_FAN, 300)
    bench.fan_start(DeviceKind.EA_FAN)
    pump(0.6)
    bench.stop_record("done")
    pump(0.5)
    directory = next((tmp_path / "bench").glob("*/session.json")).parent
    data = json.loads((directory / "session.json").read_text(encoding="utf-8"))
    assert data["events"]
    assert all(event["device"] == "sa_fan" for event in data["events"])
    log = (directory / "comm.log").read_text(encoding="utf-8")
    assert "ea_fan" not in log


def test_blocked_allows_stop_but_rejects_ordinary_commands(bench):
    bench.connect(DeviceKind.SA_FAN)
    bench.fan_target(DeviceKind.SA_FAN, 500)
    bench.fan_start(DeviceKind.SA_FAN)
    pump(2.2)
    bench.set_blocked_reason("実験実行中")
    bench.fan_target(DeviceKind.SA_FAN, 800)
    bench.fan_start(DeviceKind.SA_FAN)
    pump(0.4)
    assert snapshot(bench, DeviceKind.SA_FAN).connected is True
    assert snapshot(bench, DeviceKind.SA_FAN).fan.target_rpm == pytest.approx(500)
    logs = bench.snapshot()[1]
    assert any("blocked" in item.text for item in logs)
    bench.fan_stop(DeviceKind.SA_FAN)
    pump(0.4)
    assert snapshot(bench, DeviceKind.SA_FAN).fan.run_requested is False


def test_stale_requests_are_dropped_per_device(bench):
    bench.connect(DeviceKind.SA_FAN)
    bench.fan_target(DeviceKind.SA_FAN, 300)
    bench.fan_start(DeviceKind.SA_FAN)
    pump(0.4)
    bench._commands.put(("target", (DeviceKind.SA_FAN,), 0, bench._block_epoch))
    bench._device_epoch[DeviceKind.SA_FAN] = 7
    pump(0.4)
    assert snapshot(bench, DeviceKind.SA_FAN).fan.target_rpm == pytest.approx(300)
    assert any("stale request dropped" in item.text for item in bench.snapshot()[1])


def test_sa_stop_does_not_cancel_ea_requests(bench):
    bench.fan_start(DeviceKind.SA_FAN)
    bench.fan_stop(DeviceKind.SA_FAN)
    bench.connect(DeviceKind.EA_FAN)
    bench.fan_target(DeviceKind.EA_FAN, 500)
    bench.fan_start(DeviceKind.EA_FAN)
    pump(3.0)
    sa, ea = snapshot(bench, DeviceKind.SA_FAN), snapshot(bench, DeviceKind.EA_FAN)
    assert sa.fan.run_requested is False
    assert ea.connected is True
    assert ea.fan.target_rpm == pytest.approx(500)
    assert ea.fan.feedback_rpm is not None and ea.fan.feedback_rpm > 0
    logs = [item.text for item in bench.snapshot()[1]]
    assert not any("stale request dropped (device epoch)" in text for text in logs)


def test_duplicate_start_is_rejected(bench):
    bench.connect(DeviceKind.SA_FAN)
    bench.fan_start(DeviceKind.SA_FAN)
    bench.fan_start(DeviceKind.SA_FAN)
    pump(0.5)
    logs = [item.text for item in bench.snapshot()[1]]
    assert any("bench_already_running" in text for text in logs)


def test_single_read_does_not_advance_physics(bench):
    bench.connect(DeviceKind.SA_FAN)
    bench.fan_target(DeviceKind.SA_FAN, 400)
    bench.fan_start(DeviceKind.SA_FAN)
    pump(2.0)
    fan = bench.fans[DeviceKind.SA_FAN]
    before = fan.feedback
    bench._cmd_read_once(DeviceKind.SA_FAN)
    assert fan.feedback == before


def test_continuous_read_period_and_stop(bench):
    bench.connect(DeviceKind.SA_FAN)
    bench.fan_target(DeviceKind.SA_FAN, 300)
    bench.start_continuous(DeviceKind.SA_FAN, 0.2)
    pump(1.1)
    device = snapshot(bench, DeviceKind.SA_FAN)
    assert device.continuous is True and device.reads >= 2
    assert device.read_interval_s is not None
    count = device.reads
    bench.stop_continuous(DeviceKind.SA_FAN)
    pump(0.5)
    assert snapshot(bench, DeviceKind.SA_FAN).reads == count


def test_close_during_record_releases_files(bench, tmp_path):
    bench.connect(DeviceKind.SA_FAN)
    bench.start_record(DeviceKind.SA_FAN, note="close")
    pump(0.6)
    bench.close()
    sessions = list((tmp_path / "bench").glob("*/session.json"))
    assert sessions
    data = json.loads(sessions[0].read_text(encoding="utf-8"))
    assert data["ended_at"] and data["stop_reason"] == "closed"
    assert sessions[0].with_name("samples.csv").exists()


def test_sessions_in_same_second_do_not_collide(tmp_path):
    service = BenchService(tmp_path)
    service.start()
    try:
        service.start_record(DeviceKind.SA_FAN, note="one")
        pump(0.2)
        service.stop_record("one")
        pump(0.3)
        service.start_record(DeviceKind.SA_FAN, note="two")
        pump(0.2)
        service.stop_record("two")
        pump(0.3)
        directories = [path for path in (tmp_path / "bench").iterdir()]
        assert len(directories) == 2
        assert len({path.name for path in directories}) == 2
    finally:
        service.close()


def test_sessions_are_filtered_per_device(tmp_path):
    app = QApplication.instance() or QApplication([])
    from hp_atp.communication.profiles import ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    service = BenchService(tmp_path)
    service.start()
    try:
        service.start_record(DeviceKind.SA_FAN, note="sa")
        pump(0.2)
        service.stop_record("sa")
        pump(0.3)
        service.start_record(DeviceKind.EA_FAN, note="ea")
        pump(0.2)
        service.stop_record("ea")
        pump(0.3)
        dialog = DeviceBenchDialog(lambda key: key, service, ConnectionProfiles())
        sa = [data["device"] for _, data in dialog._sessions(DeviceKind.SA_FAN)]
        ea = [data["device"] for _, data in dialog._sessions(DeviceKind.EA_FAN)]
        assert sa == ["sa_fan"] and ea == ["ea_fan"]
        dialog.close()
        app.processEvents()
    finally:
        service.close()


def test_gui_buttons_follow_backend_block(bench):
    app = QApplication.instance() or QApplication([])
    from hp_atp.communication.profiles import ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    dialog = DeviceBenchDialog(lambda key: key, bench, ConnectionProfiles())
    try:
        dialog.devices.setCurrentRow(0)
        bench.connect(DeviceKind.SA_FAN)
        pump(0.3)
        dialog.refresh()
        page = dialog.fan_pages[DeviceKind.SA_FAN].w
        assert page["start"].isEnabled() is True
        bench.set_blocked_reason("実験実行中")
        pump(0.2)
        dialog.refresh()
        assert page["start"].isEnabled() is False
        assert page["apply"].isEnabled() is False
        assert page["stop"].isEnabled() is True
        assert page["disconnect"].isEnabled() is True
    finally:
        dialog.close()
        app.processEvents()


def test_gui_export_rejects_other_device_record(bench, tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    from PySide6.QtWidgets import QMessageBox

    from hp_atp.communication.profiles import ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    bench.start_record(DeviceKind.SA_FAN, note="sa")
    pump(0.3)
    bench.stop_record("sa")
    pump(0.3)
    dialog = DeviceBenchDialog(lambda key: key, bench, ConnectionProfiles())
    try:
        dialog.devices.setCurrentRow(0)
        page = dialog.fan_pages[DeviceKind.SA_FAN].w
        ea_dir = tmp_path / "bench" / "fake-ea"
        ea_dir.mkdir()
        (ea_dir / "session.json").write_text(json.dumps(
            {"device": "ea_fan", "device_name": "EA", "model": "EA", "session_id": "fake",
             "started_at": "2026-01-01T00:00:00+00:00"}), encoding="utf-8")
        page["sessions"].clear()
        page["sessions"].addItem("fake", str(ea_dir))
        dialog.export_record(DeviceKind.SA_FAN, dialog.fan_pages[DeviceKind.SA_FAN], "csv")
        assert "別デバイス" in page["message"].text()
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
        target = tmp_path / "out.csv"
        monkeypatch.setattr("hp_atp.gui.device_bench.QFileDialog.getSaveFileName",
                            lambda *args, **kwargs: (str(target), "CSV (*.csv)"))
        dialog.export_record(DeviceKind.SA_FAN, dialog.fan_pages[DeviceKind.SA_FAN], "csv")
        assert "別デバイス" in page["message"].text()
    finally:
        dialog.close()
        app.processEvents()


def test_pboard_connect_is_rejected_when_blocked(bench):
    bench.set_blocked_reason("実験実行中")
    bench.connect(DeviceKind.PBOARD)
    bench.pboard_request("SIM:READ")
    pump(0.3)
    assert bench.pboard_connected is False
    assert any("blocked" in item.text for item in bench.snapshot()[1])
    assert "blocked" in bench.last_rejection(DeviceKind.PBOARD)[1]


def test_latest_target_wins_and_is_sent_once(bench):
    bench.connect(DeviceKind.SA_FAN)
    bench.fan_start(DeviceKind.SA_FAN)
    for value in (100, 200, 300):
        bench.fan_target(DeviceKind.SA_FAN, value)
    pump(0.4)
    assert snapshot(bench, DeviceKind.SA_FAN).fan.target_rpm == pytest.approx(300)
    targets = [item for item in bench.snapshot()[1] if item.text.startswith("target ")]
    assert len(targets) <= 2


def test_flow_requires_user_calibration(bench, tmp_path):
    from hp_atp.communication.profiles import AnalogProfile, ConnectionProfiles

    configured = BenchService(tmp_path / "configured", profiles=ConnectionProfiles(
        flow=AnalogProfile(channel="CH1", low_v=1.0, high_v=5.0, low_flow=10.0, high_flow=110.0, unit="kg/h")))
    configured.start()
    try:
        pump(0.3)
        flow = configured.snapshot()[0][DeviceKind.FLOW].serial
        assert flow["valid"] is True and flow["value"] == pytest.approx(60.0)
        assert flow["channel"] == "CH1" and flow["source"] == "SIMULATED"
    finally:
        configured.close()
    unconfigured = BenchService(tmp_path / "unconfigured", profiles=ConnectionProfiles())
    unconfigured.start()
    try:
        pump(0.3)
        flow = unconfigured.snapshot()[0][DeviceKind.FLOW].serial
        assert flow["valid"] is False and flow["value"] is None
    finally:
        unconfigured.close()


def test_manual_flow_voltage_calibration_limits(tmp_path):
    from hp_atp.communication.profiles import AnalogProfile, ConnectionProfiles

    service = BenchService(tmp_path, profiles=ConnectionProfiles(
        flow=AnalogProfile(channel="CH1", low_v=1.0, high_v=5.0, low_flow=10.0, high_flow=110.0, unit="kg/h")))
    service.start()
    try:
        for voltage, expected in ((1.0, 10.0), (3.0, 60.0), (5.0, 110.0)):
            service.set_flow_voltage(voltage)
            pump(0.3)
            flow = service.snapshot()[0][DeviceKind.FLOW].serial
            assert flow["valid"] is True and flow["value"] == pytest.approx(expected)
        service.set_flow_voltage(5.5)
        pump(0.3)
        flow = service.snapshot()[0][DeviceKind.FLOW].serial
        assert flow["valid"] is False and flow["value"] is None
        assert flow["reason"] == "flow_out_of_range"
        with pytest.raises(ValueError):
            service.set_flow_voltage(float("nan"))
        service.set_flow_voltage(None)
        pump(0.3)
        assert service.snapshot()[0][DeviceKind.FLOW].serial["value"] == pytest.approx(60.0)
    finally:
        service.close()


def test_bench_gui_uses_locale_dictionary(tmp_path):
    app = QApplication.instance() or QApplication([])
    import json
    from importlib.resources import files

    from PySide6.QtWidgets import QPushButton

    from hp_atp.communication.profiles import ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    labels = json.loads(files("hp_atp").joinpath("locales", "zh.json").read_text(encoding="utf-8"))
    service = BenchService(tmp_path)
    dialog = DeviceBenchDialog(lambda key: labels.get(key, key), service, ConnectionProfiles())
    try:
        dialog.show()
        app.processEvents()
        texts = {button.text() for button in dialog.findChildren(QPushButton)}
        assert "连接" in texts and "单次读取" in texts
        assert "データロガー" not in texts
    finally:
        dialog.close()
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


SA, EA = DeviceKind.SA_FAN, DeviceKind.EA_FAN


@pytest.mark.parametrize("depth", [128, 2048])
def test_priority_stop(tmp_path, depth):
    service = BenchService(tmp_path)
    fan = service.fans[SA]
    fan.connect()
    if depth == 2048:
        fan.start()
    for _ in range(depth):
        assert service.fan_start(SA)
    accepted = service.fan_stop(SA)
    service._run_once()
    first = fan.run_requested
    while not service._commands.empty():
        service._run_once()
    assert (accepted, first, fan.run_requested) == (True, False, False)


def test_priority_fault(tmp_path):
    service = BenchService(tmp_path)
    service.inject(SA, SimFault.TIMEOUT)
    service.fan_stop(SA)
    service._run_once()
    assert service.fans[SA].fault == SimFault.TIMEOUT
    assert service.fans[SA].timeouts == 1


def test_priority_record_cancel(tmp_path):
    service = BenchService(tmp_path)
    service.start_record(SA)
    service.stop_record()
    service._run_once()
    try:
        assert service.record_status()["state"] in ("idle", "stopped")
        assert service.record_directory() is None
    finally:
        service.close()


@pytest.mark.parametrize("operation", ["close", "flush"])
def test_priority_finalize(tmp_path, operation, monkeypatch):
    service = BenchService(tmp_path)
    service.start_record(SA)
    service._run_once()
    streams = service._csv, service._json, service._log_stream
    original = getattr(service._json, operation)

    def fail():
        original()
        raise OSError("injected " + operation)

    monkeypatch.setattr(service._json, operation, fail)
    service.stop_record()
    service._run_once()
    status = service.record_status()
    assert status["state"] == "failed"
    assert "injected " + operation in status["error"]
    assert not status["last_session"]
    assert all(stream.closed for stream in streams)
    service.start_record(EA)
    service._run_once()
    service.close()
    assert service.record_status()["state"] == "stopped"


def test_stop_reset_order_and_diagnostics(tmp_path):
    service = BenchService(tmp_path)
    fan = service.fans[SA]
    fan.connect()
    service.fan_start(SA)
    service.inject(SA, SimFault.TIMEOUT)
    service.read_once(SA)
    service.fan_stop(SA)
    service._run_once()
    assert fan.fault == SimFault.TIMEOUT
    assert service.snapshot()[0][SA].reads == 1
    service.connect(SA)
    service.fan_stop(SA)
    service._run_once()
    assert fan.fault == SimFault.TIMEOUT
    service.fan_start(SA)
    service.inject(SA, SimFault.NONE)
    service.fan_stop(SA)
    service._run_once()
    assert fan.connected and not fan.run_requested and fan.fault == SimFault.NONE
    service.inject(SA, SimFault.NONE)
    service.inject(SA, SimFault.FAULT)
    service.fan_stop(SA)
    service._run_once()
    assert fan.fault == SimFault.FAULT


def test_simultaneous_fans_and_global_stop(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    service = BenchService(tmp_path)
    for fan in service.fans.values():
        fan.connect()
    barrier = threading.Barrier(2, timeout=5)

    def submit(kind):
        barrier.wait()
        if kind == SA:
            for _ in range(150):
                assert service.fan_start(SA)
                assert service.fan_stop(SA)
        else:
            assert service.fan_target(EA, 650)
            assert service.fan_start(EA)
            assert service.start_continuous(EA)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(submit, (SA, EA)))
    while not service._commands.empty():
        service._run_once()
    assert not service.fans[SA].run_requested
    assert service.fans[EA].run_requested and service.fans[EA].target == 650
    assert service.snapshot()[0][EA].continuous
    service.fan_start(SA)
    service.stop_all()
    service._run_once()
    assert not any(fan.run_requested for fan in service.fans.values())
    assert not service.snapshot()[0][EA].continuous
    service.fan_start(SA)
    service._run_once()
    assert service.fans[SA].run_requested


def test_stop_preempts_in_progress_batch(tmp_path, monkeypatch):
    service = BenchService(tmp_path)
    service.fans[SA].connect()
    service.read_once(EA)
    service.fan_start(SA)
    monkeypatch.setattr(service, "_cmd_read_once", lambda kind: service.fan_stop(SA))
    service._run_once()
    assert not service.fans[SA].run_requested
    assert not any(entry.text == "start (simulated)" for entry in service.snapshot()[1])


def test_record_cancel_during_open(bench, monkeypatch):
    from pathlib import Path

    opening, resume = threading.Event(), threading.Event()
    original = Path.open

    def gated_open(path, *args, **kwargs):
        if path.name == "session.json":
            opening.set()
            assert resume.wait(5)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", gated_open)
    assert bench.start_record(SA)
    try:
        assert opening.wait(5)
        assert bench.record_status()["state"] == "starting"
        assert bench.stop_record("cancel")
    finally:
        resume.set()
    assert wait_until(lambda: bench.record_status()["state"] == "stopped")
    assert not any(entry.text == "record started" for entry in bench.snapshot()[1])
    assert bench.record_directory() is None
    assert bench.connect(EA)
    assert wait_until(lambda: snapshot(bench, EA).connected)


def test_record_last_intent_and_full_queue(tmp_path):
    service = BenchService(tmp_path)
    for _ in range(130):
        assert service.start_record(SA)
        assert service.stop_record()
    assert service.start_record(EA)
    while not service._commands.empty():
        service._run_once()
    assert service.record_status()["state"] == "recording"
    assert service.session().device == EA
    assert len(list((tmp_path / "bench").iterdir())) == 1
    for _ in range(2048):
        assert service.read_once(SA)
    assert not service.fan_start(SA)
    assert service.stop_record()
    service._run_once()
    assert service.record_status()["state"] == "stopped"
    service.close()
    assert not service.fan_start(SA)
    assert not service.start_record(EA)
    service.start()
    assert service._thread is None


def test_gui_submission_rejection_and_close(bench, monkeypatch):
    from hp_atp.communication.profiles import ConnectionProfiles
    from hp_atp.gui.device_bench import DeviceBenchDialog

    app = QApplication.instance() or QApplication([])
    dialog = DeviceBenchDialog(lambda key: key, bench, ConnectionProfiles())
    dialog.devices.setCurrentRow(0)
    page = dialog.fan_pages[SA].w
    monkeypatch.setattr(bench, "fan_stop", lambda kind: False)
    page["stop"].click()
    assert "送信できません" in page["message"].text()
    bench.fan_start(SA)
    assert wait_until(lambda: bench.last_rejection(SA))
    dialog.refresh()
    assert "bench_not_connected" in page["message"].text()
    bench.start_record(SA)
    assert wait_until(lambda: bench.record_status()["state"] == "recording")
    dialog.close()
    app.processEvents()
    assert bench._thread is None and not dialog.timer.isActive()
    assert bench.record_status()["state"] == "stopped"
