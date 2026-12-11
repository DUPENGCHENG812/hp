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
from hp_atp.storage.archive_retention import validate_locations

START = datetime(2026, 1, 1, tzinfo=UTC)


def estimate_space(days, channels, period, *, uniform, hours=None):
    if not 1 <= days <= 90:
        raise ValueError("Choose between 1 and 90 days")
    hourly = (3600000 // period) * channels
    if hours is not None and not 1 <= hours <= days * 24:
        raise ValueError("Invalid smoke-test duration")
    hours = hours or days * 24
    nominal_rows = hours * hourly
    mixed_ratio = sum(1 / (index % 4 + 1) for index in range(channels)) / channels
    reserve = 2 * 1024**3 if uniform and hours >= 24 else 512 * 1024**2
    parquet = int(nominal_rows * (30 if uniform else mixed_ratio * 24))
    required = max(40 * 1024**3, parquet + reserve) if (hours, channels, period, uniform) == (2160, 64, 500, True) else (
        parquet + reserve)
    return {"hours": hours, "nominal_rows": nominal_rows, "projected_parquet_bytes": parquet,
            "required_free_bytes": required, "uniform": uniform}


def run(root, report, days, channels, period, *, uniform=False, hours=None):
    validate_locations((root, report.parent), "")
    space = estimate_space(days, channels, period, uniform=uniform, hours=hours)
    samples = 3600000 // period
    free = shutil.disk_usage(root.parent).free
    estimate = space["projected_parquet_bytes"]
    if free < space["required_free_bytes"]:
        raise SystemExit(f"Required {space['required_free_bytes'] / 2**30:.1f} GiB; available {free / 2**30:.1f} GiB.")
    if root.exists() or report.exists():
        raise SystemExit("Choose a new directory and a new report for synthetic data")
    archive = Archive(root)
    start_wall, cpu_start = monotonic(), process_time()
    peak_rss = 0
    project = archive.project("Synthetic endurance only")
    expected = 0
    first_csv, data_bytes, segments = 0, 0, 0
    condition = experiment = None
    with analytics() as db:
        for hour in range(space["hours"]):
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
                       sin(tick / 200.0) * 3 + 285 + channel / 17.) AS reading,
                      ((i + ?::BIGINT) % 1099 < 3 OR tick % 12003 >= 11999) AS gap
                      FROM input)
                  SELECT ?::VARCHAR AS project_id, ?::VARCHAR AS run_id, ?::VARCHAR AS condition_id,
                    ?::VARCHAR AS segment_id, ?::VARCHAR AS config_id, 'raw' AS kind,
                    'synthetic_' || channel AS measurement_id,
                    'synthetic:' || (i + ?::BIGINT) AS sample_id, i + ?::BIGINT AS sequence,
                    ?::TIMESTAMP + tick * ? * INTERVAL '1 millisecond' AS observed_at,
                    NULL::TIMESTAMP AS device_at, observed_at AS received_at,
                    'synth_' || channel % 4 AS device_id, channel::VARCHAR AS channel,
                    IF(i % 173 = 0 OR gap, NULL, reading - 273.15) AS raw_value, 'degC' AS raw_unit,
                    IF(i % 173 = 0 OR gap, NULL, reading) AS value_si, 'K' AS unit_si, 'SIMULATION' AS mode,
                    'SIMULATED' AS source, i % 173 <> 0 AND NOT gap AS valid,
                    IF(valid, NULL, IF(gap, 'synthetic_gap', 'synthetic_invalid')) AS reason, 'pc_receive' AS time_basis,
                    NULL::VARCHAR AS payload
                  FROM readings WHERE (? OR (NOT gap AND tick % sampling_ratio = 0))
                  ORDER BY sequence
                ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""",
                [str(output), channels, channels, channels * samples, hour * channels * samples,
                 hour * channels * samples, project["id"], experiment["id"], condition["id"], segment["id"],
                 configuration["id"], hour * channels * samples, hour * channels * samples,
                 stamp.replace(tzinfo=None), period, uniform],
            ).fetchone()[0]
            rows, first, last, unique = db.execute(
                "SELECT count(*), min(observed_at), max(observed_at), count(DISTINCT sample_id) FROM read_parquet(?)",
                [str(output)],
            ).fetchone()
            assert segment_rows == rows == unique
            if uniform:
                assert rows == channels * samples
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
            peak_rss = max(peak_rss, resident_bytes() or 0)
            if (hour + 1) % 24 == 0:
                print(f"Day {(hour + 1) // 24}: {expected:,} rows, {data_bytes:,} Parquet bytes", flush=True)
                if shutil.disk_usage(root).free < 512 * 1024**2:
                    raise OSError("512 MiB disk reserve reached")
        end = START + timedelta(hours=space["hours"])
        archive.save("conditions", {**condition, "end": utc(end)})
        archive.finish_run(experiment, end)
    timing = {}
    for span in sorted({min(space["hours"], requested) for requested in (24, 168, space["hours"])}):
        selection = HistoryFilter(start=utc(START), end=utc(START + timedelta(hours=span)))
        with analytics() as db:
            tick = monotonic()
            files = query_plan(archive, selection)[0]
            actual, invalid, conditions, configs, runs = db.execute(
                "SELECT count(*), count(*) FILTER (WHERE NOT valid), count(DISTINCT condition_id), "
                "count(DISTINCT config_id), count(DISTINCT run_id) FROM read_parquet(?)", [files],
            ).fetchone()
            label = str(span // 24) if span % 24 == 0 else f"{span}h"
            timing[label] = {"rows": actual, "invalid": invalid, "segments": len(files), "runs": runs,
                                 "conditions": conditions, "configs": configs, "query_s": monotonic() - tick}
            if span == space["hours"]:
                assert actual == expected
    selection = HistoryFilter(project_ids=(project["id"],), stable_only=True, measurements=("synthetic_0",),
                              start=utc(START), end=utc(START + timedelta(hours=space["hours"])))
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
        **space, "days": days, "channels": channels, "base_period_ms": period, "rows": expected,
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
    parser.add_argument("--uniform-rate", action="store_true", help="Use the same sampling interval for every channel")
    parser.add_argument("--hours", type=int, help="Run a shorter smoke test, in whole hours")
    parser.add_argument("--estimate-only", action="store_true", help="Print the preflight estimate without creating files")
    options = parser.parse_args()
    if options.estimate_only:
        print(json.dumps(estimate_space(options.days, options.channels, options.period, uniform=options.uniform_rate, hours=options.hours),
                         indent=2))
    else:
        run(options.data, options.report, options.days, options.channels, options.period,
            uniform=options.uniform_rate, hours=options.hours)
