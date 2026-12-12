"""Device configuration and scoped connection diagnostics."""

from concurrent.futures import ThreadPoolExecutor
import os
from uuid import uuid4

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from hp_atp.communication.link_checks import InstrumentCheck, serial_ports
from hp_atp.communication.profiles import (
    DATA_BITS, FLOW_CONTROLS, LOGGER_PROTOCOLS, METER_PROTOCOLS, PARITIES, STOP_BITS, TCP_PORTS,
    AnalogProfile, BoardProfile, ConnectionProfiles, ConnectionProfileStore, InstrumentProfile,
)
from hp_atp.core.config_manager import ConfigError
from hp_atp.gui import theme
from hp_atp.gui.components import StatusBadge


def options(entries, selected=None) -> QComboBox:
    combo = QComboBox()
    for label, value in entries:
        combo.addItem(label, value)
    if selected is not None:
        combo.setCurrentIndex(combo.findData(selected))
    return combo


def integer(minimum: int, maximum: int, value: int) -> QSpinBox:
    field = QSpinBox()
    field.setRange(minimum, maximum)
    field.setValue(value)
    return field


def text_field(text: str, limit: int = 255) -> QLineEdit:
    field = QLineEdit()
    field.setMaxLength(limit)
    field.setText(text)
    return field


class DeviceForm(QWidget):
    def __init__(self, tr) -> None:
        super().__init__()
        self.tr = tr
        self.form = QFormLayout(self)
        self.form.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        self.form.setSpacing(8)

    def row(self, key, widget) -> None:
        self.form.addRow(self.tr(key), widget)


class BoardForm(DeviceForm):
    def __init__(self, tr, board: BoardProfile) -> None:
        super().__init__(tr)
        self.identifier = board.identifier
        self.name = text_field(board.name, 80)
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.port.lineEdit().setMaxLength(255)
        self.port.setEditText(board.port)
        self.baudrate = integer(50, 4_000_000, board.baudrate)
        self.bits = options(((str(bit), bit) for bit in DATA_BITS), board.bytesize)
        parity_keys = ("none", "even", "odd", "mark", "space")
        self.parity = options(((f"{value} · {tr('device_parity_' + label)}", value)
                              for value, label in zip(PARITIES, parity_keys, strict=True)), board.parity)
        self.stopbits = options(((f"{bit:g}", bit) for bit in STOP_BITS), board.stopbits)
        self.flow_control = options(zip((tr("none"), "RTS/CTS", "XON/XOFF"), FLOW_CONTROLS), board.flow_control)
        self.timeout = integer(100, 30_000, board.timeout_ms)
        self.protocol_reference = text_field(board.protocol_reference)
        self.protocol_reference.setPlaceholderText(tr("device_protocol_pending"))
        for key, field in (
            ("name", self.name), ("device_com", self.port), ("device_baudrate", self.baudrate),
            ("device_bits", self.bits), ("device_parity", self.parity), ("device_stopbits", self.stopbits),
            ("device_flow_control", self.flow_control), ("device_timeout_ms", self.timeout),
            ("device_board_protocol", self.protocol_reference),
        ):
            self.row(key, field)

    def read(self) -> BoardProfile:
        return BoardProfile(
            name=self.name.text().strip(), port=self.port.currentText().strip(), baudrate=self.baudrate.value(),
            bytesize=self.bits.currentData(), parity=self.parity.currentData(), stopbits=self.stopbits.currentData(),
            flow_control=self.flow_control.currentData(), timeout_ms=self.timeout.value(),
            protocol_reference=self.protocol_reference.text().strip(),
            identifier=self.identifier,
        )

    def update_ports(self, ports) -> None:
        selected = self.port.currentText()
        self.port.clear()
        for item in ports:
            self.port.addItem(item.device)
            self.port.setItemData(self.port.count() - 1, item.description, Qt.ItemDataRole.ToolTipRole)
        self.port.setEditText(selected)


