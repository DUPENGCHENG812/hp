"""Compact actuator rows and fan airflow formulas."""

from math import isfinite

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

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


class ActuatorCard(QFrame):
    def __init__(self, tr, key, spec, submit):
        super().__init__()
        self.tr, self.key, self.spec = tr, key, spec
        self.setObjectName("panel")
        layout = QGridLayout(self)
        layout.setContentsMargins(5, 2, 5, 2)
        layout.setHorizontalSpacing(5)
        label = QLabel(tr(LABELS[key]))
        label.setWordWrap(True)
        layout.addWidget(label, 0, 0)
        self.value = QLabel("—")
        self.value.setObjectName("actuatorFeedback")
        self.value.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.value, 0, 3)
        self.target = QLabel()
        self.target.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.target, 0, 1)
        self.sent = QLabel("—")
        layout.addWidget(self.sent, 0, 2)
        self.connection = QLabel("—")
        layout.addWidget(self.connection, 0, 4)
        self.flow = None
        if key in FANS:
            self.flow = QLabel()
            self.flow.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.flow, 1, 0, 1, 3)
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
        layout.addWidget(self.commands, 1, 3, 1, 2)
        self.update_feedback(None, True, False, None)

    def update_feedback(self, value, manual, enabled, formula, *, target=None, sent=None, source="SIMULATED", status="data_offline"):
        valid = value is not None and isfinite(value) and self.spec is not None
        self.value.setText(f"{value:.6g} {self.spec.unit}".strip() if valid else "—")
        self.value.setToolTip(self.tr(source if valid else "data_offline"))
        target_text = f"{target:.6g} {self.spec.unit}".strip() if self.spec and target is not None else "—"
        self.target.setText(target_text)
        self.target.setToolTip(self.tr("setpoint"))
        self.sent.setText(f"{sent:.6g} {self.spec.unit}".strip() if self.spec and sent is not None else "—")
        self.sent.setToolTip(self.tr("command"))
        self.connection.setText(self.tr(status))
        self.connection.setToolTip(self.tr("communication_status"))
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
