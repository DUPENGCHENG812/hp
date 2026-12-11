"""Parameterized, indexed history queries and streaming offline exports."""

import csv
import json
import os
from concurrent.futures import CancelledError
from contextlib import contextmanager
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Lock
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from hp_atp.storage.archive import COLUMNS, analytics, publish, utc


@dataclass(frozen=True, slots=True)
class HistoryFilter:
    project_ids: tuple = ()
    run_ids: tuple = ()
    condition_ids: tuple = ()
    device_ids: tuple = ()
    measurements: tuple = ()
    config_ids: tuple = ()
    sources: tuple = ()
    kinds: tuple = ()
    start: str | None = None
    end: str | None = None
    valid: bool | None = None
    stable_only: bool = False
    interval_ids: tuple = ()


class Cancellation:
    def __init__(self):
        self.event = Event()
        self.guard = Lock()
        self.connection = None

    def check(self):
        if self.event.is_set():
            raise CancelledError("Data task cancelled")

    def cancel(self):
        self.event.set()
        with self.guard:
            if self.connection:
                self.connection.interrupt()

    @contextmanager
    def database(self):
        with analytics() as connection:
            with self.guard:
                self.check()
                self.connection = connection
            try:
                yield connection
            except Exception:
                self.check()
                raise
            finally:
                with self.guard:
                    self.connection = None


def selections(filters, values, field, entries):
    if entries:
        filters.append(f"{field} IN ({', '.join('?' for _ in entries)})")
        values.extend(entries)


def query_plan(archive, selection):
    filters, arguments = ["s.status = 'verified'"], []
    selections(filters, arguments, "r.project_id", selection.project_ids)
    selections(filters, arguments, "r.id", selection.run_ids)
    selections(filters, arguments, "s.kind", selection.kinds)
    start = utc(selection.start) if selection.start else None
    end = utc(selection.end) if selection.end else None
    if start and end and start >= end:
        raise ValueError("Start must precede end")
    for stamp, comparison in ((start, "s.last_at >= ?"), (end, "s.first_at < ?")):
        if stamp:
            filters.append(comparison)
            arguments.append(stamp)
    with archive.connect() as db:
        indexed = db.execute("SELECT s.body FROM segments s JOIN runs r ON r.id = s.run_id WHERE "
                             + " AND ".join(filters), arguments).fetchall()
    indexed = [json.loads(row[0]) for row in indexed]
    filters, arguments = [], []
    for field, entries in (("condition_id", selection.condition_ids), ("device_id", selection.device_ids),
                           ("measurement_id", selection.measurements), ("config_id", selection.config_ids),
                           ("source", selection.sources)):
        selections(filters, arguments, f"d.{field}", entries)
    for stamp, comparison in ((start, "d.observed_at >= ?::TIMESTAMP"), (end, "d.observed_at < ?::TIMESTAMP")):
        if stamp:
            filters.append(comparison)
            arguments.append(stamp)
    if selection.valid is not None:
        filters.append("d.valid = ?")
        arguments.append(selection.valid)
    stable = None
    if selection.stable_only or selection.interval_ids:
        selected = set(selection.interval_ids)
        intervals = [interval for run in {entry["run_id"] for entry in indexed}
                     for interval in archive.list("intervals", run_id=run)]
        superseded = {value["revises"] for value in intervals if value.get("revises")}
        stable = [interval for interval in intervals
                  if (interval["id"] in selected if selected else interval["id"] not in superseded)]
        filters.append("EXISTS (SELECT 1 FROM stable_intervals i WHERE i.run_id = d.run_id "
                       "AND d.observed_at >= i.start_at AND d.observed_at < i.end_at)")
    if stable is not None:
        stable_by_run = {}
        for interval in stable:
            stable_by_run.setdefault(interval["run_id"], []).append((interval["start"], interval["end"]))
        indexed = [entry for entry in indexed if any(
            entry["last_at"] >= first and entry["first_at"] < last
            for first, last in stable_by_run.get(entry["run_id"], ())
        )]
    files = [str(archive.path(entry["parquet"])) for entry in indexed]
    clause = " AND ".join(filters or ["true"])
    return files, clause, arguments, stable


