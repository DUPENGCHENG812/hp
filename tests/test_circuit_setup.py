from dataclasses import replace
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from hp_atp.communication.link_checks import SerialPort
from hp_atp.communication.mock_client import MockClient
from hp_atp.communication.profiles import BoardProfile, ConnectionProfileStore, ConnectionProfiles
from hp_atp.core.config_manager import ConfigError, ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.core.state_machine import SystemState
from hp_atp.gui import startup_checks
from hp_atp.gui.circuit_editor import CircuitEditor, CircuitManager, NodeDialog
from hp_atp.gui.main_window import MainWindow
from hp_atp.simulation.config import SimulationConfig
from hp_atp.storage.circuit_layout import CircuitLayout, CircuitNode, SavedCircuit, SensorBinding


def make_window(tmp_path):
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "data"))
    session = SimulationSession(MockClient(SimulationConfig.load()))
    return MainWindow(settings, session, tmp_path / "refprop.json")


def draw(canvas, board):
    canvas.add_node(CircuitNode("compressor", "compressor", 160, 160))
    canvas.add_node(CircuitNode("evaporator", "evaporator", 460, 240))
    canvas.add_node(CircuitNode("pressure", "sensor", 190, 65, sensor=SensorBinding(
        "high", "board", board.identifier, "P01",
    )))
    canvas.add_node(CircuitNode("temperature", "sensor", 490, 65, sensor=SensorBinding(
        "discharge", "logger", input_channel="1-01",
    )))
    canvas.connect_nodes("compressor", "evaporator", "high")
    canvas.connect_nodes("compressor", "pressure", "pipe")
    canvas.connect_nodes("evaporator", "temperature", "pipe")


