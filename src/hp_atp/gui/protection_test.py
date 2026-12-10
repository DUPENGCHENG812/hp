"""Test inputs and simulated protection transitions for the active circuit."""

from math import isfinite

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)


class ProtectionTestDialog(QDialog):
    def __init__(self, tr, test, nodes, readings, parent):
        super().__init__(parent)
        self.tr, self.test, self.nodes = tr, test, nodes
        self.setWindowTitle(tr("test_mode"))
        self.resize(920, 640)
        layout = QVBoxLayout(self)
        banner = QLabel(tr("test_mode_notice"))
        banner.setWordWrap(True)
        layout.addWidget(banner)
        self.inputs = QTableWidget(len(nodes), 5)
        self.inputs.setHorizontalHeaderLabels([tr(key) for key in ("channel", "MEASURED", "test_input_edit", "unit", "TEST_INPUT")])
        for row, (node, name) in enumerate(nodes):
            self.put(self.inputs, row, 0, name)
            self.put(self.inputs, row, 1, "—")
            self.inputs.setItem(row, 2, QTableWidgetItem())
            self.put(self.inputs, row, 3, readings.sensor_unit(node))
            self.put(self.inputs, row, 4, "—")
        self.inputs.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.inputs.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.inputs, 1)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        for key, callback in (("test_apply", self.apply), ("test_restore_selected", self.restore_selected),
                              ("test_restore_all", self.restore_all), ("test_exit", self.accept)):
            button = QPushButton(tr(key))
            button.clicked.connect(callback)
            buttons.addWidget(button)
        self.link = QCheckBox(tr("test_link_fault"))
        self.link.toggled.connect(self.set_link)
        layout.addWidget(self.link)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        auto_row = QHBoxLayout()
        layout.addLayout(auto_row)
        self.sh_value = QLineEdit()
        self.sh_value.setPlaceholderText("SH (K) テスト入力 / 空欄: 演算値")
        auto_row.addWidget(self.sh_value)
        start = QPushButton("自動制御テスト開始")
        stop = QPushButton("自動制御テスト終了")
        auto_row.addWidget(start)
        auto_row.addWidget(stop)
        self.auto_live = QLabel()
        self.auto_live.setWordWrap(True)
        layout.addWidget(self.auto_live)

        def start_test():
            try:
                parent.start_test_automatic()
            except ValueError as exc:
                self.message.setText(str(exc))

        def clear_test():
            if parent.engine:
                try:
                    parent.engine.invoke("test_input", "stop_control")
                except ValueError as exc:
                    self.message.setText(str(exc))
                return
            controller = parent.test_automatic
            if controller and controller.state not in ("Standby", "Fault"):
                controller.stop()
                return
            if test.active or parent.monitor_alarms or parent.control_status.get("protection") in ("stop", "limit"):
                self.message.setText("保護条件が解除されていません。")
                return
            parent.test_automatic = None
            self.auto_live.clear()

        start.clicked.connect(start_test)
        stop.clicked.connect(clear_test)
        self.results = QTableWidget(len(test.conditions()), 6)
        self.results.setHorizontalHeaderLabels([tr(key) for key in (
            "alarm", "test_condition", "status", "updated_at", "logger_command", "test_result",
        )])
        self.results.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.results.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.results, 1)
        self.events = QLabel()
        self.events.setWordWrap(True)
        layout.addWidget(self.events)

    @staticmethod
    def put(table, row, column, text):
        item = table.item(row, column)
        if item is None:
            item = QTableWidgetItem()
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            table.setItem(row, column, item)
        if item.text() != text:
            item.setText(text)
            item.setToolTip(text)

    def set_link(self, checked):
        self.test.link_fault = checked

    def apply(self):
        pending = {}
        try:
            for row, (node, _) in enumerate(self.nodes):
                text = self.inputs.item(row, 2).text().strip()
                if not text:
                    continue
                if not self.inputs.item(row, 3).text():
                    raise ValueError("unit")
                value = None if text.lower() == "err" else float(text)
                if value is not None and not isfinite(value):
                    raise ValueError("number")
                pending[node.id] = value
        except ValueError:
            self.message.setText(self.tr("test_number_required"))
            return
        for node_id in self.test.inputs.keys() - pending.keys():
            self.test.restore(node_id)
        for node_id, value in pending.items():
            if node_id not in self.test.inputs or self.test.inputs[node_id][0] != value:
                self.test.set_input(node_id, value)
        self.message.clear()

    def restore_selected(self):
        for row in {index.row() for index in self.inputs.selectedIndexes()}:
            self.test.restore(self.nodes[row][0].id)
            self.inputs.item(row, 2).setText("")

    def restore_all(self):
        self.test.restore()
        self.link.setChecked(False)
        for row in range(len(self.nodes)):
            self.inputs.item(row, 2).setText("")

    def update_snapshot(self, actual):
        for row, (node, _) in enumerate(self.nodes):
            reading = actual.get(node.id)
            self.put(self.inputs, row, 1, f"{reading.value_si:.8g}" if reading and reading.valid else "—")
            applied = self.test.inputs.get(node.id)
            value = "—" if applied is None else ("ERR" if applied[0] is None else f"{applied[0]:.8g}")
            self.put(self.inputs, row, 4, value)
        for row, (alarm, condition) in enumerate(self.test.conditions().items()):
            last = next((event for event in reversed(self.test.events)
                         if event["protection"] == alarm and event["triggered"]), None)
            active = alarm in self.test.active
            for column, text in enumerate((
                self.tr("protection_" + alarm), self.tr(condition), self.tr("test_triggered" if active else "test_cleared"),
                last["timestamp"] if last else "—", self.tr("test_stop_command"), self.tr(last["result"]) if last else "—",
            )):
                self.put(self.results, row, column, text)
        self.events.setText("\n".join(
            f"{event['timestamp']}  {(event['protection'][8:] if event['protection'].startswith('monitor:') else self.tr('protection_' + event['protection']))}  "
            f"{self.tr('test_triggered' if event['triggered'] else 'test_cleared')}"
            for event in list(self.test.events)[-3:]
        ))
        if self.test.error:
            self.message.setText(self.test.error)
