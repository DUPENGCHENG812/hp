import os
from dataclasses import replace
from datetime import UTC, datetime
import json
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QInputDialog, QLabel, QMessageBox

from hp_atp.communication.mock_client import MockClient
from hp_atp.communication.profiles import BoardProfile
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.core.state_machine import SystemState
from hp_atp.gui.main_window import MainWindow
from hp_atp.gui.startup_checks import CheckRow
from hp_atp.simulation.config import SimulationConfig
from hp_atp.thermodynamics.cycle import analyze


def test_language_setting_is_persisted_to_the_active_config(tmp_path):
    app = QApplication.instance() or QApplication([])
    manager = ConfigManager(tmp_path / "custom-settings.json")
    original = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "experiments"))
    manager.save(original)
    property_path = tmp_path / "refprop.json"

    for previous, language, title in (
        ("ja", "zh", "モリエル線図"), ("zh", "en", "莫里尔图"), ("en", "ja", "Mollier Diagram"),
    ):
        settings = manager.load()
        session = SimulationSession(MockClient(SimulationConfig.load()))
        window = MainWindow(settings, session, property_path, config_manager=manager)
        try:
            assert settings.language == previous
            assert window.windowTitle() == "ThermoLab"
            assert window.findChild(QLabel, "brand").text() == "ThermoLab"
            item = window.nav.item(window.pages["thermo"])
            assert item.text() == "" and item.toolTip() == title
            assert window.sidebar.width() == 48
            window.toggle_navigation()
            assert item.text() == title
            assert window.language_settings.choice.currentData() == previous
            window.language_settings.choice.setCurrentIndex(window.language_settings.choice.findData(language))
            window.language_settings.save_button.click()
            assert window.language_settings.feedback.text() == window.tr_key("language_restart")
            assert manager.load() == replace(original, language=language)
            assert not session.connected
        finally:
            window.close()
            app.processEvents()


def test_window_starts_disconnected_and_simulation_can_be_toggled(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "experiments"))
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(settings, session, tmp_path / "refprop.json")
    window.show()
    app.processEvents()
    assert window.stack.count() == 7
    assert session.state == SystemState.DISCONNECTED
    assert not session.measurements
    assert "SIMULATION" not in window.status.text()
    assert "measurement:high" in window.home.row_ids
    assert not window.buttons["estop"].isEnabled()
    assert not window.experiment.controls["record_start"].isEnabled()
    assert "metric:sh" in window.home.row_ids
    actuators = window.home.actuator_table
    assert actuators.item(0, 3).text() == "—"
    assert actuators.item(1, 3).text() == "—"

    window.simulation_button.click()
    assert session.state == SystemState.IDLE
    assert "SIMULATION" in window.status.text()
    assert session.measurements["high"].valid
    session.client.model.feedback.update(compressor=31.5, eev=215)
    window.render()
    assert actuators.item(0, 3).text() == "31.5"
    assert actuators.item(1, 3).text() == "215"
    assert window.trend.buffer.series
    assert "metric:sh" in window.home.row_ids
    window.experiment.fields["name"].setText("Simulation toggle")
    window.experiment.controls["record_start"].click()
    assert window.recorder.state == "recording"
    window.simulation_button.click()
    assert session.state == SystemState.DISCONNECTED
    assert not session.measurements
    assert "SIMULATION" not in window.status.text()
    assert "measurement:high" in window.home.row_ids
    assert not window.trend.buffer.series
    assert window.recorder.state == "idle"
    assert not window.experiment.controls["record_start"].isEnabled()

    window.simulation_button.click()
    window.nav.setCurrentRow(window.pages["manual"])
    assert set(window.control) == {"compressor", "eev", "sa_fan", "ea_fan", "relay"}
    modes = window.control_modes
    assert modes.currentData() == "manual"
    assert modes.isEnabled()
    window.home.control_modes.setCurrentIndex(window.home.control_modes.findData("automatic"))
    assert modes.currentData() == "automatic"
    assert not actuators.buttons["compressor"].isEnabled()
    assert not window.automatic_notice.isHidden()
    assert not window.buttons["start"].isEnabled()
    assert window.buttons["estop"].isEnabled()
    assert all(not spin.isEnabled() for spin in window.control_inputs)
    assert session.state == SystemState.IDLE
    assert not session.dispatched
    modes.setCurrentIndex(modes.findData("manual"))
    assert window.automatic_notice.isHidden()
    assert window.home.control_modes.currentData() == "manual"
    assert not actuators.buttons["compressor"].isEnabled()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Cancel)
    window.buttons["start"].click()
    assert session.state == SystemState.IDLE
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    window.buttons["start"].click()
    assert session.state == SystemState.RUNNING
    assert not modes.isEnabled()
    window.nav.setCurrentRow(window.pages["home"])
    assert actuators.buttons["compressor"].isEnabled()
    actuators.inputs["compressor"].setValue(60)
    assert not session.dispatched
    actuators.buttons["compressor"].click()
    assert actuators.notes["compressor"] == window.tr_key("home_command_accepted")
    assert session.dispatched["compressor"] == 60
    window.nav.setCurrentRow(window.pages["manual"])
    window.buttons["estop"].click()
    assert session.state == SystemState.EMERGENCY_STOP
    window.close()
    assert not window.timer.isActive()
    assert not session.connected


