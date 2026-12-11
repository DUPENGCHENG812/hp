"""Compact actuator rows and fan airflow formulas."""

from datetime import UTC, datetime
from math import isfinite

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHeaderView,
    QGroupBox, QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from hp_atp.acquisition.airflow import FANS, OUTPUT_UNIT, airflow_formula, airflow_value
from hp_atp.gui import theme
from hp_atp.gui.components import configure_table


ACTUATORS = ("compressor", "eev", "sa_fan", "ea_fan")
LABELS = {
    "compressor": "compressor_feedback", "eev": "eev_feedback", "sa_fan": "sa_fan",
    "ea_fan": "ea_fan", "actuators": "home_actuators", "measurements": "measure",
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
                     51, 39, 40, 58, 62, 46) if compact else (
                     max((metrics.horizontalAdvance(label) for label in labels), default=0) + 12,
                     57, 47, 47, 64, 70, 54)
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


class AirflowCurveDialog(QDialog):
    """Draw the configured rpm/airflow characteristic without touching the runtime."""

    def __init__(self, parent, formula, rpm_min, rpm_max, current_rpm):
        super().__init__(parent)
        self.tr = parent.tr
        self.setWindowTitle(self.tr("airflow_curve"))
        self.resize(560, 320)
        self.formula, self.rpm_min, self.rpm_max, self.current_rpm = formula, rpm_min, rpm_max, current_rpm

    def paintEvent(self, event):  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(theme.SURFACE))
        area = self.rect().adjusted(58, 22, -22, -42)
        painter.setPen(QPen(QColor(theme.BORDER), 1))
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawRect(area)
        right = max(self.rpm_max, self.rpm_min, 1.0)
        points, valid = [], []
        for index in range(241):
            rpm = right * index / 240
            try:
                value = airflow_value(self.formula, rpm)
            except (ValueError, ArithmeticError):
                value = None
            if value is not None:
                valid.append(value)
            points.append((rpm, value))
        top = max(valid, default=0.0)
        if top <= 0:
            painter.setPen(QColor(theme.MUTED))
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, self.tr("airflow_invalid"))
            return
        left, width, height = area.left(), area.width(), area.height()

        def position(rpm, value):
            return QPointF(left + width * rpm / right, area.bottom() - height * value / top)

        if self.rpm_min > 0 or self.rpm_max < right:
            band = QRectF(position(self.rpm_min, top), position(min(self.rpm_max, right), 0))
            painter.fillRect(band, QColor(22, 163, 74, 28))
        path = QPainterPath()
        started = False
        for rpm, value in points:
            if value is None:
                started = False
                continue
            point = position(rpm, value)
            if started:
                path.lineTo(point)
            else:
                path.moveTo(point)
                started = True
        painter.setPen(QPen(QColor(theme.PRIMARY), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.setPen(QPen(QColor(theme.DANGER), 1, Qt.PenStyle.DashLine))
        painter.drawLine(position(self.current_rpm, 0), position(self.current_rpm, top))
        try:
            current = airflow_value(self.formula, self.current_rpm)
        except (ValueError, ArithmeticError):
            current = None
        if current is not None:
            painter.setBrush(QColor(theme.DANGER))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(position(self.current_rpm, current), 4, 4)
        painter.setPen(QColor(theme.MUTED))
        painter.drawText(area.adjusted(0, 0, 0, 18), Qt.AlignmentFlag.AlignCenter,
                         f"{self.current_rpm:.0f} rpm · "
                         f"{current:.1f} {OUTPUT_UNIT}" if current is not None else f"{self.current_rpm:.0f} rpm · —")
        painter.drawText(area.adjusted(2, 2, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                         f"{top:.0f} {OUTPUT_UNIT}")
        painter.drawText(area.adjusted(2, 0, 0, -2), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
                         f"0 · {right:.0f} rpm")


class AirflowDialog(QDialog):
    def __init__(self, tr, formulas, parent, feedback=None, calibrations=None):
        super().__init__(parent)
        self.tr = tr
        self.setWindowTitle(tr("home_airflow"))
        self.resize(560, 470)
        layout = QVBoxLayout(self)
        hint = QLabel(tr("airflow_formula_explanation"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.formulas, self.rpm, self.preview = {}, {}, {}
        self.minimum, self.maximum, self.version = {}, {}, {}
        for fan in FANS:
            calibration = (calibrations or {}).get(fan, {})
            panel = QGroupBox(tr(LABELS[fan]))
            form = QFormLayout(panel)
            expression = QLineEdit(formulas[fan].expression if fan in formulas else "")
            expression.setPlaceholderText(tr("home_formula_hint"))
            minimum = QDoubleSpinBox()
            maximum = QDoubleSpinBox()
            for field in (minimum, maximum):
                field.setRange(0, 1_000_000)
                field.setDecimals(0)
                field.setSuffix(" rpm")
            minimum.setValue(float(calibration.get("min", 0)))
            maximum.setValue(float(calibration.get("max", 3000)))
            stamp = QLabel(str(calibration.get("version") or "—"))
            stamp.setObjectName("caption")
            rpm = QDoubleSpinBox()
            rpm.setRange(0, 1_000_000)
            rpm.setDecimals(1)
            rpm.setSuffix(" rpm")
            actual = (feedback or {}).get(fan)
            rpm.setValue(actual if actual is not None and isfinite(actual) else 0)
            result = QLabel("—")
            preview_button = QPushButton(tr("airflow_curve"))
            preview_button.setObjectName("monitorButton")
            preview_button.clicked.connect(lambda _, key=fan: self.preview_curve(key))
            form.addRow(tr("analysis_expression"), expression)
            form.addRow(tr("airflow_range_min"), minimum)
            form.addRow(tr("airflow_range_max"), maximum)
            form.addRow(tr("airflow_version"), stamp)
            form.addRow(tr("airflow_preview_rpm"), rpm)
            form.addRow(tr("airflow_preview"), result)
            form.addRow("", preview_button)
            self.formulas[fan], self.rpm[fan], self.preview[fan] = expression, rpm, result
            self.minimum[fan], self.maximum[fan], self.version[fan] = minimum, maximum, stamp
            expression.textChanged.connect(self.update_preview)
            rpm.valueChanged.connect(self.update_preview)
            minimum.valueChanged.connect(self.update_preview)
            maximum.valueChanged.connect(self.update_preview)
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

    def preview_curve(self, fan):
        expression = self.formulas[fan].text().strip()
        try:
            formula = airflow_formula(fan, expression)
        except ValueError as exc:
            self.error.setText(self.tr(str(exc)))
            return
        dialog = AirflowCurveDialog(self, formula, self.minimum[fan].value(), self.maximum[fan].value(),
                                    self.rpm[fan].value())
        dialog.exec()
        dialog.deleteLater()

    def preview_text(self, key):
        field = self.formulas[key]
        expression = field.text().strip()
        if not expression:
            return "—", True
        lower, upper = self.minimum[key].value(), self.maximum[key].value()
        if lower > upper:
            return self.tr("airflow_range_invalid"), False
        try:
            formula = airflow_formula(key, expression)
            value = airflow_value(formula, self.rpm[key].value())
        except ValueError as exc:
            return self.tr(str(exc)), False
        except ArithmeticError:
            return self.tr("airflow_invalid"), False
        if not lower <= self.rpm[key].value() <= upper:
            return f"{self.tr('airflow_out_of_range')} · {value:.1f} {OUTPUT_UNIT}", True
        return f"{value:.6g} {OUTPUT_UNIT}", True

    def update_preview(self, *_):
        valid = True
        for key, label in self.preview.items():
            text, accepted = self.preview_text(key)
            label.setText(text)
            valid = valid and accepted
        self.save_button.setEnabled(valid)

    def validate(self):
        try:
            formulas = self.read_formulas()
            for key, formula in formulas.items():
                lower, upper = self.minimum[key].value(), self.maximum[key].value()
                if lower > upper:
                    raise ValueError("airflow_range_invalid")
                airflow_value(formula, self.rpm[key].value())
        except (ValueError, ArithmeticError) as exc:
            self.error.setText(self.tr(str(exc) if isinstance(exc, ValueError) else "airflow_invalid"))
        else:
            now = datetime.now(UTC).isoformat(timespec="seconds")
            self.result_formulas = formulas
            self.result_calibrations = {
                key: {"min": self.minimum[key].value(), "max": self.maximum[key].value(), "version": now}
                for key in formulas
            }
            self.accept()
