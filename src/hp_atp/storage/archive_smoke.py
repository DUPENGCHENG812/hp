"""Verify bundled SQLite, DuckDB and Parquet operation using isolated synthetic data."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from hp_atp.storage.archive import Archive, analytics
from hp_atp.storage.archive_query import HistoryFilter, raw_query
from hp_atp.storage.archive_writer import ArchiveWriter, DEFAULT_PROJECT


def check_archive():
    with TemporaryDirectory(prefix="thermolab-offline-archive-") as folder:
        root = Path(folder)
        moment = datetime(2026, 1, 1, tzinfo=UTC)
        writer = ArchiveWriter(root, DEFAULT_PROJECT, {"name": "offline smoke fixture"}, "SIMULATION", moment)
        writer.submit("rows", moment, [{
            "kind": "raw", "measurement_id": "fixture_temperature", "value_si": 301.5, "unit_si": "K",
            "source": "SIMULATED", "valid": True,
        }])
        run = writer.finish(moment + timedelta(seconds=1)).result(30)
        archive = Archive(root)
        with analytics() as connection:
            selection = HistoryFilter(run_ids=(run,), kinds=("raw",))
            rows = raw_query(connection, archive, selection, ("measurement_id", "value_si", "unit_si")).fetchall()
        if rows != [("fixture_temperature", 301.5, "K")]:
            raise OSError("Offline archive verification returned unexpected data")
