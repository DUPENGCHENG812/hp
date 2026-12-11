from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from openpyxl import load_workbook

from hp_atp.storage.archive import Archive, analytics, utc
from hp_atp.storage.archive_maintenance import backup, import_legacy, rebuild_archive, restore
from hp_atp.storage.archive_query import (
    Cancellation,
    HistoryFilter,
    aligned_query,
    export,
    query_plan,
    raw_query,
    trend_query,
)
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, ArchiveWriter

BASE = datetime(2026, 1, 15, tzinfo=UTC)


@pytest.fixture
def recording(tmp_path):
    writer = ArchiveWriter(tmp_path / "archive", DEFAULT_PROJECT, {"name": "synthetic"}, "SIMULATION", BASE)
    values = [5, 9, None, -4, 6, 21]
    for index, value in enumerate(values):
        stamp = BASE + timedelta(milliseconds=index * 500)
        writer.submit("rows", stamp, [{"kind": "raw", "measurement_id": "temp", "unit_si": "K", "value_si": value,
                                       "device_id": "fixture", "source": "SIMULATED", "valid": value is not None}])
    run = writer.finish(BASE + timedelta(seconds=4)).result(10)
    return Archive(tmp_path / "archive"), run


def test_history_filters_and_wide_statistics(recording):
    archive, run = recording
    view = HistoryFilter(run_ids=(run,), device_ids=("fixture",), kinds=("raw",))
    with analytics() as db:
        data = aligned_query(db, archive, view, ("temp", "missing"), 1000).fetchall()
        assert len(data) == 3
        assert data[0][5:12] == (7., 5., 9., 2., 2, 2, 1.)
        assert data[1][5:12] == (-4., -4., -4., 0., 1, 2, .5)
        assert data[0][12:] == (None, None, None, None, 0, 0, None)
        trend = trend_query(db, archive, view, 10000).fetchall()
        assert {row[3] for row in trend} == {None, -4., 21.}
        assert raw_query(db, archive, replace(view, valid=False), ("value_si",)).fetchall() == [(None,)]
        assert raw_query(db, archive, replace(view, device_ids=("'; DROP TABLE runs; --",)),
                         ("value_si",)).fetchall() == []
    assert len(query_plan(archive, view)[0]) == 1
    assert not query_plan(archive, replace(view, start=utc(BASE + timedelta(days=1))))[0]


def test_stable_intervals_and_exports(recording, tmp_path):
    archive, run = recording
    run_document = archive.get("runs", run)
    automatic = archive.interval(run_document, BASE, BASE + timedelta(seconds=2), "automatic", {"span_k": 1.0})
    archive.interval(run_document, BASE + timedelta(seconds=2), BASE + timedelta(seconds=3),
                     "manual", revises=automatic["id"])
    selection = HistoryFilter(run_ids=(run,), stable_only=True, kinds=("raw",))
    with analytics() as db:
        assert raw_query(db, archive, selection, ("value_si",)).fetchall() == [(6.,), (21.,)]
        assert len(raw_query(db, archive, replace(selection, interval_ids=(automatic["id"],)),
                             ("value_si",)).fetchall()) == 4
    columns = ("observed_at", "value_si")
    xlsx = tmp_path / "sheet.xlsx"
    assert export(archive, selection, xlsx, columns=columns, sheet_rows=2) == 2
    book = load_workbook(xlsx, read_only=True)
    assert len(book.sheetnames) == 2
    assert list(book["Data 1"].values)[1][1] == 6
    book.close()
    assert export(archive, selection, tmp_path / "data.csv", columns=columns) == 2
    assert export(archive, selection, tmp_path / "data.parquet", columns=columns) == 2
    cancelled = Cancellation()
    cancelled.cancel()
    from concurrent.futures import CancelledError
    with pytest.raises(CancelledError):
        export(archive, selection, tmp_path / "cancel.xlsx", cancel=cancelled)
    assert not list(tmp_path.glob("*.partial"))


def test_verified_backup_restore_and_corrupt_index(recording, tmp_path):
    archive, run_id = recording
    made = backup(archive, tmp_path / "mirror", (run_id,))
    destination = restore(made, tmp_path / "restored")
    recovered = Archive(destination)
    selection = HistoryFilter(run_ids=(run_id,), measurements=("temp",))
    with analytics() as db:
        assert len(raw_query(db, recovered, selection, ("value_si",)).fetchall()) == 6
    recovered.database.write_text("bad SQLite", encoding="utf-8")
    original = rebuild_archive(destination)
    assert (original / "catalog.sqlite").read_text() == "bad SQLite"
    assert Archive(destination).get("runs", run_id)["status"] == "closed"


def test_old_csv_retained_and_idempotent(tmp_path):
    legacy = tmp_path / "old"
    legacy.mkdir()
    path = legacy / "monitor_data.csv"
    path.write_text("timestamp,key,value,unit,source,valid\n"
                    f"{utc(BASE)},measurement:s1,3.1,Pa,MEASURED,1\n", encoding="utf-8")
    archive = Archive(tmp_path / "archive")
    run = import_legacy(archive, legacy)
    again = import_legacy(archive, legacy)
    assert run["id"] == again["id"]
    assert archive.path(archive.run_path(run) / "legacy-original" / path.name).read_bytes() == path.read_bytes()
    with analytics() as db:
        assert raw_query(db, archive, HistoryFilter(run_ids=(run["id"],)),
                         ("measurement_id", "time_basis", "device_at")).fetchall() == [
                             ("measurement:s1", "legacy_snapshot", None),
                         ]


def test_incremental_backup_of_sealed_block_before_record_stop(recording, tmp_path):
    from hp_atp.storage.archive_maintenance import mirror_sealed
    archive, run_id = recording
    run = archive.get("runs", run_id)
    archive.save("runs", {**run, "status": "recording", "end": None})
    mirror = mirror_sealed(archive, tmp_path / "network-fixture")
    assert mirror is not None
    assert mirror_sealed(archive, tmp_path / "network-fixture") is None
    restored = Archive(restore(mirror, tmp_path / "new-local"))
    assert restored.get("runs", run_id)["status"] == "backup_checkpoint"
    assert restored.get("runs", run_id)["end"] == utc(BASE + timedelta(seconds=4))
    assert len(restored.list("segments", run_id=run_id)) == 2