def test_home_status_actions_show_live_devices_and_recording_duration(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), language="en", data_directory=str(tmp_path / "experiments"))
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(settings, session, tmp_path / "refprop.json")
    clock = [100.0]
    window.recorder.clock = lambda: clock[0]
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("Quick recording", True))
    try:
        window.nav.setCurrentRow(window.pages["home"])
        window.show()
        app.processEvents()
        window.render()
        home = window.home
        for width in (1400, 920, 1400):
            window.resize(width, 760)
            app.processEvents()
            window.render()
            assert all(label.parentWidget() is home.status_strip for label in home.icon_values.values())
            assert all(not label.wordWrap() for label in home.icon_values.values())
        buttons = home.status_buttons
        details = home.icon_values
        assert all(not button.isEnabled() for button in buttons.values())
        assert "P1 · Not configured" in details["connection"].toolTip()
        assert "HIOKI LR8450 · Not configured" in details["connection"].toolTip()
        assert "YOKOGAWA WT1806R · Not configured" in details["connection"].toolTip()
        board = BoardProfile("DAIKIN P1", port="COM6")
        window.startup_checks.boards = (board,)
        window.startup_checks.rows[board.identifier] = CheckRow(board.name, "device_com_seen", "success", board.port)
        window.startup_checks.network_result("device_meter", "device_tcp_ok", "")
        window.render()
        assert "DAIKIN P1 (COM6) · COM detected" in details["connection"].toolTip()
        assert "YOKOGAWA WT1806R · TCP test passed" in details["connection"].toolTip()
        assert "Interface detected" in window.home.icon_values["connection"].text()

        window.circuit_readings.set_device_value("logger", "", "U1-01", 25.0, "°C", datetime.now(UTC), 60)
        window.render()
        assert "HIOKI LR8450 · Receiving data" in details["connection"].toolTip()
        assert "Connected" in window.home.icon_values["connection"].text()
        window.circuit_readings.clear_source("logger")

        window.simulation_button.click()
        assert "MockClient" not in details["connection"].toolTip()
        assert "HIOKI LR8450 · Not configured" in details["connection"].toolTip()
        assert "SIMULATION" in window.mode.text()
        assert buttons["record_start"].isEnabled()
        buttons["record_start"].click()
        assert window.recorder.state == "recording"
        start_text = window.recorder.started_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        assert start_text in details["record"].toolTip()
        assert not buttons["record_start"].isEnabled()
        clock[0] += 30
        window.experiment.controls["pause"].click()
        clock[0] += 45
        window.render()
        assert "0:01:15" in details["record"].toolTip()
        buttons["record_stop"].click()
        clock[0] += 5
        window.render()
        assert window.recorder.state == "idle"
        assert start_text in details["record"].toolTip()
        assert "0:01:15" in details["record"].toolTip()
        assert not buttons["record_stop"].isEnabled()

        session.start()
        window.refresh()
        assert buttons["stop"].isEnabled()
        buttons["stop"].click()
        assert session.state in {SystemState.STOPPING, SystemState.IDLE}
        assert not buttons["stop"].isEnabled()
    finally:
        window.close()
        app.processEvents()


