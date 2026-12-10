import csv
from datetime import UTC, datetime, timedelta
import json
import pytest

from hp_atp.acquisition.trend_buffer import TrendBuffer, read_history
from hp_atp.communication.mock_client import MockClient
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.experiment.recorder import Recorder
from hp_atp.simulation.config import SimulationConfig
from hp_atp.storage.experiment_files import ExperimentFiles, export_experiment
from hp_atp.thermodynamics.cycle import analyze


def fake_timeline(clock, base=datetime(2026, 1, 1, tzinfo=UTC)):
    """Wall-clock sample stamps must follow the injected clock, not the system clock."""
    return lambda: base + timedelta(seconds=clock[0])


def test_recording_pause_history_and_provenance(tmp_path, caplog):
    caplog.set_level("INFO", logger="hp_atp")
    clock = [0.0]
    now = fake_timeline(clock)
    session = SimulationSession(MockClient(SimulationConfig.load(), lambda: clock[0], now))
    recorder = Recorder(tmp_path, lambda: clock[0], now)
    session.connect()
    folder = recorder.start({"name": "test", "charge_kg": "0.7"}, session)
    session.tick()
    recorder.capture(session)
    recorder.capture(session)
    recorder.pause(session)
    clock[0] += 20
    session.tick()
    recorder.capture(session)
    recorder.pause(session)
    clock[0] += 2
    session.tick()
    recorder.capture(session)
    recorder.stop()
    assert recorder.history() == [folder]
    with (folder / "measurements.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    pressure = [row for row in rows if row["channel"] == "high"]
    assert [float(row["elapsed_s"]) for row in pressure] == [0, 2]
    assert all(row["origin"] == "SIMULATION" and row["unit_si"] == "Pa" for row in pressure)
    assert len(read_history(folder / "measurements.csv", {"high"}).series["high"]) == 2
    assert "Experiment stopped" in (folder / "experiment.log").read_text()


def test_live_cache_is_bounded():
    buffer = TrendBuffer(5)
    for index in range(100):
        buffer.append("high", index, 1)
    assert list(buffer.series["high"])[0] == (95, 1)


def test_measurements_and_calculations_share_recording_window_and_timeline(tmp_path):
    # Start with one sample that predates recording so the window filter is exercised.
    time = [-0.1]
    now = fake_timeline(time)
    session = SimulationSession(MockClient(SimulationConfig.load(), lambda: time[0], now))
    recorder = Recorder(tmp_path, lambda: time[0], now)
    session.connect()
    session.tick()
    previous_result = analyze(session.measurements, None, False)
    context = {"refrigerant": "R134a", "refprop_version": "10.0", "approach_channels": ("air_out", "air_in")}
    time[0] = 0.0
    folder = recorder.start({"name": "timing", "fluid": "R744"}, session, calculation_settings=context)
    recorder.capture(session)
    recorder.capture_calculated(previous_result)
    time[0] = 0.5
    session.tick()
    recorder.capture(session)
    result = analyze(session.measurements, None, False)
    time[0] = 0.8
    recorder.capture_calculated(result)
    recorder.capture_calculated(result)
    recorder.stop()

    with (folder / "measurements.csv").open(encoding="utf-8", newline="") as stream:
        pressure = [row for row in csv.DictReader(stream) if row["channel"] == "high"]
    with (folder / "calculated_data.csv").open(encoding="utf-8", newline="") as stream:
        ratio = [row for row in csv.DictReader(stream) if row["metric"] == "ratio"]
    assert len(pressure) == len(ratio) == 1
    assert pressure[0]["timestamp"] == ratio[0]["timestamp"] == result.timestamp.isoformat()
    assert pressure[0]["elapsed_s"] == ratio[0]["elapsed_s"] == "0.5"

    export_directory = tmp_path / "exports"
    export_directory.mkdir()
    exported = export_experiment(folder, export_directory)
    metadata = json.loads((exported / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["fluid"] == "R744"
    assert metadata["calculation_settings"]["refrigerant"] == "R134a"
    assert metadata["calculation_settings"]["approach_channels"] == ["air_out", "air_in"]
    assert (exported / "measurements.csv").read_bytes() == (folder / "measurements.csv").read_bytes()

    from openpyxl import load_workbook
    from hp_atp.storage.experiment_excel import export_experiment_excel

    workbook = load_workbook(export_experiment_excel(folder, tmp_path / "legacy.xlsx", "Time (UTC)", {}))
    header, sample = list(workbook.active.values)
    assert header[0] == "Time (UTC)"
    assert sample[header.index("high [Pa]")] == float(pressure[0]["value_si"])
    assert sample[header.index("ratio [1]")] == float(ratio[0]["value_si"])
    workbook.close()


def test_csv_writer_surfaces_failure_and_closes(tmp_path):
    files = ExperimentFiles(tmp_path, {"name": "bad disk"})
    append_path = files.path("alarms")
    append_path.unlink()
    append_path.mkdir()
    files.append("alarms", [{"alarm": "high"}])
    with pytest.raises(OSError, match="Unable to append alarms.csv"):
        files.close()


def test_monitor_recording_exports_only_selected_fields(tmp_path):
    import csv
    from datetime import UTC, datetime

    from hp_atp.acquisition.monitor import MonitorValue
    from hp_atp.communication.mock_client import MockClient
    from hp_atp.core.simulation_session import SimulationSession
    from hp_atp.experiment.recorder import Recorder
    from hp_atp.simulation.config import SimulationConfig
    from hp_atp.storage.experiment_files import export_experiment

    stamp = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    recorder = Recorder(tmp_path / "experiments")
    session = SimulationSession(MockClient(SimulationConfig.load()))
    directory = recorder.start({"name": "Monitor"}, session, monitor_channels={
        "measurement:a": "Pressure", "metric:ratio": "Ratio",
    })
    recorder.capture_monitor({
        "measurement:a": MonitorValue(100000, "Pa", stamp, "MEASURED"),
        "metric:ratio": MonitorValue(None, "1", None, "DERIVED"),
        "metric:te": MonitorValue(275, "K", stamp, "DERIVED"),
    }, stamp)
    later = stamp.replace(second=1)
    recorder.capture_monitor({
        "measurement:a": MonitorValue(110000, "Pa", later, "MEASURED"),
        "metric:ratio": MonitorValue(2.1, "1", later, "DERIVED"),
    }, later)
    recorder.stop()
    export = export_experiment(directory, tmp_path)
    with (export / "monitor_data.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(row["key"], row["value"], row["valid"]) for row in rows] == [
        ("measurement:a", "100000", "1"), ("metric:ratio", "", "0"),
        ("measurement:a", "110000", "1"), ("metric:ratio", "2.1", "1"),
    ]


    from openpyxl import load_workbook
    from hp_atp.storage.experiment_excel import export_experiment_excel

    workbook = load_workbook(export_experiment_excel(directory, tmp_path / "monitor.xlsx", "Time (UTC)", {}))
    assert list(workbook.active.values) == [
        ("Time (UTC)", "Pressure [Pa]", "Ratio [1]"),
        (stamp.replace(tzinfo=None), 100000, None),
        (later.replace(tzinfo=None), 110000, 2.1),
    ]
    workbook.close()


def test_csv_batches_reuse_stream_and_preserve_row_order(tmp_path):
    import csv

    files = ExperimentFiles(tmp_path, {"name": "batched"})
    with files.batch():
        files.append("alarms", [{"alarm": "first"}])
        files.append("control_data", [{"signal": "mode", "value": "manual"}])
        files.append("alarms", [{"alarm": "second"}])
    files._pending[-1].result(timeout=2)
    stream, _ = files._streams["alarms"]
    files.append("alarms", [{"alarm": "third"}])
    files._pending[-1].result(timeout=2)
    assert files._streams["alarms"][0] is stream
    assert files.queue_peak == 1
    files.close()
    assert stream.closed
    with files.path("alarms").open(encoding="utf-8", newline="") as source:
        assert [row["alarm"] for row in csv.DictReader(source)] == ["first", "second", "third"]


def test_csv_finish_is_nonblocking_and_reports_write_failure(tmp_path, monkeypatch):
    from threading import Event

    entered, release = Event(), Event()
    files = ExperimentFiles(tmp_path, {"name": "slow failure"})
    original = files._write

    def slow_failure(name, rows):
        entered.set()
        assert release.wait(3)
        original(name, rows)

    monkeypatch.setattr(files, "_write", slow_failure)
    path = files.path("alarms")
    path.unlink()
    path.mkdir()
    files.append("alarms", [{"alarm": "high"}])
    try:
        assert entered.wait(2)
        future = files.finish()
        assert not future.done()
        assert files.finish() is future
    finally:
        release.set()
    with pytest.raises(OSError, match="Unable to append alarms"):
        future.result(timeout=2)
