"""Generate a 24-hour, 64-channel archive in bulk and measure history query/render."""

import json
import os
import time
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import duckdb
from PySide6.QtWidgets import QApplication

from hp_atp.core.diagnostics import resident_bytes
from hp_atp.gui.trend import TrendPage
from hp_atp.storage.archive import Archive, analytics, utc
from hp_atp.storage.archive_query import HistoryFilter, trend_query

CHANNELS = 64
SECONDS = 86_400
BASE = datetime(2026, 1, 1, tzinfo=UTC)


def run(output):
    app = QApplication([])
    output = (Path.cwd() / output).resolve()
    with TemporaryDirectory(prefix="thermolab-24h-") as folder:
        root = Path(folder)
        os.chdir(root)
        archive_root = root / "archive"
        parquet = Path("segments") / "run24" / "raw.parquet"
        (archive_root / parquet).parent.mkdir(parents=True)
        project_id, run_id, config_id = str(uuid4()), str(uuid4()), str(uuid4())
        db = duckdb.connect()
        started = time.perf_counter()
        db.execute(f"""COPY (
            SELECT '{project_id}' AS project_id, '{run_id}' AS run_id, NULL AS condition_id,
                   '{config_id}' AS config_id, 'raw' AS kind, 'ch' || c.i AS measurement_id,
                   uuid() AS sample_id, t.s * 100 + c.i AS sequence,
                   TIMESTAMP '2026-01-01 00:00:00' + to_seconds(CAST(t.s AS BIGINT)) AS observed_at,
                   TIMESTAMP '2026-01-01 00:00:00' + to_seconds(CAST(t.s AS BIGINT)) AS received_at,
                   'fixture' AS device_id, NULL AS channel,
                   300.0 + c.i + t.s * 0.001 AS value_si, 'K' AS unit_si,
                   'SIMULATED' AS source, (t.s % 5000) <> 0 AS valid,
                   CASE WHEN (t.s % 5000) = 0 THEN 'stale' ELSE NULL END AS reason,
                   'SIMULATION' AS mode
            FROM range(0, {SECONDS}) AS t(s), range(0, {CHANNELS}) AS c(i)
        ) TO '{archive_root / parquet}' (FORMAT PARQUET, COMPRESSION ZSTD)""")
        db.close()
        generation_s = time.perf_counter() - started
        size = (archive_root / parquet).stat().st_size
        archive = Archive(archive_root)
        project = archive.project("24h stress", identifier=project_id)
        archive.save("runs", {"id": run_id, "project_id": project["id"], "name": "24h",
                              "start": utc(BASE), "end": utc(BASE + timedelta(seconds=SECONDS)),
                              "status": "closed", "mode": "SIMULATION"})
        archive.save("segments", {"id": str(uuid4()), "run_id": run_id, "kind": "raw",
                                  "parquet": parquet.as_posix(), "status": "verified",
                                  "first_at": utc(BASE),
                                  "last_at": utc(BASE + timedelta(seconds=SECONDS - 1)),
                                  "rows": SECONDS * CHANNELS, "bytes": size})
        view = HistoryFilter(run_ids=(run_id,), kinds=("raw",))
        tracemalloc.start()
        rss_before = resident_bytes()
        started = time.perf_counter()
        with analytics() as db:
            rows = trend_query(db, archive, view, 60_000).fetchall()
        query_s = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        values = {}
        invalid = 0
        for row in rows:
            if not row[6] or row[4] is None:
                invalid += 1
                continue
            values.setdefault(row[2], []).append(row[4])
        variables = {f"{row[2]}:{row[1]}": (row[2], "K", float) for row in rows}
        trend = TrendPage(lambda key: key, variables, capacity=len(rows) + 2, initial=tuple(variables))
        for row in rows:
            stamp = row[3].timestamp() if hasattr(row[3], "timestamp") else row[3]
            trend.buffer.append(f"{row[2]}:{row[1]}", stamp,
                                row[4] if row[6] and row[4] is not None else float("nan"))
        render_started = time.perf_counter()
        trend.draw()
        app.processEvents()
        render_s = time.perf_counter() - render_started
        rss_after = resident_bytes()
        report = {
            "channels": CHANNELS, "seconds": SECONDS, "source_rows": SECONDS * CHANNELS,
            "generation_s": round(generation_s, 1), "parquet_bytes": size,
            "downsampled_rows": len(rows), "downsample_ratio": round(SECONDS * CHANNELS / max(1, len(rows)), 1),
            "query_s": round(query_s, 2), "render_s": round(render_s, 2),
            "tracemalloc_peak_mib": round(peak / 2**20, 1),
            "rss_before_mib": round(rss_before / 2**20, 1), "rss_after_mib": round(rss_after / 2**20, 1),
            "invalid_rows_retained": invalid,
            "max_ch0": float(max(values.get("ch0", [0]))), "curves": len(trend.curves),
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report))
        trend.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    import sys
    run(sys.argv[1])