def test_trend_png_export_and_refprop_offline_gui(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    monkeypatch.delenv("RPPREFIX", raising=False)
    app = QApplication.instance() or QApplication([])
    settings = ConfigManager(tmp_path / "unused.json").load()
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(settings, session, tmp_path / "refprop.json")
    window.show()
    window.simulation_button.click()
    assert window.stack.currentWidget() is window.home
    assert window.trend is window.home.sections["trend"]
    window.refresh()
    app.processEvents()
    target = tmp_path / "trend.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(target), ""))
    window.trend.export()
    assert target.read_bytes().startswith(b"\x89PNG")
    window.nav.setCurrentRow(window.pages["thermo"])
    window.refresh()
    assert window.thermo.canvas.isVisible()
    window.close()


def test_disconnect_clears_cycle_and_experiment_locks_property_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("RPPREFIX", raising=False)
    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "experiments"))
    session = SimulationSession(MockClient(SimulationConfig.load()))
    settings_path = tmp_path / "refprop.json"
    window = MainWindow(settings, session, settings_path)
    try:
        window.simulation_button.click()
        window.nav.setCurrentRow(window.pages["thermo"])
        window.property_service.result = analyze(session.measurements, None, False)
        window.render()
        assert window.thermo.table.rowCount() == 7
        assert window.current_calculation().metrics["ratio"].value is not None

        session.disconnect()
        window.render()
        assert window.thermo.table.rowCount() == 0
        assert window.current_calculation() is None

        window.recorder.start({"name": "locked"}, session)
        window.settings_page.fluid.setCurrentText("R134a")
        window.settings_page.apply(True)
        assert window.property_service.config.fluid == "R744"
        assert not settings_path.exists()
        assert window.settings_page.message.text() == window.tr_key("property_locked")
    finally:
        window.close()
        app.processEvents()


def test_circuit_measurements_follow_real_bindings_and_show_row_details(tmp_path):
    from hp_atp.models.circuit_analysis import CircuitAnalysis, Formula, sensor_variable
    from hp_atp.storage.circuit_layout import CircuitLayout, CircuitLibrary, CircuitNode, SavedCircuit, SensorBinding

    app = QApplication.instance() or QApplication([])
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        template = CircuitLayout.template()
        high = CircuitNode("gauge", "sensor", 15, 30, "Test gauge", SensorBinding(
            "high", "logger", input_channel="CH1_1", input_unit="V", scale=1e6,
        ))
        low = CircuitNode("return", "sensor", 25, 40, "Return gauge", SensorBinding(
            "low", "logger", input_channel="CH1_2", input_unit="MPa", scale=1e6,
        ))
        expression = sensor_variable(high.id) + " / " + sensor_variable(low.id)
        selected = Formula("Pressure ratio", expression, "1", "ratio", True)
        hidden = Formula("Hidden", expression, "1", "hidden")
        analysis = CircuitAnalysis(formulas=(selected, hidden), displayed_metrics=("ratio",))
        diagram = SavedCircuit("active", "Active", replace(template, nodes=(*template.nodes, high, low)), analysis)
        window.circuit_store.save(CircuitLibrary((diagram,), diagram.id))
        window.measurements.path.unlink()
        window.registry_ready = False
        window.reload_circuit()
        window.mode_selector.setCurrentIndex(1)
        window.show()
        app.processEvents()
        home = window.home
        assert home.row_ids[-4:] == ["measurement:gauge", "measurement:return", "formula:ratio", "metric:ratio"]
        gauge, returning, formula, metric = (home.row_ids.index(key) for key in home.row_ids[-4:])
        assert window.channel_overview.model() is home.summary_model
        window.refresh()
        assert home.table.source.item(gauge, 4).text() == "—"
        assert home.table.source.item(gauge, 4).text() == "—"
        now = datetime.now(UTC)
        window.circuit_readings.set_device_value("logger", "", "CH1_1", 2, "V", now, 30)
        window.circuit_readings.set_device_value("logger", "", "CH1_2", 1, "MPa", now, 30)
        window.refresh()
        assert float(home.table.source.item(gauge, 4).text()) == 2
        assert float(home.table.source.item(formula, 4).text()) == 2
        if window.property_service.pending:
            window.property_service.pending[1].result(timeout=3)
        window.property_service.last = float("-inf")
        window.sample()
        if window.property_service.pending:
            window.property_service.pending[1].result(timeout=3)
        window.sample()
        assert float(home.table.source.item(metric, 4).text()) == 2
        summary = home.measurement_summary
        assert summary.indexWidget(summary.model().index(gauge, 3)) is None
        home.filter_input.setText("Test gauge")
        assert summary.model().rowCount() == 1
        summary.doubleClicked.emit(summary.model().index(0, 0))
        assert home.details_row == "measurement:gauge"
        content = home.detail_text.toPlainText()
        assert "CH1_1" in content and "2 V" in content and "CH1_2" not in content
        home.measurement_details.reject()
        window.circuit_readings.clear_device_value("logger", "", "CH1_2")
        window.refresh()
        assert home.table.source.item(formula, 4).text() == "—"
        assert home.table.source.item(metric, 4).text() == "—"
        revised = replace(diagram, layout=replace(diagram.layout, nodes=(*template.nodes, replace(high, name="New gauge"))))
        window.circuit_store.save(CircuitLibrary((revised,), revised.id))
        window.check_circuit_file()
        assert "measurement:return" in home.row_ids
        assert home.entries["measurement:gauge"][1] == "Test gauge"
    finally:
        window.close()