class InstrumentForm(DeviceForm):
    def __init__(self, tr, profile: InstrumentProfile, protocols, model: str) -> None:
        super().__init__(tr)
        self.protocols = protocols
        self.transport = options(((tr("device_transport_" + key), key) for key in protocols), profile.transport)
        self.protocol = QComboBox()
        self.host = text_field(profile.host)
        self.port = integer(0, 65535, profile.port)
        self.port.setSpecialValueText(tr("device_endpoint_unset"))
        self.resource = text_field(profile.resource)
        self.timeout = integer(100, 30_000, profile.timeout_ms)
        self.unit_id = integer(0, 255, profile.unit_id)
        self.delimiter = options((("LF", "lf"), ("CR+LF", "crlf")), profile.delimiter)
        self.row("device_model", QLabel(model))
        for key, field in (
            ("device_transport", self.transport), ("device_protocol", self.protocol), ("device_host", self.host),
            ("device_tcp_port", self.port), ("device_resource", self.resource), ("device_timeout_ms", self.timeout),
            ("device_unit_id", self.unit_id), ("device_delimiter", self.delimiter),
        ):
            self.row(key, field)
        self._apply_transport(profile.protocol)
        self.port.setValue(profile.port)
        self.transport.currentIndexChanged.connect(self._change_transport)
        self.protocol.currentIndexChanged.connect(self._update_rows)

    def _change_transport(self) -> None:
        self._apply_transport(self.protocol.currentData())

    def _apply_transport(self, preferred: str) -> None:
        subset = self.protocols[self.transport.currentData()]
        self.protocol.blockSignals(True)
        self.protocol.clear()
        for protocol in subset:
            self.protocol.addItem(self.tr("device_protocol_" + protocol), protocol)
        self.protocol.setCurrentIndex(subset.index(preferred) if preferred in subset else 0)
        self.protocol.blockSignals(False)
        self._update_rows()

    def _update_rows(self) -> None:
        protocol = self.protocol.currentData()
        tcp = self.transport.currentData() == "tcp"
        self.form.setRowVisible(self.host, tcp)
        self.form.setRowVisible(self.port, tcp)
        self.form.setRowVisible(self.resource, not tcp)
        self.form.setRowVisible(self.unit_id, protocol == "modbus_tcp")
        self.form.setRowVisible(self.delimiter, protocol == "hioki")
        default = TCP_PORTS.get(protocol)
        previous_default = self.port.property("protocolDefault")
        if default is not None and self.port.value() in (0, previous_default):
            self.port.setValue(default)
        if default is not None:
            self.port.setProperty("protocolDefault", default)

    def read(self) -> InstrumentProfile:
        host = self.host.text().strip()
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        profile = InstrumentProfile(
            transport=self.transport.currentData(), protocol=self.protocol.currentData(), host=host,
            port=self.port.value(), timeout_ms=self.timeout.value(), resource=self.resource.text().strip(),
            unit_id=self.unit_id.value(), delimiter=self.delimiter.currentData(),
        )
        profile.validate_for(self.protocols)
        return profile


class AnalogForm(DeviceForm):
    def __init__(self, tr, profile: AnalogProfile) -> None:
        super().__init__(tr)
        self.channel = text_field(profile.channel, 80)
        self.low_v = text_field(str(profile.low_v))
        self.high_v = text_field(str(profile.high_v))
        self.low_flow = text_field("" if profile.low_flow is None else str(profile.low_flow))
        self.high_flow = text_field("" if profile.high_flow is None else str(profile.high_flow))
        self.unit = options((("—", ""), ("kg/h", "kg/h"), ("kg/min", "kg/min"), ("kg/s", "kg/s")), profile.unit)
        self.test_v = text_field("")
        self.row("device_model", QLabel("Emerson Micro Motion 1700"))
        for key, field in (
            ("device_logger_channel", self.channel), ("device_low_v", self.low_v), ("device_high_v", self.high_v),
            ("device_low_flow", self.low_flow), ("device_high_flow", self.high_flow),
            ("unit", self.unit), ("device_test_v", self.test_v),
        ):
            self.row(key, field)

    def read(self) -> AnalogProfile:
        try:
            low = float(self.low_flow.text()) if self.low_flow.text().strip() else None
            high = float(self.high_flow.text()) if self.high_flow.text().strip() else None
            return AnalogProfile(self.channel.text().strip(), float(self.low_v.text()), float(self.high_v.text()),
                                 low, high, self.unit.currentData())
        except ConfigError:
            raise
        except ValueError as exc:
            raise ConfigError("device_invalid_analog") from exc


