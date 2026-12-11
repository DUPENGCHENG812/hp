from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from hp_atp.storage.archive import Archive, analytics, csv_writer, utc, writer_lock
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, ArchiveWriter, Rotation, event

BASE = datetime(2026, 1, 3, 23, 59, 57, tzinfo=UTC)


def test_rotation_configuration_and_verified_parquet(tmp_path):
    writer = ArchiveWriter(tmp_path, DEFAULT_PROJECT, {"name": "thermal run"}, "SIMULATION", BASE,
                           rotation=Rotation(seconds=3))
    writer.submit("rows", BASE, [event("start")])
    writer.submit("condition", BASE + timedelta(seconds=1), {"name": "Second"})
    writer.submit("config", BASE + timedelta(seconds=2), {"gain": 3})
    writer.submit("rows", BASE + timedelta(seconds=3), [event("new date")])
    writer.submit("rows", BASE + timedelta(seconds=4), [event("next")])
    run_id = writer.finish(BASE + timedelta(seconds=5)).result(10)
    archive = Archive(tmp_path)
    segments = archive.list("segments", run_id=run_id)
    assert len(segments) == 2 and sum(item["rows"] for item in segments) == 6
    assert {item["status"] for item in segments} == {"verified"}
    assert all(archive.path(item["csv"]).exists() for item in segments)
    assert len(archive.list("configs", run_id=run_id)) == 2
    assert len(archive.list("conditions", run_id=run_id)) == 2
    with analytics() as db:
        outputs = [str(archive.path(item["parquet"])) for item in segments]
        assert db.execute("SELECT count(DISTINCT config_id), count(DISTINCT condition_id) "
                          "FROM read_parquet(?)", [outputs]).fetchone() == (2, 2)


def test_recovery_truncates_tail_and_rebuilds_portable_index(tmp_path):
    archive = Archive(tmp_path)
    project = archive.project("a project")
    run = archive.start_run(project["id"], "Interrupted run", "HARDWARE", BASE)
    segment = archive.register(run, str(uuid4()), "raw", BASE)
    spool = archive.path(segment["csv"])
    spool.parent.mkdir(parents=True)
    with spool.open("w", encoding="utf-8", newline="") as stream:
        writer = csv_writer(stream)
        writer.writeheader()
        writer.writerow(dict(sample_id="original", observed_at=utc(BASE), valid=True))
        stream.write("incomplete last line")
    with writer_lock(tmp_path):
        assert "verified" in archive.recover()[0]
        assert archive.recover() == []
    assert spool.with_suffix(".interrupted").read_text().endswith("incomplete last line")
    assert archive.get("runs", run["id"])["status"] == "interrupted"
    archive.database.unlink()
    moved = tmp_path.with_name(tmp_path.name + "-moved")
    tmp_path.rename(moved)
    reopened = Archive(moved)
    reopened.rebuild()
    assert reopened.get("segments", segment["id"])["rows"] == 1


def test_seal_validation_failure_retains_csv(tmp_path):
    archive = Archive(tmp_path)
    project = archive.project("test fixture")
    run = archive.start_run(project["id"], "duplicates", "SIMULATION", BASE)
    segment = archive.register(run, str(uuid4()), "raw", BASE)
    spool = archive.path(segment["csv"])
    spool.parent.mkdir(parents=True)
    with spool.open("w", encoding="utf-8", newline="") as stream:
        writer = csv_writer(stream)
        writer.writeheader()
        for _ in range(2):
            writer.writerow(dict(sample_id="duplicate", observed_at=utc(BASE)))
    with writer_lock(tmp_path):
        archive.recover()
    assert archive.get("segments", segment["id"])["status"] == "failed"
    assert spool.exists() and not archive.path(segment["parquet"]).exists()


def test_disk_reserve_and_test_isolation(tmp_path):
    writer = ArchiveWriter(tmp_path, DEFAULT_PROJECT, {"name": "space test"}, "SIMULATION", BASE,
                           rotation=Rotation(reserve=10**20))
    with pytest.raises(OSError, match="Insufficient free space"):
        writer.finish(BASE).result(5)
    archive = Archive(tmp_path)
    project = archive.project("test fixture")
    with pytest.raises(ValueError, match="cannot be archived"):
        archive.start_run(project["id"], "Test", "TEST", BASE)


def test_size_limit_and_bad_destination(tmp_path):
    writer = ArchiveWriter(tmp_path, DEFAULT_PROJECT, {"name": "size"}, "HARDWARE", BASE,
                           rotation=Rotation(bytes=1024))
    for index in range(5):
        writer.submit("rows", BASE + timedelta(milliseconds=index * 500), [event("message", "a" * 1500)])
    run_id = writer.finish(BASE + timedelta(seconds=5)).result(10)
    archive = Archive(tmp_path)
    assert len(archive.list("segments", run_id=run_id)) >= 5
    with pytest.raises(ValueError, match="escapes"):
        archive.path(Path("..", "outside"))


def test_bounded_ingest_reports_overflow_and_keeps_enqueued_batch(tmp_path, monkeypatch):
    from threading import Event
    release = Event()
    method = ArchiveWriter._write

    def held(self):
        assert release.wait(5)
        method(self)

    monkeypatch.setattr(ArchiveWriter, "_write", held)
    writer = ArchiveWriter(tmp_path, DEFAULT_PROJECT, {"name": "capacity"}, "SIMULATION", BASE, capacity=1)
    try:
        writer.submit("rows", BASE, [event("accepted")])
        with pytest.raises(OSError, match="queue is full"):
            writer.submit("rows", BASE, [event("rejected")])
    finally:
        release.set()
    with pytest.raises(OSError, match="queue is full"):
        writer.finish(BASE + timedelta(seconds=1)).result(10)
    archive = Archive(tmp_path)
    assert archive.get("runs", writer.run_id)["status"] == "incomplete"
    with analytics() as db:
        path = archive.path(archive.list("segments", run_id=writer.run_id)[0]["parquet"])
        assert db.execute("SELECT measurement_id FROM read_parquet(?) ORDER BY sequence",
                          [str(path)]).fetchall() == [("accepted",), ("stop",)]


def test_recover_replays_unindexed_change_and_repairs_missing_parquet(tmp_path):
    from hp_atp.storage.archive import atomic_json
    from hp_atp.storage.archive_maintenance import recover_archive
    writer = ArchiveWriter(tmp_path, DEFAULT_PROJECT, {"name": "reconciliation"}, "SIMULATION", BASE)
    writer.submit("rows", BASE, [event("observation")])
    run_id = writer.finish(BASE + timedelta(seconds=1)).result(10)
    archive = Archive(tmp_path)
    run = archive.get("runs", run_id)
    atomic_json(archive.path(archive.metadata_path("runs", run)), {**run, "name": "renamed"})
    segment = archive.list("segments", run_id=run_id)[0]
    archive.path(segment["parquet"]).unlink()
    assert recover_archive(tmp_path)
    assert archive.get("runs", run_id)["name"] == "renamed"
    assert archive.path(segment["parquet"]).is_file()