def test_protection_mode_isolates_inputs_commands_and_recording(tmp_path, monkeypatch):
    from hp_atp.models.circuit_analysis import CircuitAnalysis, MonitorLimit
    from hp_atp.storage.circuit_layout import CircuitLayout, CircuitLibrary, CircuitNode, SavedCircuit, SensorBinding

    _app = QApplication.instance() or QApplication([])
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(ConfigManager.defaults(), session, tmp_path / "refprop.json")
    try:
        layout = CircuitLayout.template()
        roles = (("high", "Pa"), ("low", "Pa"), ("discharge", "K"))
        nodes = tuple(CircuitNode(role, "sensor", index * 40, 30, role, SensorBinding(
            role, "logger", input_channel=f"CH1_{index + 1}", input_unit=unit,
        )) for index, (role, unit) in enumerate(roles))
        rule = MonitorLimit("measurement:high", upper=session.config.high_pressure_pa, action="stop")
        diagram = SavedCircuit("test", "Test", replace(layout, nodes=(*layout.nodes, *nodes)),
                               CircuitAnalysis(monitor_limits=(rule,)))
        window.circuit_store.save(CircuitLibrary((diagram,), diagram.id))
        window.measurements.path.unlink()
        window.registry_ready = False
        window.reload_circuit()
        window.mode_selector.setCurrentIndex(1)
        window.open_protection_test()
        now = datetime.now(UTC)
        for index, (_, unit) in enumerate(roles):
            value = (session.config.high_pressure_pa * .5, session.config.low_pressure_pa * 1.5,
                     session.config.discharge_temperature_k * .8)[index]
            window.circuit_readings.set_device_value("logger", "", f"CH1_{index + 1}", value, unit, now, 30)
        test, dialog = window.protection_test, window.test_dialog
        assert test and dialog and session.state == SystemState.DISCONNECTED
        monkeypatch.setattr(session.client, "set_running", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError()))
        monkeypatch.setattr(window.recorder, "capture", lambda *args: (_ for _ in ()).throw(AssertionError()))
        dialog.inputs.item(next(i for i, (node, _) in enumerate(dialog.nodes) if node.id == "high"), 2).setText(str(session.config.high_pressure_pa * 1.1))
        dialog.inputs.item(next(i for i, (node, _) in enumerate(dialog.nodes) if node.id == "low"), 2).setText(str(session.config.low_pressure_pa * .5))
        dialog.inputs.item(next(i for i, (node, _) in enumerate(dialog.nodes) if node.id == "discharge"), 2).setText(str(session.config.discharge_temperature_k * 1.1))
        dialog.apply()
        window.refresh()
        assert {"high", "low", "hot"} <= test.active.keys()
        assert not test.running
        assert "measurement:high" in window.monitor_alarms
        assert any(event["protection"] == "monitor:high" for event in test.events)
        assert window.circuit_data.frame["high"].value_si != window.circuit_data.model.actual["high"].value_si
        assert window.mode.text() == window.tr_key("test_mode")
        window.perform(session.connect)
        assert not session.connected
        dialog.inputs.item(next(i for i, (node, _) in enumerate(dialog.nodes) if node.id == "discharge"), 2).setText("ERR")
        dialog.apply()
        dialog.link.setChecked(True)
        window.refresh()
        assert {"sensor", "stale"} <= test.active.keys()
        dialog.restore_all()
        window.refresh()
        assert not test.active
        assert not window.monitor_alarms
        assert any(not event["triggered"] for event in test.events)
        assert test.log_path.is_file()
        monkeypatch.undo()
        dialog.accept()
        assert window.protection_test is None and not session.connected
        assert window.circuit_data.frame == window.circuit_data.model.actual
    finally:
        monkeypatch.undo()
        window.close()


