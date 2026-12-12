"""Measure a long archive trend query and multi-curve history rendering."""

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtWidgets import QApplication

from hp_atp.gui.trend import TrendPage
from hp_atp.storage.archive import Archive, analytics
from hp_atp.storage.archive_query import HistoryFilter, trend_query
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, ArchiveWriter

CHANNELS = 64
SAMPLES = 300
BASE = datetime(2026, 1, 1, tzinfo=UTC)


def run(output):
    app = QApplication([])
    output = (Path.cwd() / output).resolve()
    with TemporaryDirectory(prefix="thermolab-history-stress-") as folder:
        root = Path(folder)
        os.chdir(root)
        writer = ArchiveWriter(root / "archive", DEFAULT_PROJECT, {"name": "stress"}, "SIMULATION", BASE)
        for sample in range(SAMPLES):
            stamp = BASE + timedelta(seconds=sample)
            writer.submit("rows", stamp, [
                {"kind": "raw", "measurement_id": f"ch{index}", "unit_si": "K",
                 "value_si": 300 + index + sample * 0.01, "device_id": "fixture",
                 "source": "SIMULATED", "valid": True}
                for index in range(CHANNELS)
            ])
            while writer.queue.full():
                time.sleep(0.01)
        run_id = writer.finish(BASE + timedelta(seconds=SAMPLES)).result(120)
        archive = Archive(root / "archive")
        view = HistoryFilter(run_ids=(run_id,), kinds=("raw",))
        started = time.perf_counter()
        with analytics() as db:
            rows = trend_query(db, archive, view, 1000).fetchall()
        query_ms = (time.perf_counter() - started) * 1000
        variables = {f"{row[2]}:{row[1]}": (row[2], "K", float) for row in rows}
        for key in list(variables):
            variables[key] = (key.rsplit(":", 1)[-1], "K", float)
        trend = TrendPage(lambda key: key, variables, capacity=len(rows) + 2, initial=tuple(variables))
        for row in rows:
            stamp = row[3].timestamp() if hasattr(row[3], "timestamp") else row[3]
            value = row[4] if row[6] and row[4] is not None else float("nan")
            trend.buffer.append(f"{row[2]}:{row[1]}", stamp, value)
        started = time.perf_counter()
        trend.draw()
        app.processEvents()
        render_ms = (time.perf_counter() - started) * 1000
        report = {"channels": CHANNELS, "samples": SAMPLES, "query_rows": len(rows),
                  "query_ms": round(query_ms, 1), "render_ms": round(render_ms, 1),
                  "curves": len(trend.curves), "points_per_curve": max(
                      (len(series) for series in trend.buffer.series.values()), default=0)}
        output = Path(output)
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report))
        trend.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    import sys
    run(sys.argv[1])
