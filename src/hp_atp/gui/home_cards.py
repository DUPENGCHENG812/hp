"""Compact actuator rows and fan airflow formulas."""

from math import isfinite

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHeaderView,
    QGroupBox, QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from hp_atp.acquisition.airflow import FANS, OUTPUT_UNIT, airflow_formula, airflow_value
from hp_atp.gui.components import configure_table


ACTUATORS = ("compressor", "eev", "sa_fan", "ea_fan")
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
        super().__init__(len(order), 7)
        self.tr, self.specs, self.order, self.submit = tr, specs, order, submit
        self.inputs, self.buttons, self.notes = {}, {}, {}
        self.dirty = set()
        self.setObjectName("actuatorTable")
        self.setHorizontalHeaderLabels([tr(key) for key in (
            "device", "setpoint", "command", "feedback", "airflow_column", "connection", "apply",
        )])
        configure_table(self)
        self.verticalHeader().setDefaultSectionSize(max(21, self.fontMetrics().height() + 4))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.horizontalScrollBar().rangeChanged.connect(lambda *_: self.fit_height())
        header = self.horizontalHeader()
        header.setFixedHeight(max(20, header.fontMetrics().height() + 4))
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        for row, key in enumerate(order):
            spec = specs.get(key)
            label = {"eev": "EV", "sa_fan": "SA", "ea_fan": "EA"}.get(key, tr(key))
            for column in range(7):
                cell = QTableWidgetItem(f"{label} ({spec.unit})" if column == 0 and spec and spec.unit else label
                                        if column == 0 else "—")
                if column in (1, 2, 3, 4):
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
        self.resize_columns(False)

    def resize_columns(self, compact):
        metrics = self.fontMetrics()
        header_metrics = self.horizontalHeader().fontMetrics()
        labels = [self.item(row, 0).text() for row in range(self.rowCount())]
        preferred = (max((metrics.horizontalAdvance(label) for label in labels), default=0) + 8,
                     51, 39, 40, 58, 46, 40) if compact else (
                     max((metrics.horizontalAdvance(label) for label in labels), default=0) + 12,
                     57, 47, 47, 64, 53, 48)
        for column, width in enumerate(preferred):
            title = self.horizontalHeaderItem(column).text()
            self.setColumnWidth(column, max(width, header_metrics.horizontalAdvance(title) + 7))
        self.setMaximumWidth(self.horizontalHeader().length() + self.frameWidth() * 2 + 2)
        self.fit_height()

    def fit_height(self):
        visible = self.horizontalScrollBar().maximum() > 0
        scrollbar = self.horizontalScrollBar().sizeHint().height() if visible else 0
        height = self.horizontalHeader().height() + self.verticalHeader().length() + self.frameWidth() * 2
        if self.minimumHeight() != height + scrollbar:
            self.setFixedHeight(height + scrollbar)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.rowCount():
            self.fit_height()

    def sizeHint(self):
        return QSize(self.maximumWidth(), self.height())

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
            self.show_editor(row, 6, self.buttons[key], editable)
            for column, value in ((1, None if editable else target), (2, sent.get(key)), (3, actual)):
                self.item(row, column).setText("" if column == 1 and editable else
                                               f"{value:g}" if value is not None else "—")
            self.item(row, 6).setText("" if editable else "—")
            source = statuses.get(key, "data_offline")
            status = self.tr({"SIMULATED": "monitor_sim_short", "data_offline": "monitor_offline_short"}.get(source, source))
            event = events.get(key)
            if event:
                name, reason, stamp = event
                status = {"ACKNOWLEDGED": "ACK", "TIMED_OUT": "TIMEOUT",
                          "REJECTED": "REJECT", "CANCELLED": "CANCEL"}.get(name, self.tr(name))
                description = f"{self.tr(name)} · {stamp}" + (f" · {self.tr(reason)}" if reason else "")
            else:
                description = status
            self.item(row, 5).setText(status)
            self.item(row, 5).setToolTip("\n".join(filter(None, (self.tr(source), description, self.notes.get(key)))))
            value = airflow.get(key)
            cell = self.item(row, 4)
            cell.setText((f"{value:.1f}" if abs(value) < 100_000 else f"{value:.3g}") if value is not None else "—")
            cell.setToolTip(f"{value:.6g} {OUTPUT_UNIT}" if value is not None else "—")
            self.item(row, 0).setToolTip(self.tr(key) + (f" · {spec.unit}" if spec and spec.unit else ""))


class AirflowDialog(QDialog):
    def __init__(self, tr, formulas, parent, feedback=None):
        super().__init__(parent)
        self.tr = tr
        self.setWindowTitle(tr("home_airflow"))
        self.resize(490, 345)
        layout = QVBoxLayout(self)
        hint = QLabel(tr("airflow_formula_explanation"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.formulas, self.rpm, self.preview = {}, {}, {}
        for fan in FANS:
            panel = QGroupBox(tr(LABELS[fan]))
            form = QFormLayout(panel)
            expression = QLineEdit(formulas[fan].expression if fan in formulas else "")
            expression.setPlaceholderText(tr("home_formula_hint"))
            rpm = QDoubleSpinBox()
            rpm.setRange(0, 1_000_000)
            rpm.setDecimals(1)
            rpm.setSuffix(" rpm")
            actual = (feedback or {}).get(fan)
            rpm.setValue(actual if actual is not None and isfinite(actual) else 0)
            result = QLabel("—")
            form.addRow(tr("analysis_expression"), expression)
            form.addRow(tr("airflow_preview_rpm"), rpm)
            form.addRow(tr("airflow_preview"), result)
            self.formulas[fan], self.rpm[fan], self.preview[fan] = expression, rpm, result
            expression.textChanged.connect(self.update_preview)
            rpm.valueChanged.connect(self.update_preview)
            layout.addWidget(panel)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        buttons.accepted.connect(self.validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.update_preview()

    def read_formulas(self):
        result = {}
        for key, field in self.formulas.items():
            expression = field.text().strip()
            if expression:
                result[key] = airflow_formula(key, expression)
        return result

    def update_preview(self, *_):
        valid = True
        for key, field in self.formulas.items():
            text = "—"
            if expression := field.text().strip():
                try:
                    formula = airflow_formula(key, expression)
                    value = airflow_value(formula, self.rpm[key].value())
                    text = f"{value:.6g} {OUTPUT_UNIT}"
                except ValueError as exc:
                    text = self.tr(str(exc))
                    valid = False
                except ArithmeticError:
                    text = self.tr("airflow_invalid")
                    valid = False
            self.preview[key].setText(text)
        self.save_button.setEnabled(valid)

    def validate(self):
        try:
            formulas = self.read_formulas()
            for key, formula in formulas.items():
                airflow_value(formula, self.rpm[key].value())
        except (ValueError, ArithmeticError) as exc:
            self.error.setText(self.tr(str(exc) if isinstance(exc, ValueError) else "airflow_invalid"))
        else:
            self.result_formulas = formulas
            self.accept()