def test_plan_management_creates_edits_and_exports_while_disconnected(tmp_path, monkeypatch):
    from datetime import date, datetime, timedelta

    from openpyxl import load_workbook
    from PySide6.QtCore import QDate
    from PySide6.QtWidgets import QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QLineEdit, QPlainTextEdit

    app = QApplication.instance() or QApplication([])
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    today = date.today()
    tomorrow = today + timedelta(days=1)
    week = today + timedelta(days=7)
    target = tmp_path / "plans.xlsx"
    try:
        window.nav.setCurrentRow(window.pages["experiment"])
        page = window.plans
        assert today.isoformat() in page.today_label.text()
        assert not window.session.connected

        def enter_plan(name, start, end, notes=""):
            def save(dialog):
                dialog.findChild(QLineEdit).setText(name)
                for field, value in zip(dialog.findChildren(QDateEdit), (start, end), strict=True):
                    field.setDate(QDate(value.year, value.month, value.day))
                dialog.findChild(QPlainTextEdit).setPlainText(notes)
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
                assert dialog.result() == QDialog.DialogCode.Accepted
                return dialog.result()
            monkeypatch.setattr(QDialog, "exec", save)

        enter_plan("Later", tomorrow, week)
        page.edit(None)
        enter_plan("Today", today, today, "=1+1")
        page.edit(None)
        assert [page.table.item(row, 0).text() for row in range(2)] == [
            window.tr_key("plan_current"), window.tr_key("plan_upcoming"),
        ]
        assert page.selected_plan().name == "Today"

        enter_plan("Today revised", today, tomorrow, "=1+1")
        page.edit_button.click()
        saved = type(page.store)(page.store.path).list()
        assert [plan.name for plan in saved] == ["Today revised", "Later"]
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(target), "Excel (*.xlsx)"))
        page.export_button.click()

        workbook = load_workbook(target)
        try:
            sheet = workbook.active
            assert sheet.max_row == 3
            assert sheet["B2"].value == "Today revised"
            assert sheet["C2"].value == datetime.combine(today, datetime.min.time())
            assert sheet["D2"].value.date() == tomorrow
            assert (sheet["E2"].value, sheet["E2"].data_type) == ("=1+1", "s")
        finally:
            workbook.close()
    finally:
        window.close()
        app.processEvents()


def test_storage_settings_can_restore_defaults(tmp_path):
    from hp_atp.gui.settings_hub import StorageSettings

    app = QApplication.instance() or QApplication([])
    manager = ConfigManager(tmp_path / "settings.json")
    custom = replace(manager.defaults(), data_directory="custom-data")
    manager.save(custom)
    page = StorageSettings(lambda key: key, manager, manager.load())
    try:
        page.data.setText("another-data")
        page.restore.click()
        assert manager.load() == manager.defaults()
        assert page.data.text() == manager.defaults().data_directory
        assert page.feedback.text() == "settings_restored"
    finally:
        page.deleteLater()
        app.processEvents()


