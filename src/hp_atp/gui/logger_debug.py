"""Independently test and read a configured Logger without an experiment."""

from dataclasses import replace
from datetime import UTC, datetime
import logging
from logging.handlers import RotatingFileHandler
from math import isfinite

from PySide6.QtCore import QSettings, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from hp_atp.acquisition.circuit_readings import UNITS
from hp_atp.communication.logger_console import (
    HIOKI_CHANNEL_QUERY, HIOKI_ID_QUERY, HIOKI_READ_QUERY, LoggerTransport, parse_channels,
    parse_identity, parse_value, read_command,
)
from hp_atp.communication.profiles import LOGGER_PROTOCOLS
from hp_atp.core.config_manager import ConfigError
from hp_atp.gui.connections import InstrumentForm
from hp_atp.gui.sensor_binding import DeviceBinding
from hp_atp.simulation.config import load_channels


class LoggerDebug(QDialog):
    sample = Signal(str, float, str, object, float)
    sample_unavailable = Signal(str, str)
    binding_changed = Signal()
    disconnected = Signal()

    def __init__(self, tr, store, circuits, parent=None, *, profile=None, bind_measurement=None):
        super().__init__(parent)
        self.bind_measurement = bind_measurement
        self.tr, self.store, self.circuits = tr, store, circuits
        self.settings = QSettings(str(store.path.with_name("logger-debug.ini")), QSettings.Format.IniFormat)
        self.setWindowTitle(tr("logger_debug"))
        self.resize(830, 770)
        layout = QVBoxLayout(self)
        self.instrument = InstrumentForm(tr, profile or store.load().logger, LOGGER_PROTOCOLS, "HIOKI LR8450")
        layout.addWidget(self.instrument)
        self.transport = LoggerTransport(self)
        self.transport.completed.connect(self.completed)
        self.test_mode = False
        self.request = None
        self.poll_addresses = ()
        self.poll_index = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.read_continuous)
        self.log = logging.getLogger("hp_atp.logger_console")
        self.log.setLevel(logging.INFO)
        self.handler = None
        try:
            store.path.parent.mkdir(parents=True, exist_ok=True)
            self.handler = RotatingFileHandler(store.path.with_name("logger-communications.log"), encoding="utf-8",
                                               maxBytes=1_000_000, backupCount=2)
            self.handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            self.log.addHandler(self.handler)
        except OSError as exc:
            self.log.warning("%s", exc)
        bar = self.row(layout)
        self.button(bar, "plan_save", self.save_settings)
        self.button(bar, "device_check_tcp", lambda: self.submit("check"))
        self.button(bar, "logger_identify", lambda: self.submit("identify", HIOKI_ID_QUERY))
        self.status = QLabel(tr("offline"))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        form = QFormLayout()
        layout.addLayout(form)
        self.command = QLineEdit()
        self.expect = QCheckBox(tr("logger_expect_reply"))
        self.expect.setChecked(True)
        manual = self.row()
        manual.layout().addWidget(self.command, 1)
        manual.layout().addWidget(self.expect)
        self.button(manual, "logger_send", lambda: self.submit("manual", self.command.text(), self.expect.isChecked()))
        form.addRow(tr("logger_command"), manual)

        self.discovery = self.field("discovery_query", HIOKI_CHANNEL_QUERY)
        discovery = self.row()
        discovery.layout().addWidget(self.discovery, 1)
        self.button(discovery, "logger_discover", lambda: self.submit("discover", self.discovery.text()))
        form.addRow(tr("logger_discovery_query"), discovery)
        self.template = self.field("read_query", HIOKI_READ_QUERY)
        self.template.setPlaceholderText("{channel}")
        form.addRow(tr("logger_read_query"), self.template)
        self.channel = QComboBox()
        self.channel.setEditable(True)
        channel = self.row()
        channel.layout().addWidget(self.channel, 1)
        self.button(channel, "analysis_bind_sensor", self.bind)
        form.addRow(tr("channel"), channel)

        self.raw_unit = self.field("raw_unit")
        self.output_unit = self.field("output_unit")
        self.gain = self.field("gain", "1")
        self.offset = self.field("offset", "0")
        conversion = self.row()
        for label, field in (("input_unit", self.raw_unit), ("output_unit", self.output_unit),
                             ("analysis_scale", self.gain), ("analysis_offset", self.offset)):
            conversion.layout().addWidget(QLabel(tr(label)))
            conversion.layout().addWidget(field)
        form.addRow(conversion)

        polling = self.row(layout)
        self.period = QSpinBox()
        self.period.setRange(250, 60_000)
        self.period.setSingleStep(250)
        self.period.setSuffix(" ms")
        self.period.setValue(self.settings.value("period_ms", 1000, type=int))
        polling.layout().addWidget(QLabel(tr("logger_interval")))
        polling.layout().addWidget(self.period)
        self.button(polling, "logger_read_once", self.read_once)
        self.button(polling, "logger_continuous", self.start_polling)
        self.button(polling, "stop", self.stop)
        self.bound_channels = QCheckBox(tr("logger_bound_channels"))
        polling.layout().addWidget(self.bound_channels)
        self.values = QLabel()
        layout.addWidget(self.values)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(400)
        layout.addWidget(self.log_view, 1)
        self.finished.connect(self.cleanup)

    @staticmethod
    def row(parent=None):
        widget = QWidget()
        box = QHBoxLayout(widget)
        box.setContentsMargins(0, 0, 0, 0)
        if parent:
            parent.addWidget(widget)
        return widget

    def field(self, key, default=""):
        field = QLineEdit(self.settings.value(key, default, type=str) or default)
        field.setProperty("settingKey", key)
        return field

    def button(self, row, key, callback):
        button = QPushButton(self.tr(key))
        button.clicked.connect(lambda _checked=False: callback())
        row.layout().addWidget(button)

    def save_settings(self):
        try:
            self.store.save(replace(self.store.load(), logger=self.instrument.read()))
            for field in (self.discovery, self.template, self.raw_unit, self.output_unit, self.gain, self.offset):
                self.settings.setValue(field.property("settingKey"), field.text())
            self.settings.setValue("period_ms", self.period.value())
            self.settings.sync()
        except (ConfigError, OSError) as exc:
            self.status.setText(self.tr(str(exc)))
        else:
            self.status.setText(self.tr("language_saved"))

    def set_test_mode(self, active):
        self.test_mode = active
        if active and self.request:
            self.transport.cancel()
            self.request = None

    def submit(self, operation, command=None, expect_reply=True, *, address=None):
        if self.test_mode and (operation != "read" or not command
                               or not command.upper().startswith(":MEMORY:VREAL? ") or ";" in command):
            self.status.setText(self.tr("test_mode_notice"))
            return
        if self.transport.active:
            return
        try:
            self.request = (operation, self.channel.currentText().strip() if address is None else address, command)
            self.status.setText(self.tr("device_checking"))
            self.transport.submit(self.instrument.read(), command, expect_reply)
        except (ConfigError, ValueError) as exc:
            self.request = None
            self.status.setText(self.tr(str(exc)))

    def read_once(self, address=None):
        if address is None:
            address = self.channel.currentText().strip()
        try:
            query = read_command(self.template.text(), address)
        except ValueError as exc:
            self.status.setText(self.tr(str(exc)))
            return
        self.submit("read", query, address=address)

    def start_polling(self):
        try:
            diagram = self.circuits.load().active if self.bound_channels.isChecked() else None
            self.poll_addresses = tuple(dict.fromkeys(
                node.sensor.input_channel for node in diagram.layout.nodes
                if node.sensor and node.sensor.source == "logger" and node.sensor.input_channel
            )) if diagram else ()
        except ConfigError as exc:
            self.status.setText(self.tr(str(exc)))
            return
        if self.bound_channels.isChecked() and not self.poll_addresses:
            self.status.setText(self.tr("logger_channel_required"))
            return
        self.poll_index = 0
        self.timer.start(self.period.value())
        self.read_continuous()

    def read_continuous(self):
        if not self.transport.active:
            address = None
            if self.poll_addresses:
                address = self.poll_addresses[self.poll_index]
                self.poll_index = (self.poll_index + 1) % len(self.poll_addresses)
            self.read_once(address)

    def stop(self):
        self.timer.stop()
        self.transport.cancel()
        self.request = None
        self.poll_addresses = ()
        self.disconnected.emit()
        self.status.setText(self.tr("offline"))

    def conversion(self):
        gain, offset = float(self.gain.text()), float(self.offset.text())
        if not isfinite(gain) or gain == 0 or not isfinite(offset):
            raise ValueError("analysis_units_invalid")
        return gain, offset

    def completed(self, status, raw, elapsed):
        if self.request is None:
            return
        operation, address, command = self.request
        self.request = None
        self.log.info("%s %.1f ms command=%r response=%r", status, elapsed, command, raw)
        self.log_view.appendPlainText(f"{datetime.now():%H:%M:%S}  {elapsed:.1f} ms  {self.tr(status)}"
                                      f"\n> {command or 'TCP'}\n< {raw}")
        self.status.setText(f"{self.tr(status)} · {elapsed:.1f} ms")
        if status != "logger_received":
            if operation == "read":
                self.sample_unavailable.emit(address, status)
            return
        try:
            if operation == "identify":
                self.status.setText(parse_identity(raw))
            elif operation == "discover":
                hioki = command.strip().upper().startswith(":MEMORY:TARCH?")
                channels = parse_channels(raw, hioki=hioki)
                self.channel.clear()
                self.channel.addItems(channels)
                if not channels:
                    self.status.setText(self.tr("logger_no_channels"))
            elif operation == "read":
                hioki = command.strip().upper().startswith(":MEMORY:VREAL?")
                value, unit = parse_value(raw, self.raw_unit.text().strip(), hioki=hioki)
                gain, offset = self.conversion()
                scaled = value * gain + offset
                if not isfinite(scaled):
                    raise ValueError("analysis_units_invalid")
                self.values.setText(f"{address} · {value:.8g} {unit}  →  "
                                    f"{scaled:.8g} {self.output_unit.text().strip() or unit}")
                lifetime = max(3, 2 * max(1, len(self.poll_addresses)) * self.period.value() / 1000)
                self.sample.emit(address, value, unit, datetime.now(UTC), lifetime)
        except (ValueError, TypeError, KeyError) as exc:
            if operation == "read":
                self.sample_unavailable.emit(address, str(exc))
            self.status.setText(self.tr(str(exc)))
            self.log.warning("%s", exc)

    def bind(self):
        address = self.channel.currentText().strip()
        if not address:
            self.status.setText(self.tr("logger_channel_required"))
            return
        try:
            gain, offset = self.conversion()
            requested = self.output_unit.text().strip()
            raw = self.raw_unit.text().strip()
            calibration = None
            if requested and raw:
                output, scale, bias = UNITS[requested]
                calibration = raw, gain * scale, offset * scale + bias, output
            if self.bind_measurement is not None:
                self.bind_measurement(address, calibration)
                return
            dialog = DeviceBinding(self.tr, self.circuits, load_channels(), self.store.load().boards,
                                   "logger", address=address, calibration=calibration, parent=self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.binding_changed.emit()
            dialog.deleteLater()
        except (ConfigError, ValueError, KeyError) as exc:
            self.status.setText(self.tr(str(exc)))

    def cleanup(self, _result):
        self.stop()
        if self.handler:
            self.log.removeHandler(self.handler)
            self.handler.close()
            self.handler = None
