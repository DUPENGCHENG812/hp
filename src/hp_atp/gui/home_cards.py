"""Compact actuator rows and fan airflow formulas."""

from math import isfinite

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from hp_atp.gui.components import configure_table
from hp_atp.models.circuit_analysis import Formula


ACTUATORS = ("compressor", "eev", "sa_fan", "ea_fan")
FANS = ACTUATORS[2:]
LABELS = {
    "compressor": "compressor_feedback", "eev": "eev_feedback", "sa_fan": "sa_fan",
    "ea_fan": "home_ev_fan", "actuators": "home_actuators", "measurements": "measure",
    "trend": "trend", "ph": "analysis_ph",
}


class CommandInput(QDoubleSpinBox):
    def wheelEvent(self, event):
        event.ignore()


class ActuatorTable(QTableWidget):
    def __init__(self, tr, specs, order, submit):
        super().__init__(len(order), 6)
        self.tr, self.specs, self.order, self.submit = tr, specs, order, submit
        self.inputs, self.buttons, self.notes = {}, {}, {}
        self.dirty = set()
        self.setObjectName("monitorTable")
        self.setHorizontalHeaderLabels([tr(key) for key in (
            "device", "setpoint", "command", "feedback", "connection", "apply",
        )])
        configure_table(self)
        self.verticalHeader().setDefaultSectionSize(25)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumHeight(129)
        self.setMaximumHeight(145)
        header = self.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, size in enumerate((69, 57, 57, 79, 54), 1):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.setColumnWidth(column, size)
        for row, key in enumerate(order):
            spec = specs.get(key)
            label = {"eev": "EV", "sa_fan": "SA", "ea_fan": "EA"}.get(key, tr(key))
            for column in range(6):
                cell = QTableWidgetItem(f"{label} ({spec.unit})" if column == 0 and spec and spec.unit else label
                                        if column == 0 else "—")
                if column in (1, 2, 3):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.setItem(row, column, cell)
            control = CommandInput()
            control.setObjectName("actuatorInput")
            control.setAccessibleName(f"{label} · {tr('setpoint')}")
            if spec:
                control.setDecimals(1 if key == "compressor" else 0)
                control.setRange(spec.min, spec.max)
                control.setSingleStep(spec.step)
            control.lineEdit().textEdited.connect(lambda _, actuator=key: self.dirty.add(actuator))
            control.valueChanged.connect(lambda _, actuator=key: self.dirty.add(actuator))
            control.editingFinished.connect(lambda actuator=key: self.dirty.add(actuator))
            self.inputs[key] = control
            button = QPushButton(tr("apply"))
            button.setObjectName("actuatorApply")
            button.clicked.connect(lambda _, actuator=key: self.send(actuator))
            self.buttons[key] = button

    def resize_columns(self, compact):
        for column, size in enumerate((55, 43, 43, 50, 41) if compact else (69, 57, 57, 79, 54), 1):
            self.setColumnWidth(column, size)

    def send(self, key):
        if self.buttons[key].isEnabled():
            self.notes[key] = self.submit(key, self.inputs[key].value()) or ""
            self.dirty.discard(key)

    def show_editor(self, row, column, widget, active):
        current = self.cellWidget(row, column)
        if active and current is None:
            # Embedded widgets are owned by the table. Keep them installed and swap visibility.
            self.setCellWidget(row, column, widget)
        if active or current is not None:
            widget.setVisible(active)
        if column == 1 and active:
            self.item(row, column).setText("")

    def update_values(self, feedback, *, manual, enabled, targets, sent, statuses, events, airflow):
        for row, key in enumerate(self.order):
            spec = self.specs.get(key)
            target, actual = targets.get(key), feedback.get(key)
            editable = bool(manual and enabled and spec)
            control = self.inputs[key]
            if not editable:
                self.dirty.discard(key)
                self.notes.pop(key, None)
            if key not in self.dirty and not control.hasFocus() and spec:
                blocker = control.blockSignals(True)
                control.setValue(spec.initial if target is None else target)
                control.blockSignals(blocker)
            control.setToolTip(f"{self.tr('setpoint')}  {target:g}" if target is not None else self.tr("setpoint"))
            self.show_editor(row, 1, control, editable)
            self.buttons[key].setEnabled(editable)
            self.show_editor(row, 5, self.buttons[key], editable)
            for column, value in ((1, None if editable else target), (2, sent.get(key)), (3, actual)):
                self.item(row, column).setText("" if column == 1 and editable else
                                               f"{value:g}" if value is not None else "—")
            self.item(row, 5).setText("" if editable else "—")
            source = statuses.get(key, "data_offline")
            status = self.tr("monitor_sim_short" if source == "SIMULATED" else source)
            event = events.get(key)
            if event:
                name, reason, stamp = event
                status = self.tr(name)
                description = f"{status} · {stamp}" + (f" · {self.tr(reason)}" if reason else "")
            else:
                description = status
            self.item(row, 4).setText(status)
            self.item(row, 4).setToolTip("\n".join(filter(None, (self.tr(source), description, self.notes.get(key)))))
            formula = airflow.get(key)
            tooltip = self.tr(key) + (f" · {spec.unit}" if spec and spec.unit else "")
            if formula and actual is not None and isfinite(actual):
                try:
                    tooltip += f" · {self.tr('home_airflow')} {formula.evaluate({'rpm': actual}):.6g} {formula.unit}"
                except (ArithmeticError, ValueError):
                    pass
            self.item(row, 0).setToolTip(tooltip)


class AirflowDialog(QDialog):
    def __init__(self, tr, formulas, parent):
        super().__init__(parent)
        self.tr = tr
        self.setWindowTitle(tr("home_airflow"))
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.formulas = {}
        for key in FANS:
            field = QLineEdit(formulas.get(key).expression if key in formulas else "")
            field.setPlaceholderText(tr("home_formula_hint"))
            form.addRow(f"{tr(LABELS[key])} · m³/h", field)
            self.formulas[key] = field
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def validate(self):
        formulas = {}
        try:
            for key, field in self.formulas.items():
                expression = field.text().strip()
                if expression:
                    formula = Formula(key, expression, "m³/h")
                    if formula.names != {"rpm"}:
                        raise ValueError("home_formula_hint")
                    formulas[key] = formula
        except ValueError as exc:
            self.error.setText(self.tr(str(exc)))
        else:
            self.result_formulas = formulas
            self.accept()