def test_experiment_metadata_follows_active_refrigerant(tmp_path):
    from hp_atp.thermodynamics.config import PropertyConfig

    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "experiments"))
    window = MainWindow(settings, SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        pending = window.property_service.pending
        if pending is not None:
            pending[1].result(timeout=2)
        window.refresh()
        window.simulation_button.click()
        window.property_service.config = replace(PropertyConfig(), fluid="R134a")
        window.experiment.update_controls()
        assert window.experiment.fields["fluid"].text() == "R134a"
        window.experiment.fields["name"].setText("fluid sync")
        window.experiment.controls["record_start"].click()
        assert window.recorder.state == "recording"
        window.experiment.controls["record_stop"].click()
        metadata = json.loads(
            (window.recorder.history()[0] / "metadata.json").read_text(encoding="utf-8")
        )
        assert metadata["fluid"] == "R134a"
        assert metadata["calculation_settings"]["refrigerant"] == "R134a"
    finally:
        window.close()
        app.processEvents()


def test_link_loss_stops_an_active_recording(tmp_path):
    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "experiments"))
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(settings, session, tmp_path / "refprop.json")
    try:
        window.simulation_button.click()
        window.experiment.fields["name"].setText("link loss")
        window.experiment.controls["record_start"].click()
        assert window.recorder.state == "recording"
        session.client.connected = False
        window.sample()
        assert window.recorder.state == "idle"
        assert window.experiment.message.text() == window.tr_key("recording_stopped_connection")
        assert len(window.recorder.history()) == 1
    finally:
        window.close()
        app.processEvents()


def test_home_splitter_region_controls_and_fan_airflow(tmp_path):
    from hp_atp.acquisition.airflow import airflow_formula

    _app = QApplication.instance() or QApplication([])
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(ConfigManager.defaults(), session, tmp_path / "refprop.json")
    try:
        home = window.home
        assert home.actuator_table.order == ("compressor", "eev", "sa_fan", "ea_fan")
        assert home.actuator_table.rowCount() == 4
        assert home.right.count() == 3 and home.lower.count() == 2
        home.maximize_region("ph")
        assert not home.sections["ph"].isHidden()
        assert home.sections["trend"].isHidden()
        home.show_trend()
        assert not home.sections["trend"].isHidden()
        home.section_actions["ph"].setChecked(False)
        assert home.sections["ph"].isHidden()
        home.section_actions["ph"].setChecked(True)
        assert not home.sections["ph"].isHidden()
        assert window.trend is home.sections["trend"]
        home.airflow_formulas["sa_fan"] = airflow_formula("sa_fan", "rpm / 2")
        assert home.actuator_table.item(2, 4).text() == "—"
        window.toggle_simulation()
        window.refresh()
        window.session.start()
        from PySide6.QtTest import QTest
        QTest.qWait(600)
        window.refresh()
        speed = float(home.actuator_table.item(2, 3).text())
        assert speed > 0
        assert float(home.actuator_table.item(2, 4).text()) == pytest.approx(speed / 2, abs=.1)
        assert home.actuator_table.item(3, 4).text() == "—"
        airflow = window.circuit_data.frame["sa_fan_airflow"]
        rpm = window.circuit_data.frame["fb_sa_fan"]
        assert airflow.timestamp == rpm.timestamp and airflow.origin == rpm.origin and airflow.source == rpm.source
        assert "measurement:sa_fan_airflow" in window.monitor_catalog()
        assert window.trend.buffer.series["measurement:sa_fan_airflow"].latest == airflow.timestamp.timestamp()
    finally:
        window.close()


@pytest.mark.parametrize(("width", "height"), [(1366, 768), (1920, 1080), (2560, 1440)])
def test_monitor_splitters_fit_viewport_and_persist(tmp_path, width, height):
    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "experiments"))
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(settings, session, tmp_path / "refprop.json")
    try:
        window.show()
        window.resize(width, height)
        window.refresh()
        app.processEvents()
        home = window.home
        assert window.width() == width and window.height() == height
        assert home.measurement_summary.viewport().height() >= 130
        for key, region in home.sections.items():
            if key == "ph":
                assert region.isHidden()
                continue
            assert region.isVisible()
            assert window.rect().contains(region.mapTo(window, region.rect().bottomRight()))
        start = home.workspace_scroll.sizes()
        home.workspace_scroll.moveSplitter(start[0] + 40, 1)
        assert home.workspace_scroll.sizes() != start
        expected = home.workspace_scroll.sizes()
        home.save_splitters()
        home.workspace_scroll.setSizes(start)
        home.restore_splitters()
        assert home.workspace_scroll.sizes() == expected
    finally:
        window.close()
        app.processEvents()


