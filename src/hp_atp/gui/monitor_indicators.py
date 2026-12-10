"""Content-sized indicator strip and an ordered, unlimited indicator editor."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)


class IndicatorStrip(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setObjectName("indicatorStrip")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.content = QWidget()
        self.row = QHBoxLayout(self.content)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(3)
        self.setWidget(self.content)
        self.horizontalScrollBar().rangeChanged.connect(self.resize_strip)
        self.resize_strip()

    def rebuild(self, count):
        while self.row.count():
            item = self.row.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        cells = []
        for _ in range(count):
            panel = QFrame()
            panel.setObjectName("monitorIndicator")
            panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
            layout = QVBoxLayout(panel)
            layout.setContentsMargins(5, 0, 5, 1)
            layout.setSpacing(0)
            name, value, unit = QLabel(), QLabel("—"), QLabel()
            name.setObjectName("indicatorName")
            value.setObjectName("indicatorValue")
            unit.setObjectName("indicatorUnit")
            for label in (name, value, unit):
                label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(name)
            values = QHBoxLayout()
            values.setSpacing(2)
            values.addWidget(value)
            values.addWidget(unit, alignment=Qt.AlignmentFlag.AlignBaseline)
            values.addStretch()
            layout.addLayout(values)
            self.row.addWidget(panel)
            cells.append((name, value, unit))
        self.row.addStretch()
        self.setVisible(bool(count))
        QTimer.singleShot(0, self.resize_strip)
        return cells

    def resize_strip(self, *_):
        bar = self.horizontalScrollBar()
        height = self.row.sizeHint().height() + (bar.sizeHint().height() if bar.maximum() else 0)
        if self.height() != height:
            self.setFixedHeight(height)

    def wheelEvent(self, event):
        bar = self.horizontalScrollBar()
        if bar.maximum() and event.angleDelta().y() and not event.angleDelta().x():
            bar.setValue(bar.value() - event.angleDelta().y() // 2)
            event.accept()
        else:
            super().wheelEvent(event)


class IndicatorDialog(QDialog):
    def __init__(self, tr, indicators, names, unit_options, parent):
        super().__init__(parent)
        self.tr, self.names, self.unit_options = tr, names, unit_options
        self.setWindowTitle(tr("monitor_indicators"))
        self.resize(545, 390)
        layout = QVBoxLayout(self)
        self.items = QListWidget()
        self.items.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        layout.addWidget(self.items)
        editor = QHBoxLayout()
        self.quantity, self.units = QComboBox(), QComboBox()
        self.quantity.setAccessibleName(tr("measure"))
        self.units.setAccessibleName(tr("unit"))
        available = dict(names)
        for key, _ in indicators:
            available.setdefault(key, tr(key.split(":")[-1]))
        for key, name in available.items():
            self.quantity.addItem(name, key)
        editor.addWidget(self.quantity, 1)
        editor.addWidget(self.units)
        layout.addLayout(editor)
        actions = QHBoxLayout()
        for text, label, callback in (
            (tr("monitor_add_indicator"), tr("monitor_add_indicator"), self.add_current),
            (tr("apply"), tr("apply"), self.update_current),
            (tr("monitor_remove_indicator"), tr("monitor_remove_indicator"), self.remove_current),
            ("↑", tr("monitor_move_up"), lambda: self.move_current(-1)),
            ("↓", tr("monitor_move_down"), lambda: self.move_current(1)),
        ):
            button = QPushButton(text, clicked=callback)
            button.setToolTip(label)
            button.setAccessibleName(label)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for key, unit in indicators:
            self.insert(key, unit)
        self.items.currentItemChanged.connect(self.select_item)
        self.quantity.currentIndexChanged.connect(self.change_quantity)
        self.items.setCurrentRow(0)
        if not self.items.count():
            self.refresh_units(self.quantity.currentData())

    def insert(self, key, unit):
        item = QListWidgetItem()
        self.write_item(item, key, unit)
        self.items.addItem(item)
        return item

    def write_item(self, item, key, unit):
        name = self.names.get(key, self.tr(key.split(":")[-1]))
        item.setText(f"{name} · {unit}" if unit else name)
        item.setData(Qt.ItemDataRole.UserRole, (key, unit))

    def refresh_units(self, key, preferred=""):
        blocked = self.units.blockSignals(True)
        self.units.clear()
        for unit in dict.fromkeys((*self.unit_options(key), preferred)):
            self.units.addItem(unit or self.tr("monitor_precision_default"), unit)
        self.units.setCurrentIndex(self.units.findData(preferred))
        self.units.blockSignals(blocked)

    def select_item(self, item, _previous):
        if item is not None:
            key, unit = item.data(Qt.ItemDataRole.UserRole)
            blocked = self.quantity.blockSignals(True)
            self.quantity.setCurrentIndex(self.quantity.findData(key))
            self.quantity.blockSignals(blocked)
            self.refresh_units(key, unit)

    def change_quantity(self, *_):
        self.refresh_units(self.quantity.currentData())

    def update_current(self):
        if self.items.currentItem() is not None and (key := self.quantity.currentData()):
            self.write_item(self.items.currentItem(), key, self.units.currentData() or "")

    def add_current(self):
        if key := self.quantity.currentData():
            self.items.setCurrentItem(self.insert(key, self.units.currentData() or ""))

    def remove_current(self):
        if self.items.currentRow() >= 0:
            self.items.takeItem(self.items.currentRow())

    def move_current(self, direction):
        row = self.items.currentRow()
        if row >= 0 and 0 <= row + direction < self.items.count():
            item = self.items.takeItem(row)
            self.items.insertItem(row + direction, item)
            self.items.setCurrentItem(item)

    def indicators(self):
        return tuple(tuple(self.items.item(row).data(Qt.ItemDataRole.UserRole))
                     for row in range(self.items.count()))
