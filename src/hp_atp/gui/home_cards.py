"""Actuator controls and persistent dashboard layout preferences."""

from math import isfinite

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QSpinBox, QVBoxLayout,
)

from hp_atp.models.circuit_analysis import Formula


ACTUATORS = ("compressor", "eev", "sa_fan", "ea_fan")
FANS = ACTUATORS[2:]
SECTIONS = ("actuators", "measurements", "trend", "ph")
LABELS = {
    "compressor": "compressor_feedback", "eev": "eev_feedback", "sa_fan": "sa_fan",
    "ea_fan": "home_ev_fan", "actuators": "home_actuators", "measurements": "measure",
    "trend": "trend", "ph": "analysis_ph",
}
DEFAULT_HEIGHTS = {"measurements": 350, "trend": 480, "ph": 440}


class CommandInput(QDoubleSpinBox):
    def wheelEvent(self, event):
        event.ignore()


class ActuatorCard(QFrame):
    def __init__(self, tr, key, spec, submit):
        super().__init__()
        self.tr, self.key, self.spec = tr, key, spec
        self.setObjectName("panel")
        layout = QVBoxLayout(self)
        label = QLabel(tr(LABELS[key]))
        label.setWordWrap(True)
        layout.addWidget(label)
        self.value = QLabel("—")
        self.value.setObjectName("statusValue")
        self.value.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.value)
        self.target = QLabel()
        self.target.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.target)
        self.flow = None
        if key in FANS:
            self.flow = QLabel()
            self.flow.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.flow)
        layout.addStretch(1)
        self.commands = QFrame()
        controls = QVBoxLayout(self.commands)
        controls.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        controls.addLayout(row)
        self.command = CommandInput()
        self.command.setAccessibleName(f"{label.text()} · {tr('command')}")
        if spec:
            self.command.setDecimals(1 if key == "compressor" else 0)
            self.command.setRange(spec.min, spec.max)
            self.command.setSingleStep(spec.step)
            self.command.setValue(spec.initial)
            self.command.setSuffix(f" {spec.unit}" if spec.unit else "")
        row.addWidget(self.command, 1)
        self.send = QPushButton(tr("apply"))
        self.command_status = QLabel()
        self.command_status.setTextFormat(Qt.TextFormat.PlainText)
        self.command_status.setWordWrap(True)
        self.command_status.hide()
        controls.addWidget(self.command_status)

        def send_command():
            self.command_status.setText(submit(key, self.command.value()) or "")
            self.command_status.setVisible(bool(self.command_status.text()))

        self.send.clicked.connect(send_command)
        row.addWidget(self.send)
        layout.addWidget(self.commands)
        self.update_feedback(None, True, False, None)

    def update_feedback(self, value, manual, enabled, formula, *, target=None, source="SIMULATED"):
        valid = value is not None and isfinite(value) and self.spec is not None
        self.value.setText(f"{value:.6g} {self.spec.unit}".strip() if valid else "—")
        self.value.setToolTip(self.tr(source if valid else "data_offline"))
        target_text = f"{target:.6g} {self.spec.unit}".strip() if self.spec and target is not None else "—"
        self.target.setText(f"{self.tr('setpoint')}  {target_text}")
        self.commands.setVisible(manual)
        self.commands.setEnabled(enabled and self.spec is not None)
        if not enabled:
            self.command_status.clear()
            self.command_status.hide()
        if self.flow is not None:
            airflow = "—"
            if valid and self.spec.unit.lower() == "rpm" and formula:
                try:
                    airflow = f"{formula.evaluate({'rpm': value}):.6g} {formula.unit}".strip()
                except (ArithmeticError, ValueError):
                    pass
            self.flow.setText(f"{self.tr('home_airflow')}  {airflow}")


class LayoutDialog(QDialog):
    def __init__(self, tr, sections, actuators, heights, stacked, formulas, parent):
        super().__init__(parent)
        self.tr = tr
        self.setWindowTitle(tr("home_layout"))
        self.resize(540, 640)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(tr("home_order_help")))
        self.sections = self.order_list(tr, sections)
        self.actuators = self.order_list(tr, actuators)
        layout.addWidget(self.sections, 1)
        layout.addWidget(self.actuators, 1)
        form = QFormLayout()
        layout.addLayout(form)
        self.heights = {}
        for key, height in heights.items():
            spin = QSpinBox()
            spin.setRange(260 if key == "ph" else 220, 1400)
            spin.setValue(height)
            spin.setSuffix(" px")
            form.addRow(tr(LABELS[key]), spin)
            self.heights[key] = spin
        self.stacked = QCheckBox(tr("home_stack_charts"))
        self.stacked.setChecked(stacked)
        form.addRow(self.stacked)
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

    @staticmethod
    def order_list(tr, keys):
        widget = QListWidget()
        widget.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        widget.setDefaultDropAction(Qt.DropAction.MoveAction)
        for key in keys:
            item = QListWidgetItem(tr(LABELS[key]), widget)
            item.setData(Qt.ItemDataRole.UserRole, key)
        return widget

    @staticmethod
    def order(widget):
        return tuple(widget.item(index).data(Qt.ItemDataRole.UserRole) for index in range(widget.count()))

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