def test_measurement_columns_settings_and_detail_mapping(tmp_path):
    from PySide6.QtCore import QSettings

    from hp_atp.gui.measurement_layout import MeasurementLayout

    app = QApplication.instance() or QApplication([])
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(ConfigManager.defaults(), session, tmp_path / "refprop.json")
    try:
        window.show()
        window.resize(1366, 768)
        window.refresh()
        table = window.home.measurement_layout
        table.set_mode("double")
        table.set_density("standard")
        table.set_combined(True)
        table.set_column_visible(3, False)
        table.views[0].setColumnWidth(0, 155)
        table.refresh()
        assert table.pane_count == 2
        assert table.views[0].isColumnHidden(2) and table.views[1].isColumnHidden(3)
        assert table.views[1].columnWidth(0) == 155
        source = window.home.summary_model
        for ordering in (0, 1):
            table.sort(ordering)
            ordered = [window.home.measurement_source_row(source.index(row, 0)) for row in range(source.rowCount())]
            divided = [window.home.measurement_source_row(view.model().index(row, 0)) for view in table.views[:2]
                       for row in range(view.model().rowCount())]
            assert divided == ordered
        second = table.views[1]
        index = second.model().index(0, 0)
        second.doubleClicked.emit(index)
        assert window.home.details_row == window.home.row_ids[window.home.measurement_source_row(index)]
        window.home.measurement_details.reject()
        settings = QSettings(window.home.preferences.fileName(), QSettings.Format.IniFormat)
        restored = MeasurementLayout(window.tr_key, source, settings)
        assert restored.mode == "double" and restored.density == "standard" and restored.combined
        assert restored.widths[0] == 155 and restored.hidden == {3}
        restored.close()
    finally:
        window.close()
        app.processEvents()


def test_indicator_editor_supports_unlimited_ordered_entries(tmp_path):
    from hp_atp.gui.monitor_indicators import IndicatorDialog

    app = QApplication.instance() or QApplication([])
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(ConfigManager.defaults(), session, tmp_path / "refprop.json")
    try:
        window.show()
        window.refresh()
        home = window.home
        editor = IndicatorDialog(window.tr_key, home.indicators, home.indicator_names, home.indicator_units, home)
        for row in range(15):
            editor.quantity.setCurrentIndex(row)
            expected = editor.quantity.currentData()
            editor.add_current()
            assert editor.indicators()[-1][0] == expected
        assert len(editor.indicators()) == 21
        last = editor.indicators()[-1]
        previous = editor.indicators()[-2]
        editor.move_current(-1)
        assert editor.indicators()[-2:] == (last, previous)
        editor.remove_current()
        home.indicators = editor.indicators()
        home.build_indicators()
        app.processEvents()
        assert len(home.indicator_cells) == 20
        assert home.indicator_strip.horizontalScrollBar().maximum() > 0
        assert home.indicator_cells[0][0].text() == window.tr_key("high")
    finally:
        window.close()
        app.processEvents()


def test_samples_do_not_redraw_unchanged_ui_and_details_are_lazy(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        window.timer.stop()
        window.sample()
        window.render_timer.stop()
        monkeypatch.setattr(window, "sample_cycle", lambda: None)
        window.sample()
        assert not window.render_timer.isActive()
        window.trend.invalidate()
        assert window.render_timer.isActive()
        window.render_timer.stop()
        window.nav.setCurrentRow(window.pages["dashboard"])
        assert window.render_timer.isActive()
        window.render_timer.stop()
        details = []
        fields = window.home.detail_fields
        monkeypatch.setattr(window.home, "detail_fields", lambda *args: (details.append(args[0]), fields(*args))[1])
        window.home.update_circuit_metrics({}, {}, {}, None, window.circuit_readings)
        assert details == []
        window.home.show_measurement_details(0)
        assert details == [window.home.row_ids[0]]
    finally:
        window.close()
        app.processEvents()


def test_system_diagnostics_are_opt_in_and_stop_with_window(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        window.show()
        window.nav.setCurrentRow(window.pages["settings"])
        window.settings_hub.show_section("system_diagnostics")
        app.processEvents()
        panel = window.diagnostic_panel
        assert not panel.heartbeat.isActive()
        assert not window.diagnostics.snapshot()[0]
        panel.enable.setChecked(True)
        window.refresh()
        panel.update_report()
        assert panel.heartbeat.isActive()
        assert "RSS" in panel.output.text()
        assert window.diagnostics.snapshot()[1]["sample"] == 1
        panel.enable.setChecked(False)
        assert not panel.heartbeat.isActive()
        assert not window.diagnostics.snapshot()[0]
    finally:
        window.close()
        app.processEvents()
