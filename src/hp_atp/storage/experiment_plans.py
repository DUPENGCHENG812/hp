"""Persist experiment plans and export the schedule to Excel."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Sequence


@dataclass(frozen=True)
class ExperimentPlan:
    name: str
    start: date
    end: date
    notes: str
    id: int | None = None

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("name_required")
        if self.end < self.start:
            raise ValueError("plan_invalid_dates")

    def status(self, today: date) -> str:
        if self.start > today:
            return "plan_upcoming"
        if self.end < today:
            return "plan_past"
        return "plan_current"


class PlanStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def list(self) -> list[ExperimentPlan]:
        if not self.path.exists():
            return []
        with closing(sqlite3.connect(self.path)) as database:
            rows = database.execute("SELECT name, start, end, notes, id FROM plans ORDER BY start, end, id")
            return [ExperimentPlan(name, date.fromisoformat(start), date.fromisoformat(end), notes, plan_id)
                    for name, start, end, notes, plan_id in rows]

    def save(self, plan: ExperimentPlan, previous: ExperimentPlan | None = None) -> int:
        values = (plan.name, plan.start.isoformat(), plan.end.isoformat(), plan.notes)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute(
                "CREATE TABLE IF NOT EXISTS plans (id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                "start TEXT NOT NULL, end TEXT NOT NULL, notes TEXT NOT NULL)"
            )
            if previous is None:
                cursor = database.execute("INSERT INTO plans (name, start, end, notes) VALUES (?, ?, ?, ?)", values)
                assert cursor.lastrowid is not None
                return cursor.lastrowid

            cursor = database.execute(
                "UPDATE plans SET name = ?, start = ?, end = ?, notes = ? "
                "WHERE id = ? AND name = ? AND start = ? AND end = ? AND notes = ?",
                (*values, previous.id, previous.name, previous.start.isoformat(), previous.end.isoformat(), previous.notes),
            )
            if cursor.rowcount != 1:
                raise ValueError("plan_changed")
            assert previous.id is not None
            return previous.id


def export_plans(
    path: Path, plans: Sequence[ExperimentPlan], today: date, headers: Sequence[str], statuses: dict[str, str],
) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Experiment plans"
    sheet.append(list(headers))
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="233B55")
    for plan in plans:
        sheet.append([statuses[plan.status(today)], plan.name, plan.start, plan.end, plan.notes])
        row = sheet.max_row
        for column in (2, 5):
            # User-entered names and notes are literal text, including leading equals signs.
            sheet.cell(row, column).data_type = "s"
        for column in (3, 4):
            sheet.cell(row, column).number_format = "yyyy-mm-dd"
        sheet.cell(row, 5).alignment = Alignment(wrap_text=True, vertical="top")

    for column, width in enumerate((17, 34, 15, 15, 58), 1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions

    with NamedTemporaryFile(dir=path.parent, prefix=".plans-", suffix=".xlsx", delete=False) as file:
        temporary = Path(file.name)
    try:
        workbook.save(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
