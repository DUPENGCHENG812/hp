"""Edit measurement definitions and inspect the current raw device samples."""

from copy import copy
from datetime import UTC, datetime
from uuid import uuid4

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from hp_atp.acquisition.registry import MeasurementItem
from hp_atp.core.config_manager import ConfigError
from hp_atp.storage.circuit_layout import SensorBinding


class RegistryDialog(QDialog):
    def __init__(self, registry, readings, tr, parent, *, source="", board_id="", address="", calibration=None):
        super().__init__(parent)
        self.original = registry
        self.draft = copy(registry)
        self.readings, self.tr = readings, tr
        self.source, self.board_id = source, board_id
        self.address, self.calibration = address, calibration
        self.setWindowTitle(tr("measurement_registry"))
        self.resize(1080, 540)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 13)
        self.table.setHorizontalHeaderLabels([tr(key) for key in (
            "channel", "circuit_label", "measurement_group", "show_in_measurements", "unit",
            "measurement_display_unit", "connection", "device_board", "device_logger_channel",
            "raw_reading", "measurement_scale", "measurement_offset", "measurement_period",
        )])
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        for key, action in (
            ("add", self.add_item), ("measurement_up", lambda: self.move_row(-1)),
            ("measurement_down", lambda: self.move_row(1)), ("import", self.import_file),
            ("export", self.export_file),
        ):
            button = QPushButton(tr(key))
            button.clicked.connect(action)
            actions.addWidget(button)
        if self.address:
            bind = QPushButton(f"{tr('analysis_bind_sensor')} · {self.address}")
            bind.clicked.connect(self.bind_selected)
            actions.addWidget(bind)
        self.preview = QLabel()
        self.error = QLabel()
        layout.addWidget(self.preview)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        self.load_rows()
        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self.update_preview)
        self.timer.start()

    def load_rows(self):
        self.table.setRowCount(0)
        for item in self.draft.items:
            self.insert(item)
        if self.source:
            row = next((i for i, item in enumerate(self.draft.items)
                        if (item.binding.source, item.binding.board_id) == (self.source, self.board_id)), -1)
            if row >= 0:
                self.table.selectRow(row)

    def insert(self, item):
        row = self.table.rowCount()
        self.table.insertRow(row)
        binding = item.binding
        for column, value in enumerate((
            item.id, item.name, item.group, int(item.visible), item.unit, item.display_unit,
            binding.source, binding.board_id, binding.input_channel, binding.input_unit,
            binding.scale, binding.offset, item.period,
        )):
            cell = QTableWidgetItem(str(value))
            if column == 0:
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, column, cell)

    def add_item(self):
        self.insert(MeasurementItem(uuid4().hex, "", "", SensorBinding(source=self.source, board_id=self.board_id)))
        self.table.setCurrentCell(self.table.rowCount() - 1, 1)

    def move_row(self, direction):
        row = self.table.currentRow()
        target = row + direction
        if row < 0 or not 0 <= target < self.table.rowCount():
            return
        for col in range(self.table.columnCount()):
            first, second = self.table.takeItem(row, col), self.table.takeItem(target, col)
            self.table.setItem(row, col, second)
            self.table.setItem(target, col, first)
        self.table.selectRow(target)

    def bind_selected(self):
        row = self.table.currentRow()
        if row < 0:
            return
        for col, value in ((6, self.source), (7, self.board_id), (8, self.address)):
            self.table.item(row, col).setText(value)
        if self.calibration:
            unit, gain, offset, _ = self.calibration
            for col, value in ((9, unit), (10, gain), (11, offset)):
                self.table.item(row, col).setText(str(value))

    def row_item(self, row):
        values = [self.table.item(row, col).text().strip() for col in range(self.table.columnCount())]
        key, name, group, visible, unit, display, source, board, address, raw, scale, offset, period = values
        old = next((item for item in self.draft.items if item.id == key), None)
        role, kind = (old.binding.display_channel, old.kind) if old else ("", "sensor")
        if visible not in {"0", "1"}:
            raise ValueError("circuit_invalid")
        return MeasurementItem(key, name, unit, SensorBinding(role, source, board, address, raw,
                              float(scale), float(offset)), group, visible == "1", float(period), display, kind)

    def update_preview(self):
        row = self.table.currentRow()
        try:
            item = self.row_item(row) if row >= 0 else None
            sample = self.readings.raw_sample(item, datetime.now(UTC)) if item else None
        except (ConfigError, ValueError):
            sample = None
        if sample and sample[1] == item.binding.input_unit:
            value = sample[0] * item.binding.scale + item.binding.offset
            self.preview.setText(f"{sample[0]:g} {sample[1]} → {value:g} {item.unit}")
        else:
            self.preview.setText("—")

    def collect(self):
        items = tuple(self.row_item(row) for row in range(self.table.rowCount()))
        if len({item.id for item in items}) != len(items):
            raise ConfigError("circuit_invalid")
        prior = self.draft.items
        self.draft.items = ()
        try:
            for item in items:
                self.draft.set_item(item)
        except (ValueError, ConfigError):
            self.draft.items = prior
            raise

    def save(self):
        try:
            self.collect()
            self.draft.save()
        except (OSError, ValueError, ConfigError) as exc:
            self.error.setText(self.tr(str(exc)))
            return
        self.original.items, self.original.analysis = self.draft.items, self.draft.analysis
        self.accept()

    def import_file(self):
        from pathlib import Path

        path, _ = QFileDialog.getOpenFileName(self, self.tr("import"), filter="JSON (*.json)")
        if path:
            try:
                self.draft.read(Path(path))
            except (OSError, ValueError, KeyError, TypeError, ConfigError) as exc:
                self.error.setText(self.tr(str(exc)))
            else:
                self.load_rows()

    def export_file(self):
        from pathlib import Path

        path, _ = QFileDialog.getSaveFileName(self, self.tr("export"), filter="JSON (*.json)")
        if path:
            try:
                self.collect()
                self.draft.save(Path(path))
            except (OSError, ValueError, ConfigError) as exc:
                self.error.setText(self.tr(str(exc)))
