from dataclasses import replace
import os
from struct import pack

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtNetwork import QHostAddress, QTcpServer
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from hp_atp.communication.link_checks import InstrumentCheck, SerialPort, wt_update_counter_request
from hp_atp.communication.mock_client import MockClient
from hp_atp.communication.profiles import AnalogProfile, BoardProfile, ConnectionProfiles, ConnectionProfileStore
from hp_atp.core.config_manager import ConfigError, ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.gui import connections, theme
from hp_atp.gui.main_window import MainWindow
from hp_atp.simulation.config import SimulationConfig


def test_profiles_round_trip_and_validate_analog_mapping(tmp_path):
    store = ConnectionProfileStore(tmp_path / "connections.json")
    defaults = store.load()
    assert defaults.logger.port == 8802
    assert defaults.meter.port == 502
    settings = replace(defaults, boards=(BoardProfile("P1", "COM4"), BoardProfile("P2", "COM6", baudrate=115200)),
                       flow=AnalogProfile("1-1", 1, 5, 0, 80, "kg/h"))
    store.save(settings)
    restored = store.load()
    assert restored == settings
    assert restored.flow.scale_voltage(3) == 40
    with pytest.raises(ValueError):
        restored.flow.scale_voltage(5.1)
    with pytest.raises(ConfigError, match="device_duplicate_board"):
        ConnectionProfiles(boards=(BoardProfile("P1"), BoardProfile("p1")))


def test_tcp_and_modbus_checks_against_local_peer():
    app = QApplication.instance() or QApplication([])
    server = QTcpServer()
    assert server.listen(QHostAddress(QHostAddress.SpecialAddress.LocalHost))
    profile = replace(ConnectionProfiles().meter, host="127.0.0.1", port=server.serverPort())
    check = InstrumentCheck()
    received = bytearray()
    peers = []

    def accept():
        socket = server.nextPendingConnection()
        peers.append(socket)

        def reply():
            received.extend(bytes(socket.readAll()))
            if len(received) == 12:
                socket.write(pack(">HHHBBBH", 1, 0, 5, profile.unit_id, 4, 2, 123))

        socket.readyRead.connect(reply)
        if socket.bytesAvailable():
            reply()

    server.newConnection.connect(accept)
    try:
        basic = QSignalSpy(check.finished)
        check.start(profile)
        assert basic.count() or basic.wait(3000)
        app.processEvents()
        assert basic.at(0) == ["device_tcp_ok", ""]
        assert not received

        modbus = QSignalSpy(check.finished)
        check.start(profile, read_wt=True)
        assert modbus.count() or modbus.wait(3000)
        assert bytes(received) == wt_update_counter_request(profile.unit_id)
        assert modbus.at(0) == ["device_read_ok", "123"]
    finally:
        check.cancel()
        for socket in peers:
            socket.abort()
        server.close()


def test_home_opens_connections_and_saves_multiple_boards(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(connections, "serial_ports", lambda: [
        SerialPort("COM4", "USB Serial 1"), SerialPort("COM6", "USB Serial 2"),
    ])
    session = SimulationSession(MockClient(SimulationConfig.load()))
    window = MainWindow(ConfigManager.defaults(), session, tmp_path / "refprop.json")

    def edit(dialog):
        assert isinstance(dialog, connections.ConnectionDialog)
        dialog.port_scan.result(timeout=3)
        dialog.finish_scan()
        first = dialog.boards.currentWidget()
        assert first.port.itemText(0) == "COM4"
        first.port.setCurrentIndex(0)
        assert first.port.view().palette().color(first.port.view().backgroundRole()).name() == theme.SURFACE.lower()
        dialog.add_board()
        dialog.boards.currentWidget().port.setCurrentIndex(1)
        dialog.logger.host.setText("logger.local")
        dialog.save()
        return dialog.result()

    try:
        monkeypatch.setattr(QDialog, "exec", edit)
        button = window.home.findChild(QPushButton, "monitorConnections")
        button.click()
        saved = window.connection_store.load()
        assert [profile.port for profile in saved.boards] == ["COM4", "COM6"]
        assert saved.logger.host == "logger.local"
        assert not session.connected
    finally:
        window.close()
        app.processEvents()


def test_connection_dialog_recovers_an_invalid_profile_file(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(connections, "serial_ports", lambda: [])
    path = tmp_path / "connections.json"
    path.write_text("{not json", encoding="utf-8")
    store = ConnectionProfileStore(path)
    dialog = connections.ConnectionDialog(lambda key: key, store)
    try:
        assert dialog.load_error
        assert not dialog.save_button.isEnabled()
        dialog.reset_profiles()
        assert store.load() == ConnectionProfiles()
        assert dialog.save_button.isEnabled()
        assert dialog.restore_button.isHidden()
        assert list(tmp_path.glob("connections.json.invalid-*"))
    finally:
        dialog.close()
        app.processEvents()