def attach_query(db, archive, selection):
    files, clause, arguments, stable = query_plan(archive, selection)
    if stable is not None:
        db.execute("CREATE OR REPLACE TEMP TABLE stable_intervals(run_id VARCHAR, start_at TIMESTAMP, end_at TIMESTAMP)")
        if stable:
            db.executemany("INSERT INTO stable_intervals VALUES (?, ?, ?)",
                           [(interval["run_id"], interval["start"], interval["end"]) for interval in stable])
    if files:
        return f"FROM read_parquet(?) d WHERE {clause}", [files, *arguments]
    typed_nulls = ", ".join(f"CAST(NULL AS {kind}) AS {name}" for name, kind in COLUMNS.items())
    return f"FROM (SELECT {typed_nulls}) d WHERE false", []


def raw_query(db, archive, selection, columns, *, ordered=True, limit=None):
    if not columns or set(columns) - COLUMNS.keys():
        raise ValueError("Unknown projected column")
    source, arguments = attach_query(db, archive, selection)
    order = " ORDER BY observed_at, run_id, sequence" if ordered else ""
    cap = " LIMIT ?" if limit is not None else ""
    return db.execute(f"SELECT {', '.join(columns)} {source}{order}{cap}",
                      [*arguments, limit] if cap else arguments)


STAT_NAMES = ("mean", "min", "max", "stddev", "valid_count", "total_count", "valid_ratio")


def aligned_query(db, archive, selection, channels, interval_ms):
    if not channels or len(set(channels)) != len(channels) or not 1 <= interval_ms <= 86400000:
        raise ValueError("Select unique channels and a bucket width of 1 ms to 24 hours")
    source, source_args = attach_query(db, archive, selection)
    # Separate run/condition/config IDs so Independent experiments never blend into one row.
    parts = [
        "avg(value_si) FILTER (WHERE valid)", "min(value_si) FILTER (WHERE valid)",
        "max(value_si) FILTER (WHERE valid)", "stddev_pop(value_si) FILTER (WHERE valid)",
        "count(value_si) FILTER (WHERE valid)", "count(*)",
        "count(value_si) FILTER (WHERE valid)::DOUBLE / NULLIF(count(*), 0)",
    ]
    projections, args = [], []
    for channel in channels:
        for part, stat in zip(parts, STAT_NAMES, strict=True):
            expr = part.replace(" FILTER (WHERE valid)", " FILTER (WHERE valid AND measurement_id = ?)").replace(
                "count(*)", "count(*) FILTER (WHERE measurement_id = ?)")
            args.extend([channel] * expr.count("?"))
            label = f'{channel}:{stat}'.replace('"', '""')
            projections.append(f'{expr} AS "{label}"')
    keys = "bucket, project_id, run_id, condition_id, config_id"
    return db.execute(
        f"WITH data AS (SELECT make_timestamp_ms((epoch_ms(observed_at) // ?) * ?) AS bucket, "
        f"d.* {source} AND kind IN ('raw', 'calculated') AND measurement_id IN " +
        f"({', '.join('?' for _ in channels)})) "
        f"SELECT {keys}, {', '.join(projections)} FROM data GROUP BY {keys} ORDER BY {keys}",
        [interval_ms, interval_ms, *source_args, *channels, *args],
    )


