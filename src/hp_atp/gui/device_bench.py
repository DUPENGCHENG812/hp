"""Phase 3J device bench dialog: simulation-first, no real control writes."""

import shutil
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hp_atp.bench.models import BenchState, DeviceKind, SimFault
from hp_atp.bench.service import ALL_DEVICES
from hp_atp.communication.link_checks import serial_ports
from hp_atp.gui.components import configure_table
from hp_atp.gui.trend import TrendPage

STATE_TEXT = {
    BenchState.UNCONFIGURED: "未設定", BenchState.UNSUPPORTED: "非対応",
    BenchState.PROTOCOL_MISSING: "プロトコル未接続", BenchState.DISCONNECTED: "未接続",
    BenchState.CONNECTING: "接続中", BenchState.CONNECTED: "接続済み", BenchState.IDENTIFIED: "識別済み",
    BenchState.COMMUNICATION_ERROR: "通信異常", BenchState.INVALID: "データ無効",
    BenchState.SIMULATION_ONLY: "シミュレーション", BenchState.RUNNING: "運転中", BenchState.FAULT: "故障",
}
FAULTS = (("なし", SimFault.NONE), ("遅延", SimFault.DELAY), ("タイムアウト", SimFault.TIMEOUT),
          ("断線", SimFault.DISCONNECT), ("フィードバック凍結", SimFault.FREEZE),
          ("回転数偏差", SimFault.DEVIATION), ("故障", SimFault.FAULT))


