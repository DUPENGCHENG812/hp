from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from hp_atp.acquisition.registry import MeasurementItem
from hp_atp.communication.devices import DeviceSample
from hp_atp.experiment.archive_capture import ArchiveCapture
from hp_atp.models.measurement import Measurement
from hp_atp.storage.archive import Archive, analytics
from hp_atp.storage.archive_query import HistoryFilter, raw_query
from hp_atp.storage.archive_writer import DEFAULT_PROJECT
from hp_atp.storage.circuit_layout import SensorBinding

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def test_logger_stream_preserves_voltage_distinct_receipts_and_device_time(tmp_path):
    recording = ArchiveCapture(tmp_path, DEFAULT_PROJECT, {"name": "calibration"}, "HARDWARE", BASE)
    item = MeasurementItem("pressure", "Pressure", "Pa",
                           SensorBinding(source="logger", input_channel="CH1_1", input_unit="V",
                                         scale=1e6, offset=1e5))
    first = DeviceSample(1.5, "V", BASE, 1., measured_at=BASE - timedelta(seconds=1))
    repeat_device_stamp = DeviceSample(1.5, "V", BASE + timedelta(milliseconds=20), 1.,
                                      measured_at=first.measured_at)
    next_receipt = DeviceSample(1.5, "V", BASE + timedelta(milliseconds=40), 1.)
    recording.logger_samples([("CH1_1", sample) for sample in (first, repeat_device_stamp, next_receipt)],
                             [item], BASE + timedelta(milliseconds=50))
    run = recording.finish(BASE + timedelta(seconds=1)).result(10)
    selection = HistoryFilter(run_ids=(run,), kinds=("raw",))
    with analytics() as db:
        rows = raw_query(db, Archive(tmp_path), selection, (
            "measurement_id", "raw_value", "raw_unit", "value_si", "unit_si", "time_basis", "device_at",
        )).fetchall()
    assert [row[:-1] for row in rows] == [
        ("pressure", 1.5, "V", 1600000., "Pa", "device"),
        ("pressure", 1.5, "V", 1600000., "Pa", "pc_receive"),
    ]
    assert rows[0][-1] is not None and rows[1][-1] is None


def test_repeated_snapshots_do_not_create_samples_and_test_isolation(tmp_path):
    recording = ArchiveCapture(tmp_path, DEFAULT_PROJECT, {"name": "snapshot"}, "SIMULATION", BASE)
    session = SimpleNamespace(state="running", alarm=None, history=[])
    sim = Measurement("temp", BASE, 300., "K", "SIMULATION", "SIMULATED")
    test = Measurement("temp", BASE, 900., "K", "SIMULATION", "TEST_INPUT")
    missing = Measurement("temp", BASE, None, "K", "SIMULATION", "SIMULATED", "stale")
    for index, point in enumerate((sim, sim, test, missing, missing)):
        recording.capture({"temp": point}, {}, {}, BASE + timedelta(milliseconds=500 * index), session,
                          bindings={}, raw_samples={}, stability=None, cycle=None)
    run = recording.finish(BASE + timedelta(seconds=3)).result(10)
    selection = HistoryFilter(run_ids=(run,), kinds=("raw", "status"))
    with analytics() as db:
        result = raw_query(db, Archive(tmp_path), selection, ("kind", "value_si", "valid", "reason")).fetchall()
    assert result == [("raw", 300., True, None), ("status", None, False, "stale")]
