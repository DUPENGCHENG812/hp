"""Axis definitions and editing UI for pyqtgraph trend profiles."""

from dataclasses import dataclass
from math import isfinite
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from hp_atp.acquisition.circuit_readings import UNITS


@dataclass(frozen=True, slots=True)
class AxisSpec:
    key: str
    unit: str = ""
    name: str = ""
    side: str = "left"
    color: str = "#536780"
    minimum: float | None = None
    maximum: float | None = None
    spacing: float | None = None
    logarithmic: bool = False
    visible: bool = True

    def __post_init__(self):
        if (not all(isinstance(value, str) for value in (self.key, self.unit, self.name, self.color))
                or not self.key or self.side not in ("left", "right") or not QColor(self.color).isValid()
                or type(self.logarithmic) is not bool or type(self.visible) is not bool):
            raise ValueError("trend_axis_invalid")
        for value in (self.minimum, self.maximum, self.spacing):
            if value is not None and (type(value) not in (float, int) or not isfinite(value)):
                raise ValueError("trend_axis_invalid")
        if (self.minimum is None) != (self.maximum is None) or (
            self.minimum is not None and (self.minimum >= self.maximum or self.logarithmic and self.minimum <= 0)
        ) or (self.spacing is not None and self.spacing <= 0):
            raise ValueError("trend_axis_invalid")


def canonical_unit(unit):
    return UNITS.get(unit, (unit or "1", 1, 0))


def units_compatible(first, second):
    return canonical_unit(first)[0] == canonical_unit(second)[0]


def convert_value(value, original, target, *, difference=False):
    if original == target:
        return value
    _, scale, offset = canonical_unit(original)
    _, ratio, bias = canonical_unit(target)
    return (value * scale + (0 if difference else offset - bias)) / ratio


def convert_checked(value, original, target, *, difference=False):
    """Return None when the two units are not known-compatible instead of relabelling."""
    if original == target:
        return value
    source, destination = UNITS.get(original), UNITS.get(target)
    if source is None or destination is None or source[0] != destination[0]:
        return None
    _, scale, offset = source
    _, ratio, bias = destination
    return (value * scale + (0 if difference else offset - bias)) / ratio


def axis_layout(selected, variables, configured, bindings, palette):
    axes = {item.key: item for item in configured}
    resolved = {}
    for index, key in enumerate(selected):
        _, unit, _ = variables[key]
        spec = axes.get(bindings.get(key))
        if spec is None or not units_compatible(unit, spec.unit):
            spec = next((candidate for candidate in axes.values() if candidate.unit == unit), None)
        if spec is None:
            identity = unit or "axis:unitless"
            while identity in axes:
                identity = "auto:" + identity
            spec = AxisSpec(identity, unit=unit, side="left" if not axes else "right",
                            color=palette[index % len(palette)])
            axes[identity] = spec
        resolved[key] = spec.key
    return tuple(axes.values()), resolved


class AxisDialog(QDialog):
    def __init__(self, tr, axes, selected, bindings, variables, parent=None):
        super().__init__(parent)
        self.tr, self.selected, self.variables = tr, tuple(selected), variables
        self.setWindowTitle(tr("trend_y_axes"))
        self.resize(900, 575)
        layout = QVBoxLayout(self)
        hint = QLabel(tr("trend_axis_configuration_hint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels([tr(key) for key in (
            "trend_axis_name", "trend_axis_side", "unit", "trend_axis_color", "trend_axis_auto",
            "trend_axis_min", "trend_axis_max", "trend_axis_step", "trend_axis_log", "trend_axis_labels",
        )])
        for column, width in enumerate((130, 72, 72, 90, 66, 68, 68, 90, 73, 79)):
            self.table.setColumnWidth(column, width)
        layout.addWidget(self.table, 3)
        actions = QHBoxLayout()
        add = QPushButton(tr("trend_axis_add"))
        add.clicked.connect(lambda: self.add_axis(AxisSpec(uuid4().hex, side="right")))
        remove = QPushButton(tr("trend_axis_remove"))
        remove.clicked.connect(self.remove_axis)
        actions.addWidget(add)
        actions.addWidget(remove)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addWidget(QLabel(tr("trend_axis_bindings")))
        self.curves = QTableWidget(len(self.selected), 3)
        self.curves.setHorizontalHeaderLabels([tr(key) for key in ("channel", "unit", "trend_axis_name")])
        self.curves.setColumnWidth(0, 260)
        self.curves.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.curves, 3)
        self.selectors = {}
        for row, key in enumerate(self.selected):
            label, unit, _ = variables[key]
            self.curves.setItem(row, 0, self.readonly(label))
            self.curves.setItem(row, 1, self.readonly(unit))
            selector = QComboBox()
            self.curves.setCellWidget(row, 2, selector)
            self.selectors[key] = selector
        for item in axes:
            self.add_axis(item)
        self.refresh_choices(bindings)
        self.table.itemChanged.connect(lambda _: self.refresh_choices())
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def readonly(text):
        item = QTableWidgetItem(text)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        return item

    def add_axis(self, axis):
        row = self.table.rowCount()
        self.table.insertRow(row)
        name = QTableWidgetItem(axis.name)
        name.setData(Qt.ItemDataRole.UserRole, axis.key)
        self.table.setItem(row, 0, name)
        side = QComboBox()
        for key in ("left", "right"):
            side.addItem(self.tr("trend_axis_" + key), key)
        side.setCurrentIndex(side.findData(axis.side))
        self.table.setCellWidget(row, 1, side)
        for col, value in ((2, axis.unit), (3, axis.color), (5, axis.minimum),
                           (6, axis.maximum), (7, axis.spacing)):
            self.table.setItem(row, col, QTableWidgetItem("" if value is None else str(value)))
        for col, checked in ((4, axis.minimum is None), (8, axis.logarithmic), (9, axis.visible)):
            cell = self.readonly("")
            cell.setFlags(cell.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            cell.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.table.setItem(row, col, cell)
        self.refresh_choices()

    def remove_axis(self):
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())
            self.refresh_choices()

    def refresh_choices(self, chosen=None):
        for key, control in self.selectors.items():
            selection = chosen.get(key) if chosen is not None else control.currentData()
            control.clear()
            control.addItem(self.tr("trend_axis_auto"), None)
            for row in range(self.table.rowCount()):
                name, unit = (self.table.item(row, col) for col in (0, 2))
                if name is None or unit is None:
                    continue
                title, label = name.text().strip(), unit.text().strip()
                if units_compatible(self.variables[key][1], label):
                    text = f"{title} · {label}" if title and label else title or label or "—"
                    control.addItem(text, name.data(Qt.ItemDataRole.UserRole))
            control.setCurrentIndex(max(0, control.findData(selection)))

    def validate(self):
        axes = []
        try:
            for row in range(self.table.rowCount()):
                cells = [self.table.item(row, k) for k in range(10)]
                text = lambda col: cells[col].text().strip()
                check = lambda col: cells[col].checkState() == Qt.CheckState.Checked
                auto = check(4)
                axes.append(AxisSpec(
                    cells[0].data(Qt.ItemDataRole.UserRole), text(2), text(0),
                    self.table.cellWidget(row, 1).currentData(), text(3),
                    None if auto else float(text(5)), None if auto else float(text(6)),
                    float(text(7)) if text(7) else None, check(8), check(9),
                ))
        except ValueError:
            self.error.setText(self.tr("trend_axis_invalid"))
            return
        self.axes = tuple(axes)
        self.bindings = {key: control.currentData() for key, control in self.selectors.items()
                         if control.currentData() is not None}
        self.accept()
