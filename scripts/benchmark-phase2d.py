"""Generate and verify a full indexed synthetic archive with bounded storage and memory."""

import argparse
import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic, process_time
from uuid import uuid4

from hp_atp.core.diagnostics import resident_bytes
from hp_atp.storage.archive import Archive, analytics, digest, utc
from hp_atp.storage.archive_query import HistoryFilter, export, query_plan, raw_query

START = datetime(2026, 1, 1, tzinfo=UTC)


def run(root, report, days, channels, period):
    if not 1 <= days <= 90:
        raise ValueError("Choose between 1 and 90 days")
    samples = 3600000 // period
    published_bytes_per_row = 20
    mixed_rate_factor = sum(1 / (index % 4 + 1) for index in range(channels)) / channels
    estimate = int(days * 24 * samples * channels * mixed_rate_factor * published_bytes_per_row * 1.20)
    free = shutil.disk_usage(root.parent).free
    if free < estimate + 512 * 1024**2:
        raise SystemExit(f"Estimated {estimate:,} bytes plus reserve exceeds {free:,} bytes free.")
    if root.exists():
        raise SystemExit("Choose a new directory for synthetic data")
    archive = Archive(root)
    start_wall, cpu_start = monotonic(), process_time()
    peak_rss = 0
    project = archive.project("Synthetic endurance only")
    expected = 0
    first_csv, data_bytes, segments = 0, 0, 0
    condition = experiment = None
    with analytics() as db:
        for hour in range(days * 24):
            stamp = START + timedelta(hours=hour)
            if hour % (24 * 30) == 0:
                if experiment is not None:
                    archive.save("conditions", {**condition, "end": utc(stamp)})
                    archive.finish_run(experiment, stamp)
                experiment = archive.start_run(project["id"], f"Synthetic {hour // 24 + 1}", "SIMULATION", stamp)
                condition = archive.condition(experiment, stamp, {"name": "Synthetic condition A"})
                configuration = archive.config(experiment, stamp, {"formula": "Synthetic v1"})
            elif hour % (24 * 3) == 0:
                condition = archive.condition(experiment, stamp, {"name": f"Synthetic day {hour // 24 + 1}"},
                                              previous=condition)
                configuration = archive.config(experiment, stamp, {"formula": f"Synthetic v{hour // 24 + 1}"},
                                               previous=configuration)
            segment = archive.register(experiment, str(uuid4()), "raw", stamp)
            output = archive.path(segment["parquet"])
            segment_rows = db.execute(
                """COPY (
                  WITH input AS (SELECT i, i // ? AS tick, i % ? AS channel
                      FROM range(?::BIGINT) t(i)),
                  readings AS (SELECT *,
                      (channel % 4 + 1) AS sampling_ratio,
                      ((hash(i + ?::BIGINT) % 900000) / 50000.0 +
                       sin(tick / 200.0) * 3 + 285 + channel / 17.) AS reading
                      FROM input WHERE (i + ?::BIGINT) % 1099 >= 3
                        AND (tick % 12003 < 11999))
                  SELECT ?::VARCHAR AS project_id, ?::VARCHAR AS run_id, ?::VARCHAR AS condition_id,
                    ?::VARCHAR AS segment_id, ?::VARCHAR AS config_id, 'raw' AS kind,
                    'synthetic_' || channel AS measurement_id,
                    'synthetic:' || (i + ?::BIGINT) AS sample_id, i + ?::BIGINT AS sequence,
                    ?::TIMESTAMP + tick * ? * INTERVAL '1 millisecond' AS observed_at,
                    NULL::TIMESTAMP AS device_at, observed_at AS received_at,
                    'synth_' || channel % 4 AS device_id, channel::VARCHAR AS channel,
                    IF(i % 173 = 0, NULL, reading - 273.15) AS raw_value, 'degC' AS raw_unit,
                    IF(i % 173 = 0, NULL, reading) AS value_si, 'K' AS unit_si, 'SIMULATION' AS mode,
                    'SIMULATED' AS source, i % 173 <> 0 AS valid,
                    IF(valid, NULL, 'synthetic_invalid') AS reason, 'pc_receive' AS time_basis,
                    NULL::VARCHAR AS payload
                  FROM readings WHERE tick % sampling_ratio = 0
                  ORDER BY sequence
                ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""",
                [str(output), channels, channels, channels * samples, hour * channels * samples,
                 hour * channels * samples, project["id"], experiment["id"], condition["id"], segment["id"],
                 configuration["id"], hour * channels * samples, hour * channels * samples,
                 stamp.replace(tzinfo=None), period],
            ).fetchone()[0]
            rows, first, last, unique = db.execute(
                "SELECT count(*), min(observed_at), max(observed_at), count(DISTINCT sample_id) FROM read_parquet(?)",
                [str(output)],
            ).fetchone()
            assert segment_rows == rows == unique
            relative = output.stat().st_size
            if not hour:
                csv_path = root / "representative.csv"
                db.execute("COPY (SELECT * FROM read_parquet(?)) TO ? (FORMAT CSV, HEADER)",
                           [str(csv_path), str(output)])
                first_csv = csv_path.stat().st_size
                representative_rows = rows
                csv_path.unlink()
            archive.save("segments", {**segment, "status": "verified", "rows": rows, "sha256": digest(output),
                                      "bytes": relative, "csv_bytes": 0, "first_at": utc(first.replace(tzinfo=UTC)),
                                      "last_at": utc(last.replace(tzinfo=UTC))})
            if hour % 24 == 0:
                archive.interval(experiment, stamp, stamp + timedelta(minutes=10), "synthetic")
            expected += rows
            data_bytes += relative
            segments += 1
            peak_rss = max(peak_rss, resident_bytes())
            if (hour + 1) % 24 == 0:
                print(f"Day {(hour + 1) // 24}: {expected:,} rows, {data_bytes:,} Parquet bytes", flush=True)
                if shutil.disk_usage(root).free < 512 * 1024**2:
                    raise OSError("512 MiB disk reserve reached")
        end = START + timedelta(days=days)
        archive.save("conditions", {**condition, "end": utc(end)})
        archive.finish_run(experiment, end)
    timing = {}
    for span in sorted({1, min(7, days), days}):
        selection = HistoryFilter(start=utc(START), end=utc(START + timedelta(days=span)))
        with analytics() as db:
            tick = monotonic()
            files = query_plan(archive, selection)[0]
            actual, invalid, conditions, configs, runs = db.execute(
                "SELECT count(*), count(*) FILTER (WHERE NOT valid), count(DISTINCT condition_id), "
                "count(DISTINCT config_id), count(DISTINCT run_id) FROM read_parquet(?)", [files],
            ).fetchone()
            timing[str(span)] = {"rows": actual, "invalid": invalid, "segments": len(files), "runs": runs,
                                 "conditions": conditions, "configs": configs, "query_s": monotonic() - tick}
            if span == days:
                assert actual == expected
    selection = HistoryFilter(project_ids=(project["id"],), stable_only=True, measurements=("synthetic_0",),
                              start=utc(START), end=utc(START + timedelta(days=days)))
    with analytics() as db:
        tick = monotonic()
        stable_preview = raw_query(db, archive, selection, ("observed_at", "value_si"), limit=1000).fetchall()
        stable_query_s = monotonic() - tick
    export_scope = HistoryFilter(measurements=("synthetic_0",), start=utc(START),
                                 end=utc(START + timedelta(hours=1)))
    export_results = {}
    for suffix in (".csv", ".xlsx", ".parquet"):
        tick = monotonic()
        output = root / ("sample" + suffix)
        rows = export(archive, export_scope, output, columns=("observed_at", "measurement_id", "value_si"))
        export_results[suffix] = {"s": monotonic() - tick, "rows": rows, "bytes": output.stat().st_size}
    report.write_text(json.dumps({
        "days": days, "channels": channels, "base_period_ms": period, "rows": expected,
        "estimated_bytes_at_start": estimate, "disk_free_bytes_at_start": free,
        "staging_csv_bytes_per_hour_sample": first_csv, "staging_csv_rows_in_sample": representative_rows,
        "archive_parquet_bytes": data_bytes, "segments": segments, "elapsed_s": monotonic() - start_wall,
        "cpu_s": process_time() - cpu_start, "peak_rss_mib": peak_rss / 1024**2, "checked_ranges": timing,
        "stable_preview_rows": len(stable_preview), "stable_query_s": stable_query_s, "exports": export_results,
    }, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--channels", type=int, choices=(16, 32, 64, 128), default=16)
    parser.add_argument("--period", type=int, choices=(500, 1000), default=1000)
    options = parser.parse_args()
    run(options.data, options.report, options.days, options.channels, options.period)
