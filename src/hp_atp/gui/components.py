"""Shared HMI widgets and linear Qt icons."""

from functools import lru_cache

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidgetItem, QPushButton, QToolButton, QVBoxLayout,
)

from hp_atp.gui import theme


GLYPHS = {
    "home": '<path d="M3 10l9-7 9 7v10H3z M9 20v-6h6v6"/>',
    "dashboard": '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4M5 11h4l2-3 3 6 2-3h3"/>',
    "manual": '<path d="M5 4v16m7-16v16m7-16v16"/><circle cx="5" cy="8" r="2" fill="white"/><circle cx="12" cy="15" r="2" fill="white"/><circle cx="19" cy="9" r="2" fill="white"/>',
    "trend": '<path d="M4 4v16h17M7 15l4-5 4 3 5-7"/>',
    "thermo": '<path d="M10 14V5a2 2 0 0 1 4 0v9a4 4 0 1 1-4 0zm2-5v8"/>',
    "experiment": '<rect x="4" y="5" width="16" height="16" rx="2"/><path d="M8 3v5m8-5v5M4 10h16m-12 5h3m2 0h3"/>',
    "settings": '<path d="M4 7h16M4 12h16M4 17h16m-4-2v4m-8-9v4m7-9v4"/>',
    "logs": '<path d="M6 3h8l4 4v14H6z m8 0v4h4M9 11h6m-6 4h6m-6 3h4"/>',
    "collapse": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M8 4v16m8-11-3 3 3 3"/>',
    "expand": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M8 4v16m5-11 3 3-3 3"/>',
    "status": '<path d="M2 12h5l3-6 4 12 3-6h5"/>',
    "connection": '<path d="M6 8l6 6m-8-1 4-4m2 6 4-4m-1 4-5 5m4-14 2-2a4 4 0 0 1 6 6l-2 2"/>',
    "record": '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="12" cy="12" r="3"/>',
    "alarm": '<path d="M12 3l10 17H2z m0 6v4m0 3h.1"/>',
    "elapsed": '<circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/>',
    "back": '<path d="m10 6-6 6 6 6M4 12h16"/>',
    "forward": '<path d="m14 6 6 6-6 6M4 12h16"/>',
    "pan": '<path d="M12 3v18M3 12h18M9 6l3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3m12-6 3 3-3 3"/>',
    "zoom": '<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 5 5"/>',
    "subplots": '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M12 4v16M4 12h16"/>',
    "save": '<path d="M5 3h12l4 4v14H3V3zm2 0v6h9V3M7 21v-7h10v7"/>',
}


@lru_cache(maxsize=48)
def line_icon(key: str, color: str = theme.MUTED, *, disabled: bool = False) -> QIcon:
    icon = QIcon()
    colors = {QIcon.Mode.Normal: color}
    if disabled:
        colors[QIcon.Mode.Disabled] = theme.DISABLED
    for mode, ink in colors.items():
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
            f'stroke="{ink}" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">'
            f'{GLYPHS[key]}</svg>'
        )
        renderer = QSvgRenderer(svg.encode())
        for scale in (1, 2, 3):
            pixmap = QPixmap(20 * scale, 20 * scale)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            renderer.render(painter, QRectF(0, 0, pixmap.width(), pixmap.height()))
            painter.end()
            pixmap.setDevicePixelRatio(scale)
            icon.addPixmap(pixmap, mode)
    return icon


class SectionHeader(QLabel):
    def __init__(self, text: str, *, page: bool = False) -> None:
        super().__init__(text)
        self.setObjectName("heading" if page else "section")


class NavigationItem(QListWidgetItem):
    def __init__(self, key: str, label: str) -> None:
        super().__init__(line_icon(key), label)
        self.key, self.label = key, label
        self.setToolTip(label)
        self.setSizeHint(QSize(0, 43))

    def update_appearance(self, *, compact: bool, selected: bool) -> None:
        self.setText("" if compact else self.label)
        self.setIcon(line_icon(self.key, theme.PRIMARY if selected else theme.MUTED))


