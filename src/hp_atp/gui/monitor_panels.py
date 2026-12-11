"""Compact label/value grids for control, protection and stability monitoring."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QSizePolicy, QVBoxLayout

from hp_atp.gui.components import SectionHeader


class ElidedLabel(QLabel):
    """Allow long captions to shrink inside narrow monitor panes."""

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setWidth(0)
        return hint


class MonitorGrid(QFrame):
    """Dense two-column status readout that updates without rebuilding widgets."""

    def __init__(self, tr, title, rows, parent=None):
        super().__init__(parent)
        self.setObjectName("monitorPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 2, 5, 3)
        layout.setSpacing(2)
        if title:
            layout.addWidget(SectionHeader(tr(title)))
        grid = QGridLayout()
        grid.setContentsMargins(2, 0, 2, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(1)
        grid.setColumnStretch(1, 1)
        self.labels, self.values = {}, {}
        for row, (key, label) in enumerate(rows):
            caption = ElidedLabel(tr(label))
            caption.setObjectName("caption")
            caption.setWordWrap(False)
            caption.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            value = QLabel("—")
            value.setObjectName("monitorGridValue")
            value.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            grid.addWidget(caption, row, 0)
            grid.addWidget(value, row, 1)
            self.labels[key], self.values[key] = caption, value
        layout.addLayout(grid)
        layout.addStretch(1)

    def set(self, key, text, tone="neutral", tooltip=None):
        value = self.values.get(key)
        if value is None:
            return
        text = str(text)
        if value.text() != text:
            value.setText(text)
        tone = tone if tone in ("neutral", "success", "warning", "danger", "primary") else "neutral"
        if value.property("tone") != tone:
            value.setProperty("tone", tone)
            value.style().unpolish(value)
            value.style().polish(value)
        if tooltip is not None and value.toolTip() != tooltip:
            value.setToolTip(tooltip)

    def set_label_unit(self, key, unit):
        label = self.labels.get(key)
        if label is not None and unit:
            base = label.text().split(" (")[0]
            text = f"{base} ({unit})"
            if label.text() != text:
                label.setText(text)
