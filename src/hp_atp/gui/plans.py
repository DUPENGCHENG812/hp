"""Experiment planning that works while acquisition is disconnected."""

import sqlite3
from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QDateEdit, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHeaderView, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from hp_atp.storage.experiment_plans import ExperimentPlan, PlanStore, export_plans
from hp_atp.gui import theme
from hp_atp.gui.components import configure_table


class PlanPage(QWidget):
    columns = ("status", "name", "plan_start", "plan_end", "notes")
    statuses = ("plan_current", "plan_upcoming", "plan_past")

    def __init__(self, tr, store: PlanStore) -> None:
        super().__init__()
        self.tr = tr
        self.store = store
        self.today = date.today()
        self.plans: list[ExperimentPlan] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)
        self.today_label = QLabel()
        self.today_label.setObjectName("heading")
        toolbar.addWidget(self.today_label)
        toolbar.addStretch()
        add_button = QPushButton(tr("plan_new"))
        add_button.clicked.connect(lambda: self.edit(None))
        toolbar.addWidget(add_button)
        self.edit_button = QPushButton(tr("plan_edit"))
        self.edit_button.clicked.connect(self.edit_selected)
        toolbar.addWidget(self.edit_button)
        self.export_button = QPushButton(tr("plan_export"))
        self.export_button.clicked.connect(self.export)
        toolbar.addWidget(self.export_button)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, len(self.columns))
        configure_table(self.table)
        self.table.setHorizontalHeaderLabels([tr(key) for key in self.columns])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, 200)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self.update_actions)
        self.table.cellDoubleClicked.connect(lambda *_: self.edit_selected())
        layout.addWidget(self.table, 1)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.date_timer = QTimer(self)
        self.date_timer.timeout.connect(self.refresh_date)
        self.date_timer.start(1000)
        self.reload()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reload()

    def refresh_date(self) -> None:
        if date.today() != self.today:
            self.reload()

    def update_actions(self) -> None:
        self.edit_button.setEnabled(bool(self.table.selectedItems()))
        self.export_button.setEnabled(bool(self.plans))

    def selected_plan(self) -> ExperimentPlan | None:
        rows = self.table.selectionModel().selectedRows()
        return self.plans[rows[0].row()] if rows else None

    def reload(self, select_id: int | None = None) -> None:
        previous = self.selected_plan()
        if select_id is None and previous is not None:
            select_id = previous.id
        self.today = date.today()
        self.today_label.setText(f"{self.tr('plan_today')}  {self.today.isoformat()}")
        try:
            plans = self.store.list()
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.message.setText(str(exc))
            self.update_actions()
            return
        groups = {status: [] for status in self.statuses}
        for plan in plans:
            groups[plan.status(self.today)].append(plan)
        self.summary.setText("   ·   ".join(
            f"{self.tr(status)}  {len(groups[status])}" for status in self.statuses[:2]
        ))
        self.plans = [plan for status in self.statuses for plan in groups[status]]
        self.table.clearSelection()
        self.table.setRowCount(len(self.plans))
        for row, plan in enumerate(self.plans):
            values = (self.tr(plan.status(self.today)), plan.name, plan.start.isoformat(),
                      plan.end.isoformat(), plan.notes.replace("\n", " "))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 4:
                    item.setToolTip(plan.notes)
                item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                self.table.setItem(row, column, item)
            if plan.id == select_id:
                self.table.selectRow(row)
        self.message.clear()
        self.update_actions()

    def edit_selected(self) -> None:
        plan = self.selected_plan()
        if plan is not None:
            self.edit(plan)

    def edit(self, previous: ExperimentPlan | None) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("plan_new" if previous is None else "plan_edit"))
        dialog.setMinimumWidth(430)
        form = QFormLayout(dialog)
        name = QLineEdit(previous.name if previous else "")
        name.setMaxLength(200)
        start = QDateEdit()
        end = QDateEdit()
        for editor, initial in ((start, previous.start if previous else date.today()),
                                (end, previous.end if previous else date.today())):
            editor.setCalendarPopup(True)
            editor.setDisplayFormat("yyyy-MM-dd")
            editor.setDate(QDate(initial.year, initial.month, initial.day))
        notes = QPlainTextEdit(previous.notes if previous else "")
        form.addRow(self.tr("name"), name)
        form.addRow(self.tr("plan_start"), start)
        form.addRow(self.tr("plan_end"), end)
        form.addRow(self.tr("notes"), notes)
        error = QLabel()
        error.setWordWrap(True)
        form.addRow(error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(self.tr("plan_save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.tr("plan_cancel"))
        form.addRow(buttons)

        def save() -> None:
            try:
                plan = ExperimentPlan(name.text().strip(), start.date().toPython(), end.date().toPython(),
                                      notes.toPlainText().strip())
                plan_id = self.store.save(plan, previous)
            except (OSError, ValueError, sqlite3.Error) as exc:
                error.setText(self.tr(str(exc)))
                return
            self.reload(plan_id)
            dialog.accept()

        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        name.setFocus()
        dialog.exec()
        dialog.deleteLater()

    def export(self) -> None:
        self.reload()
        if not self.plans:
            return
        title = self.tr("plan_export")
        filename, _ = QFileDialog.getSaveFileName(
            self, title, f"experiment-plans-{self.today.isoformat()}.xlsx", "Excel (*.xlsx)",
        )
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() != ".xlsx":
            path = path.with_suffix(".xlsx")
            if path.exists():
                self.message.setText(self.tr("plan_export_exists"))
                return
        try:
            export_plans(path, self.plans, self.today, [self.tr(key) for key in self.columns],
                         {key: self.tr(key) for key in self.statuses})
        except (OSError, ValueError, ImportError) as exc:
            self.message.setText(str(exc))
            return
        self.message.setText(f"{self.tr('plan_exported')}  {path}")
