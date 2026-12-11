from datetime import UTC, datetime
from dataclasses import replace

from openpyxl import load_workbook
import pytest

from hp_atp.acquisition.airflow import airflow_formula, with_fan_airflow
from hp_atp.acquisition.circuit_readings import evaluated_formulas
from hp_atp.acquisition.monitor import MonitorValue
from hp_atp.acquisition.trend_buffer import read_history
from hp_atp.communication.mock_client import MockClient
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.experiment.recorder import Recorder
from hp_atp.models.circuit_analysis import CircuitAnalysis, Formula, sensor_variable
from hp_atp.models.measurement import DataSource, Measurement, RunOrigin
from hp_atp.simulation.config import SimulationConfig
from hp_atp.storage.experiment_excel import export_experiment_excel


def test_airflow_uses_original_provenance_and_can_feed_expressions():
    stamp = datetime.now(UTC)
    feedback = Measurement("fb_sa_fan", stamp, 500, "rpm", RunOrigin.HARDWARE, DataSource.MEASURED)
    formula = airflow_formula("sa_fan", "rpm / 2 + rpm ** 2 / 10000")
    frame = with_fan_airflow({feedback.channel_id: feedback}, {"sa_fan": formula})
    assert frame["sa_fan_airflow"] == replace(feedback, channel_id="sa_fan_airflow", unit_si="m³/s",
                                             value_si=275 / 3600)
    analysis = CircuitAnalysis(formulas=(Formula("Volume", sensor_variable("sa_fan_airflow") + " * 3600",
                                                 "m³/h", "volume"),))
    value, time = evaluated_formulas(analysis, frame, {})["volume"]
    assert value == pytest.approx(275)
    assert time == stamp
    assert with_fan_airflow({feedback.channel_id: feedback}, {})["sa_fan_airflow"].invalid_reason == "airflow_unconfigured"
    stale = replace(feedback, value_si=None, invalid_reason="stale")
    assert with_fan_airflow({stale.channel_id: stale}, {"sa_fan": formula})["sa_fan_airflow"].invalid_reason == "stale"
    bad = airflow_formula("sa_fan", "rpm / (rpm - 500)")
    assert with_fan_airflow({feedback.channel_id: feedback}, {"sa_fan": bad})["sa_fan_airflow"].invalid_reason == "airflow_invalid"
    with pytest.raises(ValueError):
        airflow_formula("sa_fan", "speed * 2")


def test_monitor_record_airflow_exports_and_reopens(tmp_path):
    stamp = datetime.now(UTC)
    rec = Recorder(tmp_path, utcnow=lambda: stamp)
    session = SimulationSession(MockClient(SimulationConfig.load()))
    channel = "measurement:sa_fan_airflow"
    folder = rec.start({"name": "Synthetic test"}, session,
                       monitor_channels={channel: "SA fan airflow"}, origin="HARDWARE")
    rec.capture_monitor({channel: MonitorValue(.125, "m³/s", stamp, "MEASURED")}, stamp)
    rec.stop()
    data = read_history(folder / "monitor_data.csv", {channel})
    assert list(data.series[channel]) == [(stamp.timestamp(), .125)]
    result = export_experiment_excel(folder, tmp_path / "airflow.xlsx", "UTC", {})
    book = load_workbook(result, read_only=True)
    rows = list(book.active.values)
    book.close()
    assert rows[0] == ("UTC", "SA fan airflow [m³/s]")
    assert rows[1][1] == .125


def test_default_simulation_record_keeps_calculated_fan_airflow(tmp_path):
    stamp = datetime.now(UTC)
    rec = Recorder(tmp_path, utcnow=lambda: stamp)
    session = SimulationSession(MockClient(SimulationConfig.load(), utcnow=lambda: stamp))
    session.connect()
    session.tick()
    folder = rec.start({"name": "Synthetic simulation"}, session)
    sample = Measurement("sa_fan_airflow", stamp, .2, "m³/s", RunOrigin.SIMULATION, DataSource.SIMULATED)
    simulated = {"sa_fan_airflow": sample, "ea_fan_airflow": replace(
        sample, channel_id="ea_fan_airflow", source=DataSource.TEST_INPUT,
    )}
    rec.capture(session, simulated)
    rec.stop()
    data = read_history(folder / "measurements.csv", {"measurement:sa_fan_airflow", "measurement:ea_fan_airflow"})
    assert list(data.series["measurement:sa_fan_airflow"]) == [(stamp.timestamp(), .2)]
    assert "measurement:ea_fan_airflow" not in data.series


def test_airflow_respects_calibration_range():
    stamp = datetime.now(UTC)
    feedback = Measurement("fb_sa_fan", stamp, 1200, "rpm", RunOrigin.HARDWARE, DataSource.MEASURED)
    formula = airflow_formula("sa_fan", "rpm / 2")
    outside = with_fan_airflow({feedback.channel_id: feedback}, {"sa_fan": formula}, {"sa_fan": (400, 1000)})
    assert outside["sa_fan_airflow"].invalid_reason == "airflow_out_of_range"
    assert outside["sa_fan_airflow"].value_si is None
    inside = with_fan_airflow({feedback.channel_id: feedback}, {"sa_fan": formula}, {"sa_fan": (400, 1500)})
    assert inside["sa_fan_airflow"].value_si == pytest.approx(600 / 3600)


def test_old_independent_airflow_definitions_do_not_return_as_live_channels(tmp_path):
    import json

    from hp_atp.acquisition.airflow import RETIRED_AIRFLOW_CHANNELS
    from hp_atp.acquisition.registry import MeasurementRegistry
    from hp_atp.simulation.config import load_channels

    path = tmp_path / "measurements.json"
    registry = MeasurementRegistry(path, load_channels(), str)
    registry.load()
    doc = json.loads(path.read_text(encoding="utf-8"))
    for key in RETIRED_AIRFLOW_CHANNELS:
        doc["items"].append({"id": key, "name": key, "unit": "m³/s", "binding": {"display_channel": key}})
    path.write_text(json.dumps(doc), encoding="utf-8")
    registry.load()
    assert set(item.id for item in registry.items).isdisjoint(RETIRED_AIRFLOW_CHANNELS)
    assert {"sa_fan_airflow", "ea_fan_airflow"}.issubset(item.id for item in registry.items)
    assert "sa_airflow" in path.read_text()
