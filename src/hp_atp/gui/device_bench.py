"""Phase 3J device bench dialog: simulation-first, no real control writes."""

import json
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
    QMessageBox,
    QPushButton,
    QScrollArea,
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
        self.setWindowTitle(tr("device_bench") if tr("device_bench") != "device_bench" else "機器単体テスト")
        self.resize(1280, 760)
        self.setMinimumSize(860, 500)
        self.service.start()
        self._last_event = {}
        self._seen_rejection = {}
        self._closed = False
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
        self.flow_page = self.flow_panel()
        self.pages.addWidget(self.flow_page)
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
        self.variables["flow:voltage"] = ("流量計 電圧", "V", float)
        self.variables["flow:value"] = ("流量計 流量", "m³/h", float)
        self.trend = TrendPage(self.tr_key, self.variables, capacity=20_000, initial=tuple(self.variables))
        right_layout.addWidget(self.trend, 3)
        self.log = QTableWidget(0, 4)
        self.log.setHorizontalHeaderLabels(("時刻", "方向", "内容", "詳細"))
        configure_table(self.log)
        self.log.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        right_layout.addWidget(self.log, 2)
        splitter.addWidget(right)
        splitter.setSizes([220, 540, 520])
        self.timer = QTimer(self, interval=120)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.devices.setCurrentRow(0)
        self._localize()

    # -- fan page ------------------------------------------------------
    def fan_page(self, kind):
        page = QWidget()
        page.kind = kind
        w = {}
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        form = QFormLayout()
        device = ALL_DEVICES[kind]
        for label, key, value in (
            ("機器", "name", f"{device.name} / {device.model}"),
            ("通信方式", "transport", device.transport),
            ("プロトコル", "protocol", f"{device.capability.protocol} · シミュレーター"),
            ("状態", "state", "未接続"), ("識別", "identified", "未識別"),
            ("運転要求", "run_requested", "停止"), ("最終通信", "last_success", "—"),
            ("更新時刻", "refreshed", "—"), ("応答時間", "response", "—"),
            ("タイムアウト", "timeouts", "0"), ("エラー回数", "errors", "0"),
            ("最新エラー", "last_error", "—"), ("データ出所", "source", "SIMULATED"),
        ):
            w[key] = QLabel(value)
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
        for key, label in (("connect", "接続"), ("disconnect", "切断"), ("read", "単発読取")):
            w[key] = QPushButton(label)
            controls.addWidget(w[key])
        layout.addLayout(controls)
        target_row = QHBoxLayout()
        w["target"] = QDoubleSpinBox()
        w["target"].setRange(0, 2000)
        w["target"].setDecimals(1)
        w["target"].setSuffix(" rpm")
        for key, label in (("apply", "目標値を適用"), ("start", "模擬起動"), ("stop", "模擬停止")):
            w[key] = QPushButton(label)
        target_row.insertWidget(0, QLabel("目標入力"))
        for key in ("target", "apply", "start", "stop"):
            target_row.addWidget(w[key])
        layout.addLayout(target_row)
        read_row = QHBoxLayout()
        w["period"] = QDoubleSpinBox()
        w["period"].setRange(0.1, 60)
        w["period"].setDecimals(1)
        w["period"].setValue(1.0)
        w["period"].setSuffix(" s")
        w["continuous_start"] = QPushButton("連続読取開始")
        w["continuous_stop"] = QPushButton("連続読取停止")
        read_row.addWidget(QLabel("読取周期"))
        for key in ("period", "continuous_start", "continuous_stop"):
            read_row.addWidget(w[key])
        layout.addLayout(read_row)
        stats_row = QHBoxLayout()
        w["reads"] = QLabel("成功 0")
        w["interval"] = QLabel("実周期 —")
        w["last_valid"] = QLabel("最終有効 —")
        w["continuous"] = QLabel("連続停止")
        for key in ("reads", "interval", "last_valid", "continuous"):
            stats_row.addWidget(w[key])
        layout.addLayout(stats_row)
        fault_row = QHBoxLayout()
        w["fault"] = QComboBox()
        for label, value in FAULTS:
            w["fault"].addItem(label, value)
        w["inject"] = QPushButton("障害を注入")
        w["recover"] = QPushButton("復旧")
        fault_row.addWidget(QLabel("模擬障害"))
        for key in ("fault", "inject", "recover"):
            fault_row.addWidget(w[key])
        layout.addLayout(fault_row)
        hint = QLabel("復旧後は「模擬起動」で再開してください。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        note_row = QHBoxLayout()
        w["note"] = QLineEdit()
        w["note"].setPlaceholderText("テスト備考")
        note_row.addWidget(QLabel("備考"))
        note_row.addWidget(w["note"], 1)
        layout.addLayout(note_row)
        record_row = QHBoxLayout()
        for key, label in (("record_start", "記録開始"), ("record_stop", "記録停止"),
                           ("export_csv", "CSV 書き出し"), ("export_log", "ログ 書き出し")):
            w[key] = QPushButton(label)
            record_row.addWidget(w[key])
        layout.addLayout(record_row)
        history_row = QHBoxLayout()
        w["sessions"] = QComboBox()
        w["sessions"].setMinimumWidth(260)
        w["refresh_sessions"] = QPushButton("履歴更新")
        history_row.addWidget(QLabel("テスト履歴"))
        history_row.addWidget(w["sessions"], 1)
        history_row.addWidget(w["refresh_sessions"])
        layout.addLayout(history_row)
        w["session"] = QLabel("—")
        layout.addWidget(w["session"])
        w["message"] = QLabel()
        w["message"].setWordWrap(True)
        layout.addWidget(w["message"])
        w["disabled_reason"] = QLabel()
        w["disabled_reason"].setObjectName("caption")
        layout.addWidget(w["disabled_reason"])
        layout.addStretch(1)
        w["connect"].clicked.connect(lambda: self._request(w["message"], self.service.connect(kind)))
        w["disconnect"].clicked.connect(lambda: self._request(w["message"], self.service.disconnect(kind)))
        w["read"].clicked.connect(lambda: self._request(w["message"], self.service.read_once(kind)))
        w["apply"].clicked.connect(lambda: self._request(w["message"], self.service.fan_target(kind, w["target"].value())))
        w["start"].clicked.connect(lambda: self._request(w["message"], self.service.fan_start(kind)))
        w["stop"].clicked.connect(lambda: self._request(w["message"], self.service.fan_stop(kind)))
        w["continuous_start"].clicked.connect(
            lambda: self._request(w["message"], self.service.start_continuous(kind, w["period"].value())))
        w["continuous_stop"].clicked.connect(lambda: self._request(w["message"], self.service.stop_continuous(kind)))
        w["inject"].clicked.connect(lambda: self._request(w["message"], self.service.inject(kind, w["fault"].currentData())))
        w["recover"].clicked.connect(lambda: self._request(w["message"], self.service.inject(kind, SimFault.NONE)))
        w["record_start"].clicked.connect(lambda: self.start_record(kind, page))
        w["record_stop"].clicked.connect(lambda: self._request(w["message"], self.service.stop_record("operator")))
        w["export_csv"].clicked.connect(lambda: self.export_record(kind, page, "csv"))
        w["export_log"].clicked.connect(lambda: self.export_record(kind, page, "log"))
        w["refresh_sessions"].clicked.connect(lambda: self.refresh_sessions(kind, page))
        page.w = w
        page.scroll = scroll
        return page

    # -- other pages ---------------------------------------------------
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
        self.pboard_connect.clicked.connect(lambda: self._request(self.pboard_port_label, self.service.connect(DeviceKind.PBOARD)))
        self.pboard_disconnect.clicked.connect(lambda: self._request(self.pboard_port_label, self.service.disconnect(DeviceKind.PBOARD)))
        self.pboard_identify.clicked.connect(lambda: self._request(self.pboard_port_label, self.service.read_once(DeviceKind.PBOARD)))
        self.pboard_ports.clicked.connect(self.scan_serial_ports)
        self.pboard_send.clicked.connect(
            lambda: self._request(self.pboard_port_label, self.service.pboard_request(self.pboard_command.text().strip() or "SIM:READ")))
        return page

    def flow_panel(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.flow_labels = {}
        for label, key in (("機器", "name"), ("バインドチャンネル", "channel"), ("生電圧", "voltage"),
                           ("電圧範囲", "voltage_range"), ("流量範囲", "flow_range"), ("換算流量", "value"),
                           ("単位", "unit"), ("更新時刻", "updated"), ("有効性", "valid"),
                           ("データ出所", "source")):
            self.flow_labels[key] = QLabel("—")
            form.addRow(label, self.flow_labels[key])
        layout.addLayout(form)
        row = QHBoxLayout()
        self.flow_input = QDoubleSpinBox()
        self.flow_input.setRange(0.0, 10.0)
        self.flow_input.setDecimals(2)
        self.flow_input.setSingleStep(0.1)
        self.flow_input.setSuffix(" V")
        self.flow_apply = QPushButton("模擬電圧を適用")
        self.flow_clear = QPushButton("電圧をクリア")
        row.addWidget(QLabel("模擬電圧"))
        row.addWidget(self.flow_input)
        row.addWidget(self.flow_apply)
        row.addWidget(self.flow_clear)
        layout.addLayout(row)
        self.flow_message = QLabel()
        self.flow_message.setWordWrap(True)
        layout.addWidget(self.flow_message)
        note = QLabel("Micro Motion 1700 は Logger のアナログチャンネル経由です。"
                      "未設定・無効時は換算流量を表示しません。シミュレーション値は明示されます。")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        self.flow_apply.clicked.connect(self.apply_flow_voltage)
        self.flow_clear.clicked.connect(lambda: self.service.set_flow_voltage(None))
        return page

    def apply_flow_voltage(self):
        try:
            self.service.set_flow_voltage(self.flow_input.value())
            self.flow_message.setText(f"模擬電圧 {self.flow_input.value():.2f} V を適用しました。")
        except (ValueError, TypeError) as exc:
            self.flow_message.setText(f"電圧を適用できません: {exc}")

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

    @staticmethod
    def _request(label, accepted):
        if not accepted:
            label.setText("要求を送信できませんでした（キュー満杯またはサービス終了）。")

    def _show_rejection(self, kind, label):
        rejection = self.service.last_rejection(kind)
        if rejection and rejection != self._seen_rejection.get(kind):
            self._seen_rejection[kind] = rejection
            label.setText(f"要求拒否: {rejection[1]}")

    # -- records -------------------------------------------------------
    def _sessions(self, kind):
        root = Path(self.service.root, "bench")
        records = []
        for path in sorted(root.glob("*/session.json")) if root.is_dir() else []:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if data.get("device") == kind.value:
                records.append((path.parent, data))
        return records

    def refresh_sessions(self, kind, page):
        combo = page.w["sessions"]
        combo.clear()
        for directory, data in reversed(self._sessions(kind)):
            combo.addItem(f"{data.get('started_at', '')[:19]} · {data.get('session_id')}", str(directory))
        if combo.count() == 0:
            combo.addItem("履歴なし", "")

    def start_record(self, kind, page):
        formula, rpm_range = self.service.airflow_provider(kind)
        parameters = {"airflow_formula": getattr(formula, "expression", None),
                      "airflow_range": list(rpm_range) if rpm_range else None,
                      "read_period_s": page.w["period"].value(),
                      "continuous": False}
        submitted = self.service.start_record(kind, note=page.w["note"].text().strip(), parameters=parameters)
        page.w["message"].setText("記録開始要求を送信しました。" if submitted else "記録開始要求を送れませんでした。")

    def export_record(self, kind, page, extension):
        combo = page.w["sessions"]
        directory = Path(combo.currentData()) if combo.currentData() else None
        if directory is None or not (directory / "session.json").is_file():
            page.w["message"].setText("書き出せる記録を選択してください。")
            return
        try:
            data = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            page.w["message"].setText(f"記録を読めません: {exc}")
            return
        if data.get("device") != kind.value:
            page.w["message"].setText("別デバイスの記録は書き出せません。")
            return
        source = directory / ("samples.csv" if extension == "csv" else "comm.log")
        if not source.is_file():
            page.w["message"].setText(f"{source.name} がありません。")
            return
        answer = QMessageBox.question(
            self, "記録の書き出し",
            f"機器: {data.get('device_name')} / {data.get('model')}\n"
            f"Session: {data.get('session_id')}\n開始: {data.get('started_at')}\n"
            f"ファイル: {source.name}\n\n書き出しますか？")
        if answer != QMessageBox.StandardButton.Yes:
            return
        target, _ = QFileDialog.getSaveFileName(
            self, "記録の書き出し", str(Path.home() / f"{data.get('session_id')}-{source.name}"),
            "CSV (*.csv);;ログ (*.log);;すべて (*)")
        if not target:
            return
        try:
            shutil.copyfile(source, target)
        except OSError as exc:
            page.w["message"].setText(f"書き出し失敗: {exc}")
            return
        page.w["message"].setText(f"書き出しました: {target}")

    # -- navigation/polling --------------------------------------------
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
            self.refresh_sessions(kind, self.fan_pages[kind])
        elif kind == DeviceKind.PBOARD:
            self.pages.setCurrentWidget(self.pboard_page)
        elif kind == DeviceKind.FLOW:
            self.pages.setCurrentWidget(self.flow_page)
            self.trend.set_channels(("flow:voltage", "flow:value"))
            self.open_logger_button.setEnabled(False)
            self.open_connections_button.setEnabled(self.open_connections is not None)
        else:
            device = ALL_DEVICES[kind]
            detail = {
                DeviceKind.LOGGER: "既存の Logger デバッグ（接続確認・チャンネル読取・生応答）を再利用します。",
                DeviceKind.METER: "既存の Modbus FC04 更新カウンタ読み取り診断のみ。連続電力取得は未確認です。"
                                  "画面の測定値は GUI 検証用シミュレーションです。",
                DeviceKind.COMPRESSOR: "読み取り専用予約。実機制御は禁止されています。",
                DeviceKind.EEV: "読み取り専用予約。実機制御は禁止されています。",
                DeviceKind.VALVE: "読み取り専用予約。実機制御は禁止されています。",
                DeviceKind.RELAY: "読み取り専用予約。実機制御は禁止されています。",
            }.get(kind, device.note)
            self.static_text.setText(
                f"{device.name} / {device.model}\n通信方式: {device.transport}\n"
                f"プロトコル: {device.capability.protocol or '—'}\n{detail}\n"
                "この画面では既存の診断機能を再利用し、実機制御は行いません。")
            self.open_logger_button.setEnabled(kind == DeviceKind.LOGGER and self.open_logger is not None)
            self.open_connections_button.setEnabled(self.open_connections is not None)
            self.pages.setCurrentWidget(self.static_page)
            self._fill_log(kind, self.service.snapshot()[1])

    def refresh(self):
        snapshots, logs = self.service.snapshot()
        item = self.devices.currentItem()
        if item is None:
            return
        kind = self._kind_of(item)
        if kind in self.fan_pages:
            self.refresh_fan(kind, snapshots, logs)
            self._show_rejection(kind, self.fan_pages[kind].w["message"])
        elif kind == DeviceKind.PBOARD:
            device = snapshots.get(DeviceKind.PBOARD)
            self._show_rejection(kind, self.pboard_port_label)
            self.pboard_state.setText(STATE_TEXT.get(device.state, "未接続") if device else "未接続")
            blocked = bool(self.service._blocked_reason)
            self.pboard_connect.setEnabled(not blocked and not (device and device.connected))
            self.pboard_disconnect.setEnabled(bool(device and device.connected))
            self.pboard_send.setEnabled(not blocked and bool(device and device.connected))
            self._fill_log(kind, logs)
        elif kind == DeviceKind.FLOW:
            self.refresh_flow(snapshots.get(DeviceKind.FLOW))
            self._fill_log(kind, logs)
        elif kind == DeviceKind.METER:
            self.refresh_meter(snapshots.get(DeviceKind.METER))
        elif kind == DeviceKind.LOGGER:
            self.refresh_logger(snapshots.get(DeviceKind.LOGGER))
        else:
            self._fill_log(kind, logs)
        self._localize()

    def refresh_fan(self, kind, snapshots, logs):
        page = self.fan_pages[kind]
        w = page.w
        device = snapshots.get(kind)
        fan = device.fan if device else None
        w["state"].setText(STATE_TEXT.get(device.state, device.state.value) if device else "未接続")
        w["identified"].setText("識別済み" if device and device.identified else "未識別")
        w["run_requested"].setText("あり" if fan and fan.run_requested else "停止")
        w["last_success"].setText(fan.last_success_at.astimezone().strftime("%H:%M:%S")
                                  if fan and fan.last_success_at else "—")
        w["refreshed"].setText(fan.refreshed_at.astimezone().strftime("%H:%M:%S")
                               if fan and fan.refreshed_at else "—")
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
        w["reads"].setText(f"成功 {device.reads if device else 0}")
        w["interval"].setText(f"実周期 {device.read_interval_s:.2f}s" if device and device.read_interval_s else "実周期 —")
        w["last_valid"].setText(f"最終有効 {device.last_valid_at.astimezone().strftime('%H:%M:%S')}"
                                if device and device.last_valid_at else "最終有効 —")
        w["continuous"].setText(f"連続読取中 ({device.read_period_s:g}s)" if device and device.continuous
                                else "連続停止")
        connected = bool(device and device.connected)
        blocked = bool(self.service._blocked_reason)
        w["connect"].setEnabled(not connected and not blocked)
        w["disconnect"].setEnabled(connected)
        for key in ("read", "apply", "start", "record_start", "continuous_start"):
            w[key].setEnabled(connected and not blocked)
        w["stop"].setEnabled(connected)
        w["continuous_stop"].setEnabled(connected)
        w["record_stop"].setEnabled(True)
        w["disabled_reason"].setText(self.service._blocked_reason)
        status = self.service.record_status()
        if status["state"] == "failed":
            w["session"].setText(f"記録失敗: {status['error']}")
        elif status["state"] in ("recording", "starting", "stopping"):
            w["session"].setText(f"{status['state']}: {status['session_id']} / {status['device']}")
        elif status["last_session"]:
            w["session"].setText(f"停止済み: {status['last_session']}")
        else:
            w["session"].setText("—")
        if status["last_session"] and status["last_session"] != getattr(self, "_last_record_session", None):
            self._last_record_session = status["last_session"]
            self.refresh_sessions(kind, page)
        self._feed_trend(kind, fan)
        self.trend.draw()
        self._fill_log(kind, logs)

    def refresh_flow(self, device):
        serial = device.serial if device else {}
        labels = self.flow_labels
        labels["name"].setText("Micro Motion 1700 / Logger アナログ")
        labels["channel"].setText(str(serial.get("channel") or "未設定"))
        labels["voltage"].setText(f"{serial['voltage']:.2f} V" if serial.get("voltage") is not None else "未取得")
        labels["voltage_range"].setText(
            f"{serial.get('low_v', '—')}–{serial.get('high_v', '—')} V" if serial.get("low_v") is not None else "未設定")
        labels["flow_range"].setText(
            f"{serial.get('low_flow', '—')}–{serial.get('high_flow', '—')}" if serial.get("low_flow") is not None else "未設定")
        labels["value"].setText(f"{serial['value']:.2f}" if serial.get("value") is not None else "未取得")
        labels["unit"].setText(str(serial.get("unit") or "—"))
        labels["updated"].setText(serial["updated"].astimezone().strftime("%H:%M:%S")
                                  if serial.get("updated") else "—")
        labels["valid"].setText("有効" if serial.get("valid") else ("無効: " + str(serial.get("reason")) if serial.get("reason") else "無効"))
        labels["source"].setText(str(serial.get("source") or "SIMULATED"))
        if serial.get("voltage") is not None:
            self.trend.buffer.append("flow:voltage", datetime.now(UTC).timestamp(), float(serial["voltage"]))
        if serial.get("value") is not None:
            self.trend.buffer.append("flow:value", datetime.now(UTC).timestamp(), float(serial["value"]))
        self.trend.draw()

    def refresh_meter(self, device):
        serial = device.serial if device else {}
        self.static_text.setText(
            "YOKOGAWA WT1806R\n" + self.tr_key("既存の Modbus FC04 更新カウンタ読み取りのみ実装済み。") + "\n"
            + self.tr_key("模擬測定値") + f": {serial.get('voltage')} V / {serial.get('current')} A / "
            f"{serial.get('power')} W\n" + self.tr_key("出所") + ": SIMULATED（GUI 検証用）\n"
            + self.tr_key("連続電力取得は正式プロトコル未確認のため未接続です。"))

    def refresh_logger(self, device):
        serial = device.serial if device else {}
        connected = self.tr_key("接続") if serial.get("connected") else self.tr_key("未接続")
        self.static_text.setText(
            "HIOKI LR8450\n" + self.tr_key("既存 Logger デバッグ/取得を再利用します。") + "\n"
            + self.tr_key("接続状態") + f": {connected}\n"
            + self.tr_key("チャンネル数") + f": {serial.get('channels') or self.tr_key('未取得')}\n"
            + self.tr_key("最近の有効データ") + f": {serial.get('last_valid') or self.tr_key('未取得')}\n"
            + self.tr_key("最新エラー") + f": {serial.get('error') or self.tr_key('未取得')}")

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

    # -- localization --------------------------------------------------
    def _localize(self):
        if getattr(self, "_localizing", False):
            return
        self._localizing = True
        try:
            from PySide6.QtWidgets import QComboBox, QLabel, QPushButton

            for widget in self.findChildren(QLabel):
                text = widget.text()
                if text:
                    widget.setText(self.tr_key(text))
            for widget in self.findChildren(QPushButton):
                text = widget.text()
                if text:
                    widget.setText(self.tr_key(text))
            for combo in self.findChildren(QComboBox):
                for index in range(combo.count()):
                    text = combo.itemText(index)
                    if text:
                        combo.setItemText(index, self.tr_key(text))
        finally:
            self._localizing = False

    # -- lifecycle -----------------------------------------------------
    def scan_serial_ports(self):
        try:
            ports = serial_ports()
        except (OSError, ImportError) as exc:
            self.pboard_port_label.setText(f"ポート取得失敗: {exc}")
            return
        self.pboard_port_label.setText(
            "検出ポート: " + (", ".join(f"{item.device} ({item.description})" for item in ports)
                              if ports else "なし"))

    def _shutdown(self):
        if self._closed:
            return True
        try:
            self.service.close()
        except TimeoutError:
            QMessageBox.warning(self, "終了待ち", "サービス終了処理中です。再度閉じてください。")
            return False
        self._closed = True
        self.timer.stop()
        status = self.service.record_status()
        if status["state"] == "failed":
            QMessageBox.warning(self, "記録失敗", status["error"])
        return True

    def reject(self):
        if self._shutdown():
            super().reject()

    def closeEvent(self, event):  # noqa: N802 - Qt API
        if self._shutdown():
            super().closeEvent(event)
        else:
            event.ignore()
