"""Storage summary aggregates segment metadata without scanning the whole archive."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import hp_atp.gui.archive_page as page_module
from hp_atp.gui.archive_page import human_bytes, storage_statistics


def test_storage_statistics_uses_segment_metadata(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    root.mkdir()
    csv = Path("staging") / "run" / "seg.csv"
    (root / csv).parent.mkdir(parents=True)
    (root / csv).write_bytes(b"x" * 100)
    segments = [{
        "id": "seg-1", "status": "verified", "csv": csv.as_posix(),
        "parquet": "segments/seg.parquet", "csv_bytes": 100, "bytes": 50, "rows": 3,
        "first_at": "2026-01-01T00:00:00+00:00", "last_at": "2026-01-01T00:00:10+00:00",
    }, {
        "id": "seg-2", "status": "writing", "csv": csv.as_posix(),
        "parquet": "segments/seg2.parquet", "csv_bytes": 100, "bytes": 0, "rows": 1,
        "first_at": "2026-01-01T00:00:10+00:00", "last_at": "2026-01-01T00:00:12+00:00",
    }]

    class StubArchive:
        def __init__(self, _root):
            pass

        def list(self, table):
            assert table == "segments"
            return segments

        def path(self, relative):
            return root / relative

    monkeypatch.setattr(page_module, "Archive", StubArchive)
    monkeypatch.setattr(page_module, "cleanup_candidates",
                        lambda *args, **kwargs: ({"id": "seg-1", "csv_bytes": 100},))
    page = SimpleNamespace(root=root, legacy_root=tmp_path / "legacy",
                           preferences=SimpleNamespace(onedrive=False, backup_directory=str(tmp_path / "backup"),
                                                       retention_mode="parquet", retention_days=7))
    stats = storage_statistics(page)
    assert stats["parquet"] == 50
    assert stats["staging"] == 200
    assert stats["pending"] == 1  # verified segment keeps CSV but is not pending
    assert stats["total"] == 2
    assert stats["cleanable"] == 100  # verified, CSV-backed cleanup candidate
    assert stats["rate"] == pytest.approx(200 / 12)
    assert stats["retention"] == "parquet"
    assert human_bytes(1536) == "1.5 KiB"