def test_first_start_requires_drawing_and_reopens_default(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = make_window(tmp_path)
    board = BoardProfile("P1", "COM4")
    window.connection_store.save(ConnectionProfiles(boards=(board,)))
    calls = []

    def complete(editor):
        calls.append(editor)
        assert {item.node.kind for item in editor.canvas.nodes.values()} == {"compressor", "exchanger", "eev", "evaporator"}
        assert len(editor.canvas.links) == 4
        editor.canvas.set_layout(CircuitLayout((), ()))
        editor.name.setText("Loop A")
        editor.save()
        assert editor.result() != QDialog.DialogCode.Accepted
        draw(editor.canvas, board)
        editor.canvas.nodes["pressure"].setPos(220, 90)
        editor.save()
        assert editor.result() == QDialog.DialogCode.Accepted
        return editor.result()

    monkeypatch.setattr(CircuitEditor, "exec", complete)
    try:
        window.open_startup_circuit()
        library = window.circuit_store.load()
        assert library.active.name == "Loop A"
        assert library.active.layout.nodes[2].x == 220
        assert library.active.layout.nodes[2].sensor.board_id == board.identifier
        assert library.active.layout.nodes[3].sensor.source == "logger"
        assert library.active.layout.links[1].kind == "tap"
        assert window.nav.currentRow() == window.pages["dashboard"]
        second = SavedCircuit("loop-b", "Loop B", library.active.layout)
        window.circuit_store.save(library.put(second))
        assert window.circuit_store.load().active.name == "Loop A"
        manager = CircuitManager(window.tr_key, window.circuit_store, window.channels, (board,), window)
        manager.diagrams.setCurrentRow(1)
        manager.set_default()
        assert window.circuit_store.load().active.name == "Loop B"
        manager.close()
        window.open_startup_circuit()
        assert len(calls) == 1
        assert window.circuit_name.text() == "Loop B"
        window.nav.setCurrentRow(window.pages["home"])
        window.resize(1280, 800)
        window.show()
        app.processEvents()
        window.render()
        app.processEvents()
        assert "metric:sh" in window.home.metric_cards
        assert window.home.scroll.height() > 0
        assert not window.home.icon_values["status"].visibleRegion().isEmpty()
        assert window.home.workspace_scroll.geometry().bottom() < window.home.height()
        with pytest.raises(ConfigError, match="circuit_invalid_link"):
            window.circuit.connect_nodes("compressor", "evaporator", "low")
        window.circuit.nodes["evaporator"].setFlag(window.circuit.nodes["evaporator"].GraphicsItemFlag.ItemIsSelectable)
        window.circuit.nodes["evaporator"].setSelected(True)
        window.circuit.remove_selection()
        assert all("evaporator" not in (link.start, link.end) for link in window.circuit.layout_document().links)
        assert window.circuit_store.load().active.layout != CircuitLayout((), ())
    finally:
        window.close()
        app.processEvents()


def test_canvas_wiring_sensor_taps_and_inline_logger_flow(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = make_window(tmp_path)
    saved = []
    editor = CircuitEditor(window.tr_key, window.channels, window.configured_boards(), saved.append)
    editor.show()
    app.processEvents()
    canvas = editor.canvas

    def click(scene_position):
        QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=canvas.mapFromScene(scene_position))

    try:
        editor.connect_button.click()
        click(canvas.nodes["compressor"].pos())
        click(canvas.nodes["expansion"].pos())
        assert ("compressor", "expansion") in canvas.links

        editor.instrument.setCurrentIndex(editor.instrument.findData("pressure_sensor"))
        editor.place_button.click()
        click(canvas.links[("evaporator", "compressor")].path().pointAtPercent(.5))
        pressure = next(item.node for item in canvas.nodes.values() if item.node.kind == "pressure_sensor")
        pressure_link = next(link for link in canvas.links.values() if link.model.end == pressure.id)
        assert pressure_link.model.kind == "tap"
        assert pressure_link.pen().style() == Qt.PenStyle.SolidLine
        assert pressure_link.start.drawn_kind == "circuit_junction"
        assert not pressure_link.contact_pad.isVisible()

        editor.instrument.setCurrentIndex(editor.instrument.findData("temperature_sensor"))
        editor.place_button.click()
        editor.pick_position(None, canvas.sceneRect().center())
        assert editor.message.text() == window.tr_key("circuit_pick_temperature_surface")
        click(canvas.links[("expansion", "evaporator")].path().pointAtPercent(.5))
        temperature = next(item.node for item in canvas.nodes.values() if item.node.kind == "temperature_sensor")
        temperature_link = next(link for link in canvas.links.values() if link.model.end == temperature.id)
        anchor = temperature_link.model.start
        assert temperature_link.pen().style() == Qt.PenStyle.DashLine
        assert temperature_link.contact_pad.isVisible()
        assert temperature_link.start.drawn_kind == "circuit_surface_anchor"
        incoming = next(link for link in canvas.links.values() if link.model.end == anchor and link.model.kind != "tap")
        outgoing = next(link for link in canvas.links.values() if link.model.start == anchor and link.model.kind != "tap")
        assert incoming.path().pointAtPercent(1) == canvas.nodes[anchor].pos()
        assert outgoing.path().pointAtPercent(0) == canvas.nodes[anchor].pos()

        editor.instrument.setCurrentIndex(editor.instrument.findData("flow_meter"))
        editor.place_button.click()
        click(canvas.links[("compressor", "rejector")].path().pointAtPercent(.78))
        meter = next(item.node for item in canvas.nodes.values() if item.node.kind == "flow_meter")
        assert ("compressor", "rejector") not in canvas.links
        assert canvas.links[("compressor", meter.id)].model.kind == "high"
        assert canvas.links[(meter.id, "rejector")].model.kind == "high"
        form = NodeDialog(window.tr_key, meter, window.channels, window.configured_boards(), editor)
        assert not form.source.isEnabled()
        form.input.setText("1-03")
        assert form.value().sensor.source == "logger"
        canvas.nodes[meter.id].node = form.value()
        editor.name.setText("Instrumented circuit")
        editor.save()
        assert saved[0].layout.nodes[-1].sensor.input_channel == "1-03"
        canvas.set_layout(saved[0].layout)
        assert canvas.links[(anchor, temperature.id)].contact_pad.isVisible()
    finally:
        editor.close()
        window.close()
        app.processEvents()


def test_circuit_editor_copy_paste_delete_undo_and_drag(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = make_window(tmp_path)
    editor = CircuitEditor(window.tr_key, window.channels, (), lambda _: None)
    editor.show()
    editor.activateWindow()
    canvas = editor.canvas
    canvas.setFocus()
    app.processEvents()
    original = canvas.layout_document()
    try:
        canvas.nodes["compressor"].setSelected(True)
        canvas.nodes["rejector"].setSelected(True)
        QTest.keyClick(canvas, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(canvas, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        pasted = canvas.layout_document()
        assert len(pasted.nodes) == len(original.nodes) + 2
        assert len(pasted.links) == len(original.links) + 1
        copied = pasted.links[-1]
        assert copied.kind == "high"
        assert {copied.start, copied.end} == {node.id for node in pasted.nodes[-2:]}
        QTest.keyClick(canvas, Qt.Key.Key_Delete)
        assert canvas.layout_document() == original
        QTest.keyClick(canvas, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert canvas.layout_document() == pasted
        QTest.keyClick(canvas, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert canvas.layout_document() == original
        point = canvas.mapFromScene(canvas.nodes["compressor"].pos())
        moved = point + QPoint(46, 20)
        QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseMove(canvas.viewport(), moved)
        QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=moved)
        assert canvas.layout_document() != original
        QTest.keyClick(canvas, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert canvas.layout_document() == original
        editor.name.setText("Loop A")
        editor.name.setFocus()
        editor.name.selectAll()
        QTest.keyClick(editor.name, Qt.Key.Key_Delete)
        assert not editor.name.text()
        assert canvas.layout_document() == original
    finally:
        app.clipboard().clear()
        editor.close()
        window.close()
        app.processEvents()


def test_pressure_gauge_wires_to_the_clicked_condenser_pipe(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = make_window(tmp_path)
    editor = CircuitEditor(window.tr_key, window.channels, (), lambda _: None)
    canvas = editor.canvas
    try:
        editor.instrument.setCurrentIndex(editor.instrument.findData("pressure_sensor"))
        editor.place_button.click()
        incoming = canvas.nodes["rejector"].pos() + QPointF(-25, 0)
        editor.pick_position(canvas.nodes["rejector"], incoming)
        gauge = next(item.node for item in canvas.nodes.values() if item.node.kind == "pressure_sensor")
        before = canvas.layout_document()
        tap = next(link for link in before.links if link.kind == "tap")
        assert ("compressor", tap.start) in canvas.links
        assert (tap.start, "rejector") in canvas.links
        editor.connect_button.click()
        editor.pick_position(canvas.nodes[gauge.id], canvas.nodes[gauge.id].pos())
        outgoing = canvas.nodes["rejector"].pos() + QPointF(0, 16)
        editor.pick_position(canvas.nodes["rejector"], outgoing)
        revised = [link for link in canvas.layout_document().links if link.kind == "tap"]
        assert len(revised) == 1 and revised[0].end == gauge.id and revised[0] != tap
        assert ("rejector", revised[0].start) in canvas.links
        assert (revised[0].start, "expansion") in canvas.links
        editor.undo_edit()
        assert canvas.layout_document() == before
    finally:
        editor.close()
        window.close()
        app.processEvents()


def test_home_alarm_after_emergency_stop(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = make_window(tmp_path)
    try:
        assert window.home.icon_values["alarm"].tone == "success"
        assert not window.buttons["estop"].isEnabled()
        assert "metric:sh" in window.home.metric_cards
        window.simulation_button.click()
        window.session.start()
        window.refresh()
        window.nav.setCurrentRow(window.pages["manual"])
        assert window.buttons["estop"].isEnabled()
        window.buttons["estop"].click()
        assert window.session.state == SystemState.EMERGENCY_STOP
        window.nav.setCurrentRow(window.pages["home"])
        window.render()
        assert window.home.icon_values["alarm"].tone == "danger"
    finally:
        window.close()
        app.processEvents()


def test_startup_reports_missing_board_and_refprop(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    store = ConnectionProfileStore(tmp_path / "connections.json")
    first = BoardProfile("P1", "COM4")
    second = BoardProfile("P2", "COM7")
    store.save(ConnectionProfiles(boards=(first, second)))
    monkeypatch.setattr(startup_checks, "serial_ports", lambda: [SerialPort("COM4", "USB")])
    checks = startup_checks.StartupChecks(store)
    try:
        checks.start()
        checks.future.result(timeout=3)
        checks.update_com()
        checks.update_refprop(SimpleNamespace(settings_pending=False, version=None, status="Missing DLL"))
        assert checks.rows[first.identifier].status == "device_com_seen"
        assert checks.rows[second.identifier].status == "startup_com_missing"
        assert checks.rows["device_logger"].status == "startup_endpoint_unset"
        assert checks.refprop.status == "startup_refprop_missing"
    finally:
        checks.close()
        app.processEvents()


def test_startup_can_repair_a_corrupt_circuit_library(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    (tmp_path / "circuits.json").write_text("{not json", encoding="utf-8")
    window = make_window(tmp_path)
    try:
        assert window.circuit_error
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
        assert window.repair_circuit_library()
        assert window.circuit_error == ""
        assert window.circuit_store.load().active is not None
        assert list(tmp_path.glob("circuits.json.invalid-*"))
    finally:
        window.close()
        app.processEvents()
