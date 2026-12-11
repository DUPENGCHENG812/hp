import json
import shutil
from datetime import UTC, datetime, timedelta

import pytest

from hp_atp.storage.archive import Archive
from hp_atp.storage.archive_maintenance import mirror_sealed, restore
from hp_atp.storage.archive_retention import (
    backup_state,
    cleanup_candidates,
    cleanup_staging,
    cloud_receipt,
    validate_locations,
)
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, ArchiveWriter

NOW = datetime.now(UTC)
LATER = NOW + timedelta(days=3)


@pytest.fixture
def sealed(tmp_path):
    archive = Archive(tmp_path / "archive")
    writer = ArchiveWriter(archive.root, DEFAULT_PROJECT, {"name": "fixture"}, "SIMULATION", NOW)
    writer.submit("rows", NOW, [{"kind": "raw", "measurement_id": "fixture", "value_si": 2, "valid": True}])
    run = writer.finish(NOW + timedelta(seconds=1)).result(10)
    segment = next(item for item in archive.list("segments", run_id=run) if item["kind"] == "raw")
    sync = tmp_path / "sync"
    sync.mkdir()
    target = mirror_sealed(archive, sync)
    return archive, segment, sync, target


def test_local_copy_cloud_verification_and_authorized_retention(sealed, tmp_path):
    archive, item, sync, target = sealed
    assert backup_state(archive, sync, onedrive=True)[0] == "cloud_pending"
    assert not cleanup_candidates(archive, sync, 1, mode="parquet", now=LATER)
    with pytest.raises(ValueError, match="separate"):
        cloud_receipt(archive, sync, target)
    downloaded = shutil.copytree(target, tmp_path / "download")
    receipt = cloud_receipt(archive, sync, downloaded)
    assert item["id"] in receipt["segments"]
    assert backup_state(archive, sync, onedrive=True)[0] == "verified"
    assert cleanup_candidates(archive, sync, 1, mode="parquet", now=LATER)
    assert not cleanup_candidates(archive, sync, 7, mode="parquet", now=LATER)
    assert not cleanup_candidates(archive, sync, 1, mode="full", now=LATER)
    with pytest.raises(ValueError, match="authorization"):
        cleanup_staging(archive, sync, 1, (item["id"],), mode="parquet", now=LATER)
    assert cleanup_staging(archive, sync, 1, (item["id"],), mode="parquet", authorized=True, now=LATER) == 1
    assert not archive.path(item["csv"]).exists()
    assert archive.path(item["parquet"]).exists()
    assert (target / item["csv"]).exists()
    assert mirror_sealed(archive, sync) is None
    second = mirror_sealed(archive, tmp_path / "second-sync")
    restored_without_staging = Archive(restore(second, tmp_path / "restored-archive-only"))
    assert not restored_without_staging.path(item["csv"]).exists()
    assert restored_without_staging.path(item["parquet"]).is_file()
    assert mirror_sealed(restored_without_staging, tmp_path / "next-sync")
    recovered = Archive(restore(downloaded, tmp_path / "restored"))
    assert recovered.path(item["csv"]).is_file()
    assert recovered.get("segments", item["id"])["rows"] == 1
    assert archive.capacity()["staging_bytes"] < recovered.capacity()["staging_bytes"]


def test_corrupt_backup_and_catalog_mismatch_block_cleanup(sealed, tmp_path):
    archive, item, sync, target = sealed
    corrupted = shutil.copytree(target, tmp_path / "download")
    data = corrupted / item["csv"]
    data.write_bytes(b"?" + data.read_bytes()[1:])
    with pytest.raises(OSError, match="checksum"):
        cloud_receipt(archive, sync, corrupted)
    download = shutil.copytree(target, tmp_path / "download-ok")
    cloud_receipt(archive, sync, download)
    manifest = archive.path(archive.metadata_path("segments", item))
    original = manifest.read_text(encoding="utf-8")
    manifest.write_text(json.dumps({**item, "rows": 2}), encoding="utf-8")
    with pytest.raises(OSError, match="index and manifest"):
        cleanup_staging(archive, sync, 1, (item["id"],), mode="parquet", authorized=True, now=LATER)
    manifest.write_text(original, encoding="utf-8")
    (target / item["csv"]).write_bytes(b"tampered")
    with pytest.raises(OSError, match="checksum"):
        cleanup_staging(archive, sync, 1, (item["id"],), mode="parquet", authorized=True, now=LATER)
    assert archive.path(item["csv"]).is_file()


def test_live_storage_must_be_outside_sync_tree(tmp_path, monkeypatch):
    sync = tmp_path / "OneDrive"
    monkeypatch.setenv("OneDriveCommercial", str(sync))
    validate_locations((tmp_path / "Local",), sync)
    with pytest.raises(ValueError):
        validate_locations((sync / "unsafe",), "")
    with pytest.raises(ValueError):
        validate_locations((tmp_path / "Local",), tmp_path / "Local" / "sync")


@pytest.mark.parametrize(("mode", "expected"), [("full", True), ("parquet", False), ("parquet_csv", True)])
def test_recording_modes_preserve_archive_and_optional_legacy_csv(tmp_path, mode, expected):
    from hp_atp.communication.mock_client import MockClient
    from hp_atp.core.simulation_session import SimulationSession
    from hp_atp.experiment.recorder import Recorder
    from hp_atp.simulation.config import SimulationConfig

    recorder = Recorder(tmp_path / "legacy")
    recorder.archive_root = tmp_path / "local"
    recorder.archive_mode = mode
    session = SimulationSession(MockClient(SimulationConfig.load()))
    directory = recorder.start({"name": "fixture"}, session)
    assert (directory / "measurements.csv").is_file() == expected
    recorder.stop()
    archive = Archive(recorder.archive_root)
    assert archive.list("runs")[0]["metadata"]["retention_mode"] == mode


def test_backup_reserve_failure_leaves_local_writer_operational(sealed, monkeypatch):
    from collections import namedtuple
    from pathlib import Path

    archive, _, sync, target = sealed
    manifest = (target / "backup.json").read_bytes()
    original = shutil.disk_usage
    low_space = namedtuple("Space", "total used free")(1024**3, 640 * 1024**2, 384 * 1024**2)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: low_space if Path(path) == target else original(path))
    with pytest.raises(OSError, match="preserve free space"):
        mirror_sealed(archive, sync)
    assert (target / "backup.json").read_bytes() == manifest
    writer = ArchiveWriter(archive.root, DEFAULT_PROJECT, {"name": "next run"}, "SIMULATION", NOW)
    writer.submit("rows", NOW, [{"kind": "raw", "measurement_id": "continuity", "value_si": 3, "valid": True}])
    run = writer.finish(NOW + timedelta(seconds=1)).result(10)
    assert archive.list("segments", run_id=run, status="verified")
