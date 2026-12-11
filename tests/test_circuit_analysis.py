from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from PySide6.QtNetwork import QHostAddress, QTcpServer
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from hp_atp.acquisition.circuit_readings import CircuitReadings, evaluated_formulas, flash_points
from hp_atp.communication.logger_console import LoggerTransport, parse_channels, parse_identity, parse_value, read_command
from hp_atp.communication.profiles import ConnectionProfiles
from hp_atp.core.config_manager import ConfigError
from hp_atp.models.circuit_analysis import CircuitAnalysis, Formula, PointDefinition, sensor_variable
from hp_atp.models.measurement import DataSource, Measurement, RunOrigin
from hp_atp.simulation.config import load_channels
from hp_atp.storage.circuit_layout import CircuitNode, CircuitStore, CircuitLayout, SavedCircuit, SensorBinding


def test_circuit_store_and_live_pipeline_share_bindings(tmp_path):
    base = CircuitLayout.template()
    p = CircuitNode("press", "pressure_sensor", 0, 0, sensor=SensorBinding("high", "logger", input_channel="P1"))
    t = CircuitNode("temp", "temperature_sensor", 0, 0, sensor=SensorBinding("discharge", "logger", input_channel="T1"))
    point = PointDefinition("A", "Discharge", p.id, t.id)
    formula = Formula("Test", f"{sensor_variable(t.id)} + h_A", "test", "calculation")
    original = SavedCircuit("loop", "Loop", replace(base, nodes=(*base.nodes, p, t)), CircuitAnalysis(1, (formula,), (point,)))
    store = CircuitStore(tmp_path / "circuits.json")
    updated = store.load().put(original).bind_active(p.id, replace(p.sensor, input_channel="P2"))
    store.save(updated)
    diagram = store.load().active
    assert diagram.analysis == original.analysis
    assert diagram.layout.nodes[-2].sensor.input_channel == "P2"

    service = CircuitReadings(load_channels())
    now = datetime.now(UTC)
    service.set_device_value("logger", "", "P2", 5000, "kPa", now, 2)
    service.set_device_value("logger", "", "T1", 30, "°C", now, 2)
    frame = service.resolve(diagram, {}, False, now)
    assert frame[p.id].value_si == 5e6
    assert frame[t.id].value_si == pytest.approx(303.15)
    assert frame[t.id].origin == RunOrigin.HARDWARE

    def flash(pair, pressure, temperature):
        assert pair == "PT"
        assert (pressure, temperature) == pytest.approx((5e6, 303.15))
        return SimpleNamespace(enthalpy_j_kg=250_000)

    result = flash_points(diagram.analysis.points, frame, SimpleNamespace(flash=flash))
    assert evaluated_formulas(diagram.analysis, frame, result)[formula.key][0] == pytest.approx(250303.15)
    assert service.comparison("p", 100, now, 1) is None
    assert service.comparison("p", 125, now + timedelta(seconds=1), 1) == 25
    simulated = {"high": Measurement("high", now, 4e6, "Pa", RunOrigin.SIMULATION, DataSource.SIMULATED)}
    sim_frame = service.resolve(diagram, simulated, True, now)
    assert sim_frame[p.id].value_si == 4e6
    assert t.id not in sim_frame
    assert not service.resolve(diagram, {}, False, now + timedelta(seconds=3))


def test_formula_rejects_calls_and_reports_missing_values():
    with pytest.raises(ConfigError):
        Formula("invalid", "__import__('os')", "", "x")
    formula = Formula("Ratio", "x / y", "1", "r")
    with pytest.raises(KeyError):
        formula.evaluate({"x": 3})
    with pytest.raises(ZeroDivisionError):
        formula.evaluate({"x": 3, "y": 0})


def test_logger_native_responses():
    assert parse_identity("*IDN HIOKI,LR8450,123456789,V1.10\r\n").startswith("HIOKI · LR8450")
    assert parse_identity("HIOKI,LR8450-01,123456789,V1.10").startswith("HIOKI · LR8450-01")
    with pytest.raises(ValueError, match="logger_identity_invalid"):
        parse_identity("HIOKI,LR8410,123456789,V1.10")
    assert parse_channels(":MEMORY:TARCH CH1_1,CH1_2\r\n", hioki=True) == ["CH1_1", "CH1_2"]
    assert parse_channels("CH2_1\n", hioki=True) == ["CH2_1"]
    assert parse_channels(":MEMORY:TARCH\n", hioki=True) == []
    assert parse_value(":MEMORY:VREAL +2.55000E+01\r\n", "degC", hioki=True) == (25.5, "degC")
    assert parse_value("+1.23000E-02\n", "V", hioki=True) == (0.0123, "V")
    with pytest.raises(ValueError, match="logger_no_sample"):
        parse_value(":MEMORY:VREAL 9.99999E+99", "degC", hioki=True)