class ConnectionDialog(QDialog):
    logger_requested = 20
    bench_requested = 21

    def __init__(self, tr, store: ConnectionProfileStore, parent=None, *, bind_sensor=None, logger_busy=lambda: False) -> None:
        super().__init__(parent)
        self.tr, self.store = tr, store
        self.logger_busy = logger_busy
        load_error = ""
        self.load_error = ""
        try:
            settings = store.load()
        except ConfigError as exc:
            settings, load_error = ConnectionProfiles(), str(exc)
            self.load_error = load_error
        self.setWindowTitle(tr("device_settings"))
        self.resize(660, 510)
        layout = QVBoxLayout(self)
        summary = QLabel(tr("device_settings_scope"))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.boards = QTabWidget()
        board_page = QWidget()
        board_layout = QVBoxLayout(board_page)
        buttons = QHBoxLayout()
        board_layout.addLayout(buttons)
        self._button(buttons, "device_add_board", self.add_board)
        self.remove_button = self._button(buttons, "device_remove_board", self.remove_board)
        buttons.addStretch(1)
        self.refresh_ports = self._button(buttons, "device_refresh_ports", self.scan_ports)
        board_layout.addWidget(self.boards, 1)
        self.tabs.addTab(board_page, tr("device_boards"))
        self.logger = InstrumentForm(tr, settings.logger, LOGGER_PROTOCOLS, "HIOKI LR8450")
        self.meter = InstrumentForm(tr, settings.meter, METER_PROTOCOLS, "YOKOGAWA WT1806R")
        self.analog = AnalogForm(tr, settings.flow)
        self.tabs.addTab(self.logger, tr("device_logger"))
        self.tabs.addTab(self.meter, tr("device_meter"))
        self.tabs.addTab(self.analog, tr("device_analog"))
        self.detected_ports = []
        for board in settings.boards:
            self.add_board(board)
        self.remove_button.setEnabled(self.boards.count() > 0)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.test_button = self._button(actions, "device_check", self.check)
        self.read_button = self._button(actions, "device_read_test", lambda: self.check(read_wt=True))
        self.logger_button = self._button(actions, "logger_debug", self.open_logger)
        self.bench_button = QPushButton("機器単体テスト")
        self.bench_button.clicked.connect(lambda: self.done(self.bench_requested))
        actions.addWidget(self.bench_button)
        self.bind_sensor = bind_sensor
        self.binding_button = self._button(actions, "analysis_bind_sensor", self.open_binding) if bind_sensor else None
        self.restore_button = self._button(actions, "restore_defaults", self.reset_profiles)
        self.restore_button.setVisible(bool(load_error))
        actions.addStretch(1)
        self.message = StatusBadge()
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.message)
        button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        button_box.button(QDialogButtonBox.StandardButton.Save).setText(tr("plan_save"))
        button_box.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("plan_cancel"))
        self.save_button = button_box.button(QDialogButtonBox.StandardButton.Save)
        self.save_button.setEnabled(not load_error)
        button_box.accepted.connect(self.save)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)
        self.probe = InstrumentCheck(self)
        self.probe.finished.connect(self.show_result)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="serial-discovery")
        self.port_scan = None
        self.checked_port = None
        self.poll = QTimer(self, interval=50)
        self.poll.timeout.connect(self.finish_scan)
        self.finished.connect(self.close_checks)
        self.tabs.currentChanged.connect(self.tab_changed)
        self.boards.currentChanged.connect(self.tab_changed)
        for form in (self.logger, self.meter):
            form.transport.currentIndexChanged.connect(self.tab_changed)
            form.protocol.currentIndexChanged.connect(self.tab_changed)
            form.host.textChanged.connect(self.tab_changed)
            form.port.valueChanged.connect(self.tab_changed)
            form.unit_id.valueChanged.connect(self.tab_changed)
        self.update_actions()
        if load_error:
            self.show_result("device_check_failed", load_error)
        else:
            self.scan_ports()

    def _button(self, layout, label, action) -> QPushButton:
        button = QPushButton(self.tr(label))
        button.clicked.connect(lambda: action())
        layout.addWidget(button)
        return button

    def add_board(self, board: BoardProfile | None = None) -> None:
        if board is None:
            names = {self.boards.widget(index).name.text().strip().casefold() for index in range(self.boards.count())}
            number = 1
            while f"p{number}" in names:
                number += 1
            board = BoardProfile(f"P{number}", identifier=uuid4().hex)
        page = BoardForm(self.tr, board)
        page.update_ports(self.detected_ports)
        index = self.boards.addTab(page, board.name)
        page.name.textChanged.connect(lambda name: self.boards.setTabText(self.boards.indexOf(page), name))
        self.boards.setCurrentIndex(index)
        self.remove_button.setEnabled(True)

    def remove_board(self) -> None:
        index = self.boards.currentIndex()
        if index >= 0:
            page = self.boards.widget(index)
            self.boards.removeTab(index)
            page.deleteLater()
        self.remove_button.setEnabled(self.boards.count() > 0)

    def update_actions(self) -> None:
        current = self.tabs.currentWidget()
        active = self.probe.profile is not None or self.port_scan is not None
        tcp = isinstance(current, InstrumentForm) and current.transport.currentData() == "tcp"
        serial = self.tabs.currentIndex() == 0 and self.boards.count() > 0
        self.test_button.setText(self.tr("device_check_analog" if current is self.analog else
                                         "device_check_com" if serial else "device_check_tcp"))
        self.test_button.setEnabled(not active and (serial or tcp or current is self.analog))
        self.read_button.setVisible(current is self.meter and self.meter.protocol.currentData() == "modbus_tcp")
        self.read_button.setEnabled(not active)
        self.logger_button.setVisible(current is self.logger)
        if self.binding_button:
            self.binding_button.setVisible(serial or current in (self.logger, self.meter))
        self.refresh_ports.setEnabled(not active)

    def open_logger(self) -> None:
        try:
            self.logger_profile = self.logger.read()
        except ConfigError as exc:
            self.show_result("device_check_failed", str(exc))
        else:
            self.done(self.logger_requested)

    def open_binding(self) -> None:
        current = self.tabs.currentWidget()
        if current is self.logger:
            self.bind_sensor("logger", "")
        elif current is self.meter:
            self.bind_sensor("meter", "")
        elif self.boards.currentWidget() is not None:
            self.bind_sensor("board", self.boards.currentWidget().identifier)

    def tab_changed(self, *_args) -> None:
        self.probe.cancel()
        self.checked_port = None
        self.message.update_value("")
        self.update_actions()

    def check(self, *, read_wt: bool = False) -> None:
        if self.tabs.currentWidget() is self.logger and self.logger_busy():
            self.show_result("device_check_failed", self.tr("logger_acquisition_busy"))
            return
        current = self.tabs.currentWidget()
        try:
            if isinstance(current, InstrumentForm):
                self.show_result("device_checking")
                self.probe.start(current.read(), read_wt=read_wt and current is self.meter)
                self.update_actions()
            elif current is self.analog:
                profile = self.analog.read()
                flow = profile.scale_voltage(float(self.analog.test_v.text()))
                self.show_result("device_conversion_ok", f"{flow:.6g} {profile.unit}")
            else:
                port = self.boards.currentWidget().port.currentText().strip()
                if not port:
                    raise ConfigError("device_com_required")
                self.checked_port = port
                self.scan_ports()
        except (ConfigError, ValueError) as exc:
            self.show_result("device_check_failed", str(exc))

    def scan_ports(self) -> None:
        if self.port_scan is None:
            self.port_scan = self.pool.submit(serial_ports)
            self.poll.start()
            self.show_result("device_checking")
            self.update_actions()

    def finish_scan(self) -> None:
        if self.port_scan is None or not self.port_scan.done():
            return
        self.poll.stop()
        future, self.port_scan = self.port_scan, None
        port, self.checked_port = self.checked_port, None
        try:
            self.detected_ports = future.result()
        except (OSError, ImportError) as exc:
            self.show_result("device_check_failed", str(exc))
            return
        for index in range(self.boards.count()):
            self.boards.widget(index).update_ports(self.detected_ports)
        if port:
            match = any(item.device.upper() == port.upper() if os.name == "nt" else item.device == port
                        for item in self.detected_ports)
            self.show_result("device_com_seen" if match else "device_com_missing", port)
        else:
            self.show_result("device_ports_found", str(len(self.detected_ports)))

    def show_result(self, key: str, detail: str = "") -> None:
        tone = ("danger" if key in ("device_check_failed", "device_timeout", "device_modbus_invalid",
                                   "device_com_missing") else "primary")
        value = self.tr(key)
        self.message.update_value(f"{value} · {self.tr(detail)}" if detail else value, tone)
        self.update_actions()

    def save(self) -> None:
        try:
            self.store.save(ConnectionProfiles(
                boards=tuple(self.boards.widget(index).read() for index in range(self.boards.count())),
                logger=self.logger.read(), meter=self.meter.read(), flow=self.analog.read(),
            ))
        except (ConfigError, OSError) as exc:
            self.show_result("device_save_failed", str(exc))
        else:
            self.accept()

    def reset_profiles(self) -> None:
        try:
            self.store.reset()
        except (ConfigError, OSError) as exc:
            self.show_result("device_save_failed", str(exc))
            return
        self.load_error = ""
        self.save_button.setEnabled(True)
        self.restore_button.setVisible(False)
        self.show_result("config_recovered")

    def close_checks(self, _result: int) -> None:
        self.probe.cancel()
        self.poll.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)
