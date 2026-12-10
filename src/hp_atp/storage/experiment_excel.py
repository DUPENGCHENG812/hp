"""Export completed experiments as timestamp-aligned Excel rows."""

import csv
import json
from datetime import UTC, datetime
from itertools import groupby
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

MAX_EXCEL_ROWS = 1_048_576


def csv_rows(path):
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            yield from csv.DictReader(stream)


def timestamp(row):
    value = datetime.fromisoformat(row["timestamp"])
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def numeric_value(row, field):
    if row.get("valid") not in (None, "", "1", "true", "True"):
        return None
    try:
        value = float(row.get(field) or "")
    except ValueError:
        return None
    return value if isfinite(value) else None


def monitor_data(source):
    metadata = json.loads((source / "metadata.json").read_text(encoding="utf-8"))
    labels = dict(metadata.get("monitor_channels") or {})
    units = {}
    path = source / "monitor_data.csv"
    for row in csv_rows(path):
        key = row["key"]
        labels.setdefault(key, row.get("name") or key)
        if row.get("unit"):
            units.setdefault(key, row["unit"])
    headers = [f"{name} [{units[key]}]" if key in units else name for key, name in labels.items()]

    def data():
        for stamp, group in groupby(csv_rows(path), timestamp):
            values = {row["key"]: numeric_value(row, "value") for row in group}
            yield stamp, [values.get(key) for key in labels]

    return headers, data()


def legacy_data(source, labels):
    columns = {}
    samples = {}
    for stream, field in (("measurements", "channel"), ("calculated_data", "metric")):
        for row in csv_rows(source / f"{stream}.csv"):
            key = row[field]
            column = stream, key
            unit = row.get("unit_si")
            label = labels.get(key, key)
            columns.setdefault(column, f"{label} [{unit}]" if unit else label)
            samples.setdefault(timestamp(row), {})[column] = numeric_value(row, "value_si")
    return list(columns.values()), (
        (stamp, [samples[stamp].get(column) for column in columns]) for stamp in sorted(samples)
    )


def export_experiment_excel(source, target, time_label, labels):
    """Write one row per recorded timestamp, using stable column keys."""
    headers, rows = (monitor_data(source) if (source / "monitor_data.csv").is_file()
                     else legacy_data(source, labels))
    if len(headers) >= 16_384:
        raise ValueError("experiment_excel_columns")
    book = Workbook(write_only=True)

    def add_sheet(number):
        sheet = book.create_sheet(f"Data {number}" if number > 1 else "Data")
        sheet.column_dimensions["A"].width = 29
        for column, header in enumerate(headers, start=2):
            sheet.column_dimensions[get_column_letter(column)].width = min(44, max(13, len(header) + 2))
        sheet.freeze_panes = "B2"
        cells = []
        for text in (time_label, *headers):
            cell = WriteOnlyCell(sheet, value=text)
            cell.data_type = "s"
            cell.font = Font(bold=True)
            cells.append(cell)
        sheet.append(cells)
        return sheet

    sheet = add_sheet(1)
    try:
        for index, (stamp, values) in enumerate(rows):
            if index and index % (MAX_EXCEL_ROWS - 1) == 0:
                sheet = add_sheet(index // (MAX_EXCEL_ROWS - 1) + 1)
            time_cell = WriteOnlyCell(sheet, value=stamp)
            time_cell.number_format = "yyyy-mm-dd hh:mm:ss.000"
            sheet.append([time_cell, *values])
        with TemporaryDirectory(dir=target.parent) as staging:
            staged = Path(staging) / target.name
            book.save(staged)
            staged.replace(target)
    finally:
        book.close()
    return target