def test_logger_command_transport_with_local_fixture():
    app = QApplication.instance() or QApplication([])
    server = QTcpServer()
    assert server.listen(QHostAddress(QHostAddress.SpecialAddress.LocalHost))
    transport = LoggerTransport()
    profile = replace(ConnectionProfiles().logger, host="127.0.0.1", port=server.serverPort())
    peers = []
    traffic = []

    def accept():
        peer = server.nextPendingConnection()
        peers.append(peer)

        def reply():
            command = bytes(peer.readAll())
            traffic.append(command)
            if b"CHANNELS?" in command:
                peer.write(b"U1-01,U1-02\r\n")
            elif command == b"*IDN?\r\n":
                peer.write(b"*IDN HIOKI,LR8450,123456789,V1.10\r\n")
            elif command == b":MEMORY:TARCH? UNIT1\r\n":
                peer.write(b":MEMORY:TARCH CH1_1,CH1_2\r\n")
            elif command == b":MEMORY:VREAL? CH1_1\r\n":
                peer.write(b":MEMORY:VREAL +2.55000E+01\r\n")
            else:
                peer.write(b"25.5,degC\r\n")

        peer.readyRead.connect(reply)
        if peer.bytesAvailable():
            reply()

    server.newConnection.connect(accept)
    try:
        def query(request):
            result = QSignalSpy(transport.completed)
            transport.submit(profile, request)
            assert result.count() or result.wait(3000)
            status, raw, elapsed = result.at(0)
            assert status == "logger_received" and elapsed >= 0
            return raw

        channels = parse_channels(query("CHANNELS?"))
        assert channels == ["U1-01", "U1-02"]
        assert parse_value(query(read_command("READ? {channel}", channels[0])), "") == (25.5, "degC")
        assert parse_identity(query("*IDN?")).startswith("HIOKI · LR8450")
        native_channels = parse_channels(query(":MEMORY:TARCH? UNIT1"), hioki=True)
        assert native_channels == ["CH1_1", "CH1_2"]
        raw = query(read_command(":MEMORY:VREAL? {channel}", native_channels[0]))
        assert parse_value(raw, "degC", hioki=True) == (25.5, "degC")
        assert traffic == [
            b"CHANNELS?\r\n", b"READ? U1-01\r\n", b"*IDN?\r\n",
            b":MEMORY:TARCH? UNIT1\r\n", b":MEMORY:VREAL? CH1_1\r\n",
        ]
    finally:
        transport.cancel()
        for peer in peers:
            peer.abort()
        server.close()
        app.processEvents()


def test_background_logger_reads_bound_channel_and_invalidates_no_data():
    from hp_atp.communication.circuit_logger import CircuitLogger

    app = QApplication.instance() or QApplication([])
    server = QTcpServer()
    assert server.listen(QHostAddress(QHostAddress.SpecialAddress.LocalHost))
    profile = replace(ConnectionProfiles().logger, host="127.0.0.1", port=server.serverPort())
    readings = CircuitReadings(load_channels())
    logger = CircuitLogger(SimpleNamespace(load=lambda: SimpleNamespace(logger=profile)), readings, None)
    base = CircuitLayout.template()
    node = CircuitNode("pressure", "sensor", 0, 0, sensor=SensorBinding(
        "high", "logger", input_channel="CH2_3", input_unit="MPa", scale=1e6,
    ))
    diagram = SavedCircuit("test", "Test", replace(base, nodes=(*base.nodes, node)))
    peers = []
    requests = []
    reply_invalid = False

    def accept():
        peer = server.nextPendingConnection()
        peers.append(peer)
        buffer = bytearray()

        def reply():
            buffer.extend(bytes(peer.readAll()))
            if buffer.endswith(b"\r\n"):
                requests.append(bytes(buffer))
                buffer.clear()
                peer.write(b":MEMORY:VREAL 9.99999E+99\r\n" if reply_invalid else b":MEMORY:VREAL 2.5\r\n")

        peer.readyRead.connect(reply)
        if peer.bytesAvailable():
            reply()

    server.newConnection.connect(accept)
    try:
        logger.configure(diagram)
        for index, expected in enumerate((2.5e6, None), 1):
            reply_invalid = expected is None
            for _ in range(400):
                QTest.qWait(2)
                logger.poll()
                value = logger.latest.get("CH2_3")
                if len(requests) >= index and value is not None and (value.reason is not None) == (expected is None):
                    break
            else:
                pytest.fail("No matching Logger sample")
            frame = readings.resolve(diagram, {}, False, datetime.now(UTC))
            assert (frame[node.id].value_si if node.id in frame else None) == expected
        assert len(requests) >= 2 and all(request == b":MEMORY:VREAL? CH2_3\r\n" for request in requests)
        assert len(peers) == 1
        assert readings.connection_state(node.sensor) == "logger_no_sample"
    finally:
        logger.cancel()
        for peer in peers:
            peer.abort()
        server.close()
        app.processEvents()


def test_formula_dependencies_can_use_measured_and_defined_values():
    from hp_atp.models.circuit_analysis import formula_variable
    from hp_atp.thermodynamics.cycle import CycleResult, Metric

    first = Formula("First", f"{sensor_variable('sensor')} * m_ratio", "Pa", "first")
    second = Formula("Second", f"{formula_variable(first.key)} + 1", "Pa", "second")
    config = CircuitAnalysis(formulas=(second, first))
    stamp = datetime.now(UTC)
    sensor = Measurement("sensor", stamp, 2, "Pa", RunOrigin.HARDWARE, DataSource.MEASURED)
    cycle = CycleResult(stamp, {}, {"ratio": Metric(3)}, DataSource.DERIVED)
    result = evaluated_formulas(config, {"sensor": sensor}, {}, cycle=cycle)
    assert result == {"first": (6, stamp), "second": (7, stamp)}
    assert evaluated_formulas(config, {}, {}, cycle=cycle) == {"first": (None, None), "second": (None, None)}


def test_comparison_keeps_only_current_time_window_and_predecessor():
    service = CircuitReadings(load_channels())
    start = datetime.now(UTC)
    for index in range(3600):
        result = service.comparison("p", float(100 + index), start + timedelta(seconds=index), 60)
        if index >= 60:
            assert result == pytest.approx(6000 / (100 + index - 60))
    assert len(service.history["p"]) == 61