class DeviceBenchDialog(QDialog):
    def __init__(self, tr, service, profiles, *, open_logger=None, open_connections=None, parent=None):
        super().__init__(parent)
        self.tr_key, self.service, self.profiles = tr, service, profiles
        self.open_logger, self.open_connections = open_logger, open_connections
        self.setWindowTitle("機器単体テスト")
        self.resize(1280, 760)
        self.setMinimumSize(860, 500)
        self.service.start()
        self._last_event = {}
        layout = QVBoxLayout(self)
        warning = QLabel("シミュレーション専用 · 実機制御は無効（プロトコル・安全条件未確認）")
        warning.setObjectName("alarmBanner")
        layout.addWidget(warning)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(splitter, 1)
        self.devices = QListWidget()
        self.devices.setMaximumWidth(220)
        for kind, device in ALL_DEVICES.items():
            item = QListWidgetItem(device.name)
            item.setData(Qt.ItemDataRole.UserRole, kind)
            self.devices.addItem(item)
        splitter.addWidget(self.devices)
        self.pages = QStackedWidget()
        splitter.addWidget(self.pages)
        self.fan_pages = {}
        for kind in (DeviceKind.SA_FAN, DeviceKind.EA_FAN):
            page = self.fan_page(kind)
            self.fan_pages[kind] = page
            self.pages.addWidget(page)
        self.pboard_page = self.pboard_panel()
        self.pages.addWidget(self.pboard_page)
        self.static_page = self.static_panel()
        self.pages.addWidget(self.static_page)
        self.devices.currentRowChanged.connect(self.page_changed)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(4, 4, 4, 4)
        self.variables = {}
        for kind in (DeviceKind.SA_FAN, DeviceKind.EA_FAN):
            for key, unit in (("target", "rpm"), ("feedback", "rpm"), ("airflow", "m³/h")):
                name = f"{kind.value}:{key}"
                self.variables[name] = (f"{'SA' if kind == DeviceKind.SA_FAN else 'EA'} {key}", unit, float)
        self.trend = TrendPage(self.tr_key, self.variables, capacity=20_000, initial=tuple(self.variables))
        right_layout.addWidget(self.trend, 3)
        self.log = QTableWidget(0, 4)
        self.log.setHorizontalHeaderLabels(("時刻", "方向", "内容", "詳細"))
        configure_table(self.log)
        self.log.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        right_layout.addWidget(self.log, 2)
        splitter.addWidget(right)
        splitter.setSizes([220, 520, 540])
        self.timer = QTimer(self, interval=120)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.devices.setCurrentRow(0)

    def fan_page(self, kind):
        page = QWidget()
        page.kind = kind
        w = {}
        layout = QVBoxLayout(page)
        form = QFormLayout()
        device = ALL_DEVICES[kind]
        w["name"] = QLabel(f"{device.name} / {device.model}")
        w["transport"] = QLabel(device.transport)
        w["protocol"] = QLabel(f"{device.capability.protocol} · シミュレーター")
        w["state"] = QLabel("未接続")
        w["identified"] = QLabel("未識別")
        w["updated"] = QLabel("—")
        w["response"] = QLabel("—")
        w["timeouts"] = QLabel("0")
        w["errors"] = QLabel("0")
        w["last_error"] = QLabel("—")
        w["source"] = QLabel("SIMULATED")
        for label, key in (("機器", "name"), ("通信方式", "transport"), ("プロトコル", "protocol"),
                           ("状態", "state"), ("識別", "identified"), ("最終通信", "updated"),
                           ("応答時間", "response"), ("タイムアウト", "timeouts"),
                           ("エラー回数", "errors"), ("最新エラー", "last_error"),
                           ("データ出所", "source")):
            form.addRow(label, w[key])
        layout.addLayout(form)
        read_form = QFormLayout()
        for label, key in (("目標 rpm", "target_value"), ("送信値 rpm", "sent"),
                           ("ACK", "ack"), ("実績 rpm", "feedback"),
                           ("偏差 rpm / %", "deviation"), ("演算風量 m³/h", "airflow"),
                           ("データ有効性", "validity")):
            w[key] = QLabel("—")
            read_form.addRow(label, w[key])
        layout.addLayout(read_form)
        controls = QHBoxLayout()
        w["connect"] = QPushButton("接続")
        w["disconnect"] = QPushButton("切断")
        w["read"] = QPushButton("単発読取")
        for key in ("connect", "disconnect", "read"):
            controls.addWidget(w[key])
        layout.addLayout(controls)
        target_row = QHBoxLayout()
        w["target"] = QDoubleSpinBox()
        w["target"].setRange(0, 2000)
        w["target"].setDecimals(1)
        w["target"].setSuffix(" rpm")
        for key, label in (("apply", "目標値を適用"), ("start", "模擬起動"), ("stop", "模擬停止")):
            w[key] = QPushButton(label)
        for key in ("target", "apply", "start", "stop"):
            target_row.addWidget(w[key])
        layout.addLayout(target_row)
        fault_row = QHBoxLayout()
        w["fault"] = QComboBox()
        for label, value in FAULTS:
            w["fault"].addItem(label, value)
        w["inject"] = QPushButton("障害を注入")
        w["recover"] = QPushButton("復旧")
        fault_row.addWidget(QLabel("模擬障害"))
        fault_row.addWidget(w["fault"])
        fault_row.addWidget(w["inject"])
        fault_row.addWidget(w["recover"])
        layout.addLayout(fault_row)
        record_row = QHBoxLayout()
        w["record_start"] = QPushButton("記録開始")
        w["record_stop"] = QPushButton("記録停止")
        w["export"] = QPushButton("CSV/ログを書き出す")
        w["session"] = QLabel("—")
        for key in ("record_start", "record_stop", "export"):
            record_row.addWidget(w[key])
        record_row.addWidget(w["session"], 1)
        layout.addLayout(record_row)
        w["disabled_reason"] = QLabel()
        w["disabled_reason"].setObjectName("caption")
        layout.addWidget(w["disabled_reason"])
        layout.addStretch(1)
        w["connect"].clicked.connect(lambda: self.service.connect(kind))
        w["disconnect"].clicked.connect(lambda: self.service.disconnect(kind))
        w["read"].clicked.connect(lambda: self.service.read_once(kind))
        w["apply"].clicked.connect(lambda: self.service.fan_target(kind, w["target"].value()))
        w["start"].clicked.connect(lambda: self.service.fan_start(kind))
        w["stop"].clicked.connect(lambda: self.service.fan_stop(kind))
        w["inject"].clicked.connect(lambda: self.service.inject(kind, w["fault"].currentData()))
        w["recover"].clicked.connect(lambda: self.service.inject(kind, SimFault.NONE))
        w["record_start"].clicked.connect(lambda: self.service.start_record(kind, note="device bench"))
        w["record_stop"].clicked.connect(lambda: self.service.stop_record("operator"))
        w["export"].clicked.connect(lambda: self.export_record(page))
        page.w = w
        return page

    def pboard_panel(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        board = self.profiles.boards[0] if self.profiles.boards else None
        form = QFormLayout()
        form.addRow("機器", QLabel("制御基板（P板）"))
        form.addRow("通信方式", QLabel(f"Serial · {board.port or '未設定'} · {getattr(board, 'baudrate', '—')} bps"
                                       if board else "Serial · 未設定"))
        form.addRow("プロトコル", QLabel("bench-sim-pboard（独立した模擬プロトコル）"))
        form.addRow("実プロトコル", QLabel("未確認 · 実送信は行いません"))
        self.pboard_state = QLabel("未接続")
        form.addRow("状態", self.pboard_state)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.pboard_connect = QPushButton("模擬接続")
        self.pboard_disconnect = QPushButton("切断")
        self.pboard_identify = QPushButton("模擬識別")
        self.pboard_ports = QPushButton("ポート再スキャン")
        for widget in (self.pboard_connect, self.pboard_disconnect, self.pboard_identify, self.pboard_ports):
            row.addWidget(widget)
        layout.addLayout(row)
        self.pboard_port_label = QLabel("ポート未スキャン")
        layout.addWidget(self.pboard_port_label)
        command_row = QHBoxLayout()
        self.pboard_command = QLineEdit("SIM:READ")
        self.pboard_send = QPushButton("模擬コマンド送信")
        command_row.addWidget(self.pboard_command, 1)
        command_row.addWidget(self.pboard_send)
        layout.addLayout(command_row)
        note = QLabel("実プロトコルが確認されるまで、この画面は独立した模擬フレームのみを送受信します。")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        self.pboard_connect.clicked.connect(lambda: self.service.connect(DeviceKind.PBOARD))
        self.pboard_disconnect.clicked.connect(lambda: self.service.disconnect(DeviceKind.PBOARD))
        self.pboard_identify.clicked.connect(lambda: self.service.read_once(DeviceKind.PBOARD))
        self.pboard_ports.clicked.connect(self.scan_serial_ports)
        self.pboard_send.clicked.connect(
            lambda: self.service.pboard_request(self.pboard_command.text().strip() or "SIM:READ"))
        return page

    def scan_serial_ports(self):
        try:
            ports = serial_ports()
        except (OSError, ImportError) as exc:
            self.pboard_port_label.setText(f"ポート取得失敗: {exc}")
            return
        self.pboard_port_label.setText(
            "検出ポート: " + (", ".join(f"{item.device} ({item.description})" for item in ports)
                              if ports else "なし"))

    def static_panel(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.static_text = QLabel()
        self.static_text.setWordWrap(True)
        layout.addWidget(self.static_text)
        row = QHBoxLayout()
        self.open_logger_button = QPushButton("Logger デバッグを開く")
        self.open_connections_button = QPushButton("機器接続設定を開く")
        self.open_logger_button.setEnabled(self.open_logger is not None)
        self.open_connections_button.setEnabled(self.open_connections is not None)
        row.addWidget(self.open_logger_button)
        row.addWidget(self.open_connections_button)
        layout.addLayout(row)
        layout.addStretch(1)
        self.open_logger_button.clicked.connect(lambda: self.open_logger and self.open_logger())
        self.open_connections_button.clicked.connect(
            lambda: self.open_connections and self.open_connections())
        return page

    def export_record(self, page):
        root = Path(self.service.root, "bench")
        directories = sorted(root.glob("*")) if root.is_dir() else []
        directory = self.service.record_directory() or (directories[-1] if directories else None)
        if directory is None:
            page.w["disabled_reason"].setText("書き出せる記録がありません。")
            return
        target, _ = QFileDialog.getSaveFileName(self, "記録の書き出し", str(Path.home() / "bench-record.csv"),
                                                "CSV (*.csv);;ログ (*.log)")
        if not target:
            return
        source = Path(directory) / ("samples.csv" if target.endswith(".csv") else "comm.log")
        if not source.exists():
            page.w["disabled_reason"].setText(f"{source.name} がありません。")
            return
        shutil.copyfile(source, target)
        page.w["disabled_reason"].setText(f"書き出しました: {target}")

    # -- polling -------------------------------------------------------
    @staticmethod
    def _kind_of(item):
        return DeviceKind(item.data(Qt.ItemDataRole.UserRole))

    def page_changed(self, row):
        if row < 0:
            return
        kind = self._kind_of(self.devices.item(row))
        if kind in self.fan_pages:
            self.pages.setCurrentWidget(self.fan_pages[kind])
            self.trend.set_channels((f"{kind.value}:target", f"{kind.value}:feedback", f"{kind.value}:airflow"))
        elif kind == DeviceKind.PBOARD:
            self.pages.setCurrentWidget(self.pboard_page)
        else:
            device = ALL_DEVICES[kind]
            detail = {
                DeviceKind.LOGGER: "既存の Logger デバッグ（接続確認・チャンネル読取・生応答）を再利用します。",
                DeviceKind.METER: "既存の Modbus FC04 更新カウンタ読み取り診断のみ。連続電力取得は未確認です。",
                DeviceKind.FLOW: ("Micro Motion 1700 は 1–5 V アナログ入力として Logger 経由で読みます。"
                                  f"チャンネル: {self.profiles.flow.channel or '未設定'} · "
                                  f"{self.profiles.flow.low_v:g}–{self.profiles.flow.high_v:g} V · "
                                  f"{self.profiles.flow.unit or '単位未設定'}"),
            }.get(kind, device.note or "読み取り専用の予約項目です。実機制御は行いません。")
            self.static_text.setText(
                f"{device.name} / {device.model}\n通信方式: {device.transport}\n"
                f"プロトコル: {device.capability.protocol or '—'}\n{detail}\n"
                "この画面では既存の診断機能を再利用し、実機制御は行いません。")
            self.open_logger_button.setEnabled(kind == DeviceKind.LOGGER and self.open_logger is not None)
            self.open_connections_button.setEnabled(self.open_connections is not None)
            self.pages.setCurrentWidget(self.static_page)

    def refresh(self):
        snapshots, logs = self.service.snapshot()
        item = self.devices.currentItem()
        if item is None:
            return
        kind = self._kind_of(item)
        if kind in self.fan_pages:
            self.refresh_fan(kind, snapshots, logs)
        elif kind == DeviceKind.PBOARD:
            device = snapshots.get(DeviceKind.PBOARD)
            self.pboard_state.setText(STATE_TEXT.get(device.state, "未接続") if device else "未接続")
            self._fill_log(kind, logs)
        else:
            self._fill_log(kind, logs)

    def refresh_fan(self, kind, snapshots, logs):
        page = self.fan_pages[kind]
        w = page.w
        device = snapshots.get(kind)
        fan = device.fan if device else None
        w["state"].setText(STATE_TEXT.get(device.state, device.state.value) if device else "未接続")
        w["identified"].setText("識別済み" if device and device.identified else "未識別")
        w["updated"].setText(fan.updated_at.astimezone().strftime("%H:%M:%S") if fan and fan.updated_at else "—")
        w["response"].setText(f"{fan.response_ms:.0f} ms" if fan and fan.response_ms else "—")
        w["timeouts"].setText(str(device.timeouts if device else 0))
        w["errors"].setText(str(device.errors if device else 0))
        w["last_error"].setText((device.last_error or "—") if device else "—")
        w["target_value"].setText(f"{fan.target_rpm:.1f}" if fan and fan.target_rpm is not None else "—")
        w["sent"].setText(f"{fan.sent_rpm:.1f}" if fan and fan.sent_rpm is not None else "—")
        w["ack"].setText("ACK あり" if fan and fan.acknowledged else "—")
        w["feedback"].setText(f"{fan.feedback_rpm:.1f}" if fan and fan.feedback_rpm is not None else "未取得")
        if fan and fan.feedback_rpm is not None and fan.target_rpm:
            deviation = fan.feedback_rpm - fan.target_rpm
            w["deviation"].setText(f"{deviation:+.1f} / {deviation / fan.target_rpm * 100:+.1f}%")
        else:
            w["deviation"].setText("—")
        w["airflow"].setText(f"{fan.airflow_m3h:.1f}" if fan and fan.airflow_m3h is not None else "—")
        w["validity"].setText("有効" if fan and fan.valid else (fan.reason if fan and fan.reason else "無効"))
        connected = bool(device and device.connected)
        w["connect"].setEnabled(not connected)
        w["disconnect"].setEnabled(connected)
        for key in ("apply", "start", "stop", "read"):
            w[key].setEnabled(connected)
        w["disabled_reason"].setText(self.service._blocked_reason)
        self._feed_trend(kind, fan)
        self.trend.draw()
        self._fill_log(kind, logs)

    def _feed_trend(self, kind, fan):
        if fan is None:
            return
        stamp = datetime.now(UTC).timestamp()
        for key, value in (("target", fan.target_rpm), ("feedback", fan.feedback_rpm),
                           ("airflow", fan.airflow_m3h)):
            self.trend.buffer.append(f"{kind.value}:{key}", stamp,
                                     float("nan") if value is None else float(value))
        previous = self._last_event.get(kind)
        if previous is not None and previous != fan.state:
            self.trend.record_event("control", f"{kind.value} · {STATE_TEXT.get(fan.state, fan.state.value)}")
        self._last_event[kind] = fan.state

    def _fill_log(self, kind, logs):
        entries = [entry for entry in logs if entry.kind == kind][-200:]
        self.log.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            for column, text in enumerate((entry.timestamp.astimezone().strftime("%H:%M:%S"),
                                           entry.direction, entry.text, entry.detail)):
                self.log.setItem(row, column, QTableWidgetItem(text))
        if entries:
            self.log.scrollToBottom()

    def closeEvent(self, event):  # noqa: N802 - Qt API
        self.timer.stop()
        self.service.close()
        super().closeEvent(event)