def trend_query(db, archive, selection, bucket_ms):
    if bucket_ms < 1:
        raise ValueError("Trend bucket must be positive")
    source, args = attach_query(db, archive, selection)
    return db.execute(
        f"""WITH data AS (
                SELECT d.*, epoch_ms(observed_at) // ? AS pixel
                {source} AND kind IN ('raw', 'calculated', 'status')
            ), ranked AS (
                SELECT *, row_number() OVER (PARTITION BY run_id, config_id, measurement_id, pixel, valid
                   ORDER BY value_si ASC NULLS LAST, observed_at, sequence) AS low,
                row_number() OVER (PARTITION BY run_id, config_id, measurement_id, pixel, valid
                   ORDER BY value_si DESC NULLS LAST, observed_at DESC, sequence DESC) AS high
                FROM data
            )
            SELECT run_id, config_id, measurement_id, observed_at, value_si, unit_si, valid, reason
            FROM ranked WHERE kind = 'status' OR low = 1 OR high = 1
            ORDER BY run_id, measurement_id, observed_at, sequence""",
        [bucket_ms, *args],
    )


def portable(value):
    return utc(value.replace(tzinfo=UTC)) if isinstance(value, datetime) else value


def export(archive, selection, destination, *, columns=tuple(COLUMNS), channels=(), interval_ms=None,
           cancel=None, sheet_rows=1_048_576):
    destination = Path(destination)
    extension = destination.suffix.lower()
    if extension not in (".csv", ".xlsx", ".parquet"):
        raise ValueError("Export format must be CSV, XLSX or Parquet")
    if not 2 <= sheet_rows <= 1_048_576:
        raise ValueError("Invalid Excel sheet size")
    token = cancel or Cancellation()
    temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.partial")
    count = 0
    workbook = None
    try:
        with token.database() as db:
            if extension == ".parquet":
                if interval_ms is not None or not columns or set(columns) - COLUMNS.keys():
                    raise ValueError("Parquet export requires raw query columns")
                source, args = attach_query(db, archive, selection)
                count = db.execute(f"COPY (SELECT {', '.join(columns)} {source}) "
                                   "TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(temporary), *args]).fetchone()[0]
            else:
                cursor = (aligned_query(db, archive, selection, channels, interval_ms) if interval_ms is not None
                          else raw_query(db, archive, selection, columns))
                header = [column[0] for column in cursor.description]
                if extension == ".xlsx":
                    workbook = Workbook(write_only=True)
                    sheet = None
                    while chunk := cursor.fetchmany(2048):
                        token.check()
                        for row in chunk:
                            if count % (sheet_rows - 1) == 0:
                                if sheet is not None:
                                    sheet.close()
                                sheet = workbook.create_sheet(f"Data {count // (sheet_rows - 1) + 1}")
                                sheet.append([xlsx_text(sheet, key) for key in header])
                            sheet.append([xlsx_text(sheet, portable(value)) for value in row])
                            count += 1
                    if sheet is None:
                        sheet = workbook.create_sheet("Data 1")
                        sheet.append([xlsx_text(sheet, key) for key in header])
                    workbook.save(temporary)
                else:
                    with temporary.open("x", encoding="utf-8-sig", newline="") as stream:
                        writer = csv.writer(stream)
                        writer.writerow(header)
                        while chunk := cursor.fetchmany(4096):
                            token.check()
                            writer.writerows((portable(value) for value in row) for row in chunk)
                            count += len(chunk)
            token.check()
        with temporary.open("r+b") as stream:
            os.fsync(stream.fileno())
        publish(temporary, destination)
        return count
    finally:
        if workbook is not None:
            for sheet in workbook.worksheets:
                if not sheet.closed:
                    sheet.close()
                # Write-only sheets spill to temporary files, including cancelled exports.
                writer = sheet._writer
                if writer and os.path.exists(writer.out):
                    writer.cleanup()
            workbook.close()
        temporary.unlink(missing_ok=True)


def xlsx_text(sheet, value):
    if not isinstance(value, str):
        return value
    cell = WriteOnlyCell(sheet, value=value)
    cell.data_type = "s"
    return cell


def filter_document(selection):
    return {field.name: getattr(selection, field.name) for field in fields(selection)}