class StatusBadge(QLabel):
    def __init__(self, label: str = "", *, compact=False) -> None:
        super().__init__()
        self.label, self.compact = label, compact
        self.value, self.tone = "", ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)

    def update_value(self, value: str, tone: str = "neutral") -> None:
        if (value, tone) == (self.value, self.tone):
            return
        self.setText(f"{self.label}  {value}" if self.label else value)
        self.setToolTip(self.text())
        if tone != self.tone:
            ink, background = theme.TONES[tone]
            padding = "2px 5px" if self.compact else "4px 7px"
            self.setStyleSheet(
                f"color: {ink}; background: {background}; border-radius: 3px; padding: {padding}; font-weight: 600;"
            )
        self.value, self.tone = value, tone


class AlarmIndicator(StatusBadge):
    def update_value(self, value: str, tone: str = "neutral") -> None:
        super().update_value(value, tone)
        self.setAccessibleName(self.text())


class StatusCard(QFrame):
    def __init__(self, label: str, icon: str, *, action=None, action_label: str = "",
                 has_secondary: bool = False) -> None:
        super().__init__()
        self.setObjectName("card")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 7, 8, 7)
        layout.setSpacing(7)
        primary = QVBoxLayout()
        primary.setSpacing(5)
        layout.addLayout(primary, 0 if has_secondary else 1)
        row = QHBoxLayout()
        if action is None:
            glyph = QLabel()
            glyph.setPixmap(line_icon(icon).pixmap(16, 16))
            row.addWidget(glyph)
            caption = QLabel(label)
            caption.setObjectName("statusCaption")
            row.addWidget(caption, 1)
        else:
            button = QToolButton()
            button.setObjectName("statusCardAction")
            button.setText(label)
            button.setIcon(line_icon(icon, theme.PRIMARY))
            button.setIconSize(QSize(16, 16))
            button.setToolTip(action_label)
            button.setAccessibleName(action_label)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.clicked.connect(action)
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            row.addStretch()
        primary.addLayout(row)
        self.badge = StatusBadge()
        self.badge.setObjectName("statusValue")
        self.badge.setWordWrap(False)
        primary.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignLeft)
        primary.addStretch()
        self.secondary = QVBoxLayout()
        self.secondary.setSpacing(5)
        if has_secondary:
            layout.addLayout(self.secondary, 1)


def change_display(rate: float | None) -> tuple[str, str]:
    if rate is None:
        return "—", theme.MUTED
    arrow = "↑" if rate > 0 else ("↓" if rate < 0 else "→")
    color = theme.SUCCESS if rate > 0 else (theme.WARNING if rate < 0 else theme.MUTED)
    return f"{arrow} {rate:+.2f}%", color


class MetricCard(QFrame):
    def __init__(self, label: str, kind: str) -> None:
        super().__init__()
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(4)
        caption = QLabel(label)
        caption.setObjectName("caption")
        caption.setWordWrap(True)
        label_row = QHBoxLayout()
        label_row.setSpacing(4)
        label_row.addWidget(caption, 1)
        category = QLabel(kind)
        category.setObjectName("caption")
        label_row.addWidget(category, 0, Qt.AlignmentFlag.AlignTop)
        self.setToolTip(f"{kind} · {label}")
        layout.addLayout(label_row)
        row = QHBoxLayout()
        self.value = QLabel("N/A")
        self.value.setObjectName("metric")
        self.value.setStyleSheet(f"color: {theme.MUTED}")
        self.unit = QLabel()
        self.unit.setObjectName("unit")
        row.addWidget(self.value)
        row.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        self.change = QLabel()
        self.change.hide()
        row.addWidget(self.change)
        layout.addLayout(row)

    def update_change(self, rate) -> None:
        self.change.show()
        text, color = change_display(rate)
        if self.change.text() != text:
            self.change.setText(text)
            self.change.setStyleSheet(f"color: {color}")

    def update_value(self, display: str, unit: str, reason: str) -> None:
        if (display == "N/A") != (self.value.text() == "N/A"):
            self.value.setStyleSheet(f"color: {theme.MUTED}" if display == "N/A" else "")
        self.value.setText(display)
        self.unit.setText(unit)
        self.value.setToolTip(reason)


class ControlButton(QPushButton):
    def __init__(self, key: str, label: str) -> None:
        super().__init__(label)
        self.setObjectName(key)


def configure_table(table) -> None:
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.verticalHeader().setDefaultSectionSize(theme.TABLE_ROW_HEIGHT)
    table.verticalHeader().hide()
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
