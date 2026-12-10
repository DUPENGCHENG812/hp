"""Edit measurement definitions and inspect the current raw device samples."""

from copy import copy
from datetime import UTC, datetime
from uuid import uuid4

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from hp_atp.acquisition.registry import MeasurementItem
from hp_atp.core.config_manager import ConfigError
from hp_atp.core.control_inputs import CONTROL_UNITS
from hp_atp.storage.circuit_layout import SensorBinding


class BindingTable(QTableWidget):
    def __init__(self, bind):
        super().__init__(0, 13)
        self.bind = bind
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.source() is not None and event.source().objectName() == "deviceChannels":
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if self.indexAt(event.position().toPoint()).isValid():
            event.acceptProposedAction()

    def dropEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if index.isValid():
            self.selectRow(index.row())
            self.bind()
            event.acceptProposedAction()


class RegistryDialog(QDialog):
    def __init__(self, registry, readings, tr, parent, *, source="", board_id="", address="", calibration=None,
                 devices=(), test_device=None, discover=None):
        super().__init__(parent)
        self.original = registry
        self.draft = copy(registry)
        self.readings, self.tr = readings, tr
        self.source, self.board_id = source, board_id
        self.address = self.initial_address = address
        self.calibration = calibration
        self.setWindowTitle(tr("measurement_registry"))
        self.resize(1240, 630)
        self.manual_channels = set()
        if address:
            self.manual_channels.add((source, board_id, address))
        layout = QVBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(split, 1)
        _, device_layout = self.make_pane(split, tr("connection"))
        self.devices = QListWidget()
        device_layout.addWidget(self.devices, 1)
        for name, key in devices:
            item = QListWidgetItem(name, self.devices)
            item.setData(Qt.ItemDataRole.UserRole, key)
            if key == (source, board_id):
                self.devices.setCurrentItem(item)
        if self.devices.count() and self.devices.currentRow() < 0:
            self.devices.setCurrentRow(0)
        if test_device:
            device_layout.addWidget(QPushButton(tr("startup_checks"), clicked=test_device))
        if discover:
            device_layout.addWidget(QPushButton(tr("logger_debug"), clicked=discover))
        _, channel_layout = self.make_pane(split, tr("device_logger_channel"))
        self.channel_list = QListWidget()
        self.channel_list.setObjectName("deviceChannels")
        self.channel_list.setDragEnabled(True)
        self.channel_list.itemDoubleClicked.connect(lambda _: self.bind_selected())
        self.channel_list.currentItemChanged.connect(self.channel_selected)
        channel_layout.addWidget(self.channel_list, 1)
        channel_layout.addWidget(QPushButton(tr("channel_add"), clicked=self.add_channel))
        channel_layout.addWidget(QPushButton(tr("binding_selected_channel"), clicked=self.bind_selected))
        channel_layout.addWidget(QPushButton(tr("binding_reverse"), clicked=self.reverse_select))
        _, item_layout = self.make_pane(split, tr("measurement"))
        self.table = BindingTable(self.bind_selected)
        self.table.itemDoubleClicked.connect(lambda _: self.edit_selected())
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.currentCellChanged.connect(lambda *_: self.update_preview())
        self.devices.currentItemChanged.connect(lambda *_: self.load_channels())
        split.setSizes([150, 220, 860])
        self.table.setHorizontalHeaderLabels([tr(key) for key in (
            "channel", "circuit_label", "measurement_group", "show_in_measurements", "unit",
            "measurement_display_unit", "connection", "device_board", "device_logger_channel",
            "raw_reading", "measurement_scale", "measurement_offset", "measurement_period",
        )])
        for column in (2, 3, 4, 7, 9, 10, 11, 12):
            self.table.hideColumn(column)
        header = self.table.horizontalHeader()
        for column in (0, 5, 6, 8):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        item_layout.addWidget(self.table, 1)
        item_layout.addWidget(QPushButton(tr("binding_edit_item"), clicked=self.edit_selected))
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
        role_button = QPushButton(tr("control_input_mapping"))
        role_button.clicked.connect(self.edit_roles)
        actions.addWidget(role_button)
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
        self.timer.timeout.connect(self.refresh_preview)
        self.timer.start()

    @staticmethod
    def make_pane(split, title):
        pane = QWidget()
        layout = QVBoxLayout(pane)
        layout.addWidget(QLabel(title))
        split.addWidget(pane)
        return pane, layout

    def selected_device(self):
        item = self.devices.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else (self.source, self.board_id)

    def channel_selected(self, current, _previous):
        self.address = current.data(Qt.ItemDataRole.UserRole) if current else ""
        self.update_preview()

    def load_channels(self):
        device = self.selected_device()
        addresses = {key[2] for key in (*self.readings.device_samples, *self.readings.device_errors,
                                       *self.manual_channels) if key[:2] == device}
        bound = {}
        for row in range(self.table.rowCount()):
            if not all(self.table.item(row, col) for col in (0, 6, 7, 8)):
                continue
            source, board, address = [self.table.item(row, col).text() for col in (6, 7, 8)]
            if (source, board) == device and address:
                addresses.add(address)
                bound[address] = self.table.item(row, 1).text()
        selected = self.address
        self.channel_list.blockSignals(True)
        self.channel_list.clear()
        now = datetime.now(UTC)
        for address in sorted(addresses):
            sample = self.readings.device_samples.get((*device, address))
            detail = f"{sample[0]:g} {sample[1]} · {sample[2].astimezone():%H:%M:%S}" if sample and sample[2] <= now <= sample[3] else "—"
            item = QListWidgetItem(f"{address}  {detail}\n{bound.get(address, self.tr('data_offline'))}", self.channel_list)
            item.setData(Qt.ItemDataRole.UserRole, address)
            if address == selected:
                self.channel_list.setCurrentItem(item)
        self.channel_list.blockSignals(False)
        current = self.channel_list.currentItem()
        self.address = current.data(Qt.ItemDataRole.UserRole) if current is not None else ""

    def refresh_preview(self):
        self.load_channels()
        self.update_preview()

    def select_logger(self, address, calibration):
        self.source, self.board_id = "logger", ""
        self.address = self.initial_address = address
        self.calibration = calibration
        self.manual_channels.add(("logger", "", address))
        for index in range(self.devices.count()):
            if self.devices.item(index).data(Qt.ItemDataRole.UserRole) == ("logger", ""):
                self.devices.setCurrentRow(index)
                break
        self.address = address
        self.refresh_preview()

    def add_channel(self):
        address, ok = QInputDialog.getText(self, self.tr("channel_add"), self.tr("device_logger_channel"))
        if ok and address.strip():
            self.address = address.strip()
            self.manual_channels.add((*self.selected_device(), self.address))
            self.refresh_preview()

    def reverse_select(self):
        channel = (*self.selected_device(), self.address)
        for row in range(self.table.rowCount()):
            if tuple(self.table.item(row, col).text() for col in (6, 7, 8)) == channel:
                self.table.selectRow(row)
                self.table.scrollToItem(self.table.item(row, 1))
                return

    def edit_roles(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("control_input_mapping"))
        form = QFormLayout(dialog)
        controls = {}
        for role, unit in CONTROL_UNITS.items():
            selector = QComboBox()
            selector.addItem("—", "")
            if role == "sh":
                selector.addItem(self.tr("analysis_settings") + " · SH", "metric:sh")
            for row in range(self.table.rowCount()):
                if self.table.item(row, 4).text() == unit:
                    selector.addItem(self.table.item(row, 1).text(), self.table.item(row, 0).text())
            selector.setCurrentIndex(max(0, selector.findData(self.draft.control_inputs[role])))
            form.addRow(self.tr(role), selector)
            controls[role] = selector
        error = QLabel()
        form.addRow(error)
        def save():
            try:
                self.collect({role: selector.currentData() for role, selector in controls.items()})
            except (ConfigError, ValueError) as exc:
                error.setText(self.tr(str(exc)))
            else:
                dialog.accept()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)
        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        dialog.exec()

    def load_rows(self):
        self.table.setRowCount(0)
        for item in self.draft.items:
            self.insert(item)
        if self.source:
            row = next((i for i, item in enumerate(self.draft.items)
                        if (item.binding.source, item.binding.board_id) == (self.source, self.board_id)), -1)
            if row >= 0:
                self.table.selectRow(row)
        self.refresh_preview()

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
        self.insert(MeasurementItem(uuid4().hex, "", "", SensorBinding()))
        self.table.setCurrentCell(self.table.rowCount() - 1, 1)
        if self.edit_selected() != QDialog.DialogCode.Accepted:
            self.table.removeRow(self.table.rowCount() - 1)

    def edit_selected(self):
        row = self.table.currentRow()
        if row < 0:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("binding_edit_item"))
        form = QFormLayout(dialog)
        fields = {}
        for column in range(1, self.table.columnCount()):
            field = QLineEdit(self.table.item(row, column).text())
            form.addRow(self.table.horizontalHeaderItem(column).text(), field)
            fields[column] = field
        fields[1].setFocus()
        error = QLabel()
        form.addRow(error)

        def commit():
            before = {column: self.table.item(row, column).text() for column in fields}
            for column, field in fields.items():
                self.table.item(row, column).setText(field.text())
            try:
                self.draft.validate_item(self.row_item(row))
            except (ConfigError, ValueError) as exc:
                for column, value in before.items():
                    self.table.item(row, column).setText(value)
                error.setText(self.tr(str(exc)))
            else:
                dialog.accept()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)
        buttons.accepted.connect(commit)
        buttons.rejected.connect(dialog.reject)
        result = dialog.exec()
        self.refresh_preview()
        return result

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
        if row < 0 or not self.address:
            return
        source, board = self.selected_device()
        for other in range(self.table.rowCount()):
            if other != row and tuple(self.table.item(other, col).text() for col in (6, 7, 8)) == (
                source, board, self.address,
            ):
                self.error.setText(self.tr("circuit_duplicate_binding"))
                return
        self.error.clear()
        for col, value in ((6, source), (7, board), (8, self.address)):
            self.table.item(row, col).setText(value)
        if self.calibration and self.address == self.initial_address and source == self.source:
            unit, gain, offset, _ = self.calibration
            for col, value in ((9, unit), (10, gain), (11, offset)):
                self.table.item(row, col).setText(str(value))
        elif sample := self.readings.device_samples.get((source, board, self.address)):
            self.table.item(row, 9).setText(sample[1])
        self.refresh_preview()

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
            self.preview.setText(f"{sample[0]:g} {sample[1]} → {value:g} {item.unit} · {sample[2].astimezone():%H:%M:%S}")
        else:
            self.preview.setText("—")

    def collect(self, mapping=None):
        items = tuple(self.row_item(row) for row in range(self.table.rowCount()))
        self.draft.replace_items(items, self.draft.control_inputs if mapping is None else mapping)

    def save(self):
        try:
            self.collect()
            self.draft.save()
        except (OSError, ValueError, ConfigError) as exc:
            self.error.setText(self.tr(str(exc)))
            return
        self.original.replace_items(self.draft.items, self.draft.control_inputs)
        self.original.analysis = self.draft.analysis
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
