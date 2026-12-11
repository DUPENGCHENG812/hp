"""Shared visual tokens for the desktop interface and plots."""

from PySide6.QtGui import QColor, QFont, QPalette

BACKGROUND = "#F5F7FA"
SURFACE = "#FFFFFF"
PRIMARY = "#2563EB"
PRIMARY_LIGHT = "#EFF6FF"
TEXT = "#172033"
MUTED = "#64748B"
BORDER = "#E2E8F0"
SUCCESS = "#16A34A"
WARNING = "#D97706"
DANGER = "#DC2626"
DISABLED = "#94A3B8"
SIMULATION = "#6D28D9"
ALTERNATE = "#F8FAFC"
SUCCESS_LIGHT = "#F0FDF4"
WARNING_LIGHT = "#FFFBEB"
DANGER_LIGHT = "#FEF2F2"
SIMULATION_LIGHT = "#F5F3FF"

PAGE_MARGIN = 22
GAP = 12
PADDING = 14
RADIUS = 7
BUTTON_HEIGHT = 32
TABLE_ROW_HEIGHT = 34

CURVES = (PRIMARY, "#087F8C", SIMULATION, "#A05A2C", "#A23B72", "#346846", "#5368A4", "#596273")
TONES = {
    "neutral": (MUTED, BACKGROUND),
    "success": (SUCCESS, SUCCESS_LIGHT),
    "warning": (WARNING, WARNING_LIGHT),
    "danger": (DANGER, DANGER_LIGHT),
    "simulation": (SIMULATION, SIMULATION_LIGHT),
    "primary": (PRIMARY, PRIMARY_LIGHT),
    "pending": (MUTED, BACKGROUND),
}


def light_palette() -> QPalette:
    palette = QPalette()
    colors = {
        QPalette.ColorRole.Window: BACKGROUND,
        QPalette.ColorRole.Base: SURFACE,
        QPalette.ColorRole.AlternateBase: ALTERNATE,
        QPalette.ColorRole.Button: SURFACE,
        QPalette.ColorRole.WindowText: TEXT,
        QPalette.ColorRole.Text: TEXT,
        QPalette.ColorRole.ButtonText: TEXT,
        QPalette.ColorRole.PlaceholderText: MUTED,
        QPalette.ColorRole.Highlight: PRIMARY_LIGHT,
        QPalette.ColorRole.HighlightedText: TEXT,
        QPalette.ColorRole.ToolTipBase: SURFACE,
        QPalette.ColorRole.ToolTipText: TEXT,
        QPalette.ColorRole.Link: PRIMARY,
    }
    for role, color in colors.items():
        palette.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(MUTED))
    return palette


def number_font() -> QFont:
    font = QFont("Consolas")
    font.setPixelSize(13)
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


def stylesheet(language: str) -> str:
    family = '"Microsoft YaHei UI", "Segoe UI"' if language == "zh" else '"Segoe UI", "Yu Gothic UI"'
    return f"""
        QWidget {{ color: {TEXT}; font-family: {family}; font-size: 13px; }}
        QMainWindow, QDialog, QWidget#workspace, QScrollArea > QWidget > QWidget
            {{ background: {BACKGROUND}; }}
        QFrame#topbar, QFrame#sidebar, QFrame#footer {{ background: {SURFACE}; }}
        QFrame#topbar {{ border-bottom: 1px solid {BORDER}; }}
        QFrame#sidebar {{ border-right: 1px solid {BORDER}; }}
        QFrame#footer {{ border-top: 1px solid {BORDER}; }}
        QFrame#panel, QFrame#card {{
            background: {SURFACE}; border: 1px solid {BORDER}; border-radius: {RADIUS}px;
        }}
        QLabel#brand {{ font-size: 22px; font-weight: 650; }}
        QLabel#heading {{ font-size: 23px; font-weight: 650; }}
        QLabel#section {{ font-size: 15px; font-weight: 650; }}
        QLabel#caption, QLabel#unit {{ color: {MUTED}; font-size: 12px; }}
        QLabel#metric {{ font-family: Consolas; font-size: 28px; font-weight: 600; }}
        QLabel#statusCaption, QLabel#statusDetail {{ color: {MUTED}; font-size: 11px; }}
        QLabel#statusValue {{ font-size: 14px; font-weight: 600; }}
        QLabel#clock {{ font-family: Consolas; font-size: 13px; color: {MUTED}; }}
        QToolButton#statusCardAction {{
            color: {PRIMARY}; border: 1px solid transparent; border-radius: 4px; padding: 0 3px 0 0;
            font-size: 11px;
        }}
        QToolButton#statusCardAction:hover, QToolButton#statusCardAction:focus {{
            background: {PRIMARY_LIGHT}; border-color: {BORDER};
        }}
        QListWidget#navigation {{
            background: {SURFACE}; border: 0; outline: none;
        }}
        QListWidget#navigation::item {{ padding: 10px 8px; border-left: 3px solid transparent; }}
        QListWidget#navigation::item:hover {{ background: {ALTERNATE}; }}
        QListWidget#navigation::item:selected {{
            background: {PRIMARY_LIGHT}; color: {PRIMARY}; border-left-color: {PRIMARY};
        }}
        QListWidget#settingsMenu::item {{ padding: 6px 9px; }}
        QListWidget#settingsMenu::item:selected {{ background: {PRIMARY_LIGHT}; color: {PRIMARY}; }}
        QPushButton#startupSummary {{ min-height: 23px; color: {MUTED}; }}
        QPushButton, QComboBox, QLineEdit, QDateEdit, QDoubleSpinBox, QSpinBox {{
            min-height: {BUTTON_HEIGHT - 2}px; border: 1px solid {BORDER}; border-radius: 5px;
            padding: 0 9px; background: {SURFACE};
        }}
        QPushButton[compactStatusAction="true"] {{ min-height: 23px; padding: 0 5px; font-size: 11px; }}
        QPushButton#measurementRowDetails {{ min-height: 0; padding: 0 4px; font-size: 11px; }}
        QPlainTextEdit, QListWidget, QTableView {{
            background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 5px;
            alternate-background-color: {ALTERNATE}; selection-background-color: {PRIMARY_LIGHT};
            selection-color: {TEXT};
        }}
        QPushButton:hover, QComboBox:hover {{ background: {PRIMARY_LIGHT}; border-color: {PRIMARY}; }}
        QDialog#circuitEditor QPushButton:checked {{
            background: {PRIMARY_LIGHT}; border-color: {PRIMARY}; color: {PRIMARY};
        }}
        QComboBox {{ padding-right: 23px; }}
        QComboBox QAbstractItemView {{
            background: {SURFACE}; color: {TEXT}; border: 1px solid {BORDER}; outline: none;
            selection-background-color: {PRIMARY_LIGHT}; selection-color: {TEXT};
        }}
        QComboBox QAbstractItemView::item {{ min-height: 24px; padding: 3px 6px; }}
        QPushButton:focus, QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QDateEdit:focus {{
            border-color: {PRIMARY};
        }}
        QPushButton#start {{ background: {PRIMARY}; color: {SURFACE}; border-color: {PRIMARY}; }}
        QPushButton#stop {{ background: {WARNING_LIGHT}; color: {WARNING}; border-color: {WARNING}; }}
        QPushButton#estop {{ background: {DANGER}; color: {SURFACE}; border-color: {DANGER}; font-weight: 700; }}
        QPushButton#start:hover, QPushButton#estop:hover {{ border-color: {TEXT}; }}
        QLabel#alarmBanner {{
            background: {DANGER_LIGHT}; color: {DANGER}; border: 1px solid {DANGER};
            border-radius: 3px; padding: 2px 7px; font-weight: 600;
        }}
        QLabel#alarmBanner[tone="warning"] {{
            background: {WARNING_LIGHT}; color: {WARNING}; border-color: {WARNING};
        }}
        QPushButton:disabled, QPushButton#start:disabled, QPushButton#stop:disabled, QPushButton#estop:disabled {{
            background: {BACKGROUND}; color: {MUTED}; border-color: {BORDER};
        }}
        QHeaderView::section {{
            background: {ALTERNATE}; color: {MUTED}; border: 0; border-bottom: 1px solid {BORDER};
            padding: 4px 6px; font-size: 12px; font-weight: 600;
        }}
        QTableView::item {{ padding: 0 4px; }}
        QTableView#measurementTable, QTableView#actuatorTable {{
            border: 1px solid {BORDER}; border-radius: 0;
        }}
        QTableView#measurementTable QHeaderView::section, QTableView#actuatorTable QHeaderView::section {{
            padding: 2px 2px;
        }}
        QTableView#measurementTable::item, QTableView#actuatorTable::item {{ padding: 0 2px; }}
        QTableView#measurementTable[standardDensity="true"]::item {{ padding: 0 5px; }}
        QWidget#monitorWorkspace QPushButton[monitorControl="true"], QPushButton#monitorButton, QPushButton#monitorConnections {{
            min-height: 18px; padding: 2px 6px;
        }}
        QWidget#monitorWorkspace QLineEdit, QWidget#monitorWorkspace QComboBox {{
            min-height: 18px; padding-top: 1px; padding-bottom: 1px;
        }}
        QPushButton#actuatorApply, QDoubleSpinBox#actuatorInput {{
            min-height: 16px; padding: 0 3px; border-radius: 2px;
        }}
        QDoubleSpinBox#actuatorInput {{ padding-right: 13px; }}
        QFrame#monitorIndicator {{ background: {SURFACE}; border-bottom: 1px solid {BORDER}; }}
        QScrollArea#indicatorStrip {{ border: 0; background: {BACKGROUND}; }}
        QScrollArea#indicatorStrip QScrollBar:horizontal {{ height: 6px; }}
        QLabel#indicatorUnit {{ color: {MUTED}; font-size: 11px; }}
        QLabel#indicatorName {{ color: {MUTED}; font-size: 11px; }}
        QLabel#indicatorValue {{ color: {TEXT}; font-size: 16px; font-weight: 700; }}
        QLabel#trendTitle {{ color: {TEXT}; font-weight: 700; padding-left: 4px; }}
        QLabel#monitorGridValue {{ color: {TEXT}; font-weight: 600; font-size: 12px; }}
        QLabel#monitorGridValue[tone="success"] {{ color: {SUCCESS}; }}
        QLabel#monitorGridValue[tone="warning"] {{ color: {WARNING}; }}
        QLabel#monitorGridValue[tone="danger"] {{ color: {DANGER}; }}
        QLabel#monitorGridValue[tone="primary"] {{ color: {PRIMARY}; }}
        QFrame#monitorPanel {{ background: {SURFACE}; }}
        QTabWidget::pane {{ border: 1px solid {BORDER}; background: {SURFACE}; }}
        QTabBar::tab {{ padding: 8px 14px; color: {MUTED}; border-bottom: 2px solid {BORDER}; }}
        QTabBar::tab:selected {{ color: {PRIMARY}; border-bottom: 2px solid {PRIMARY}; }}
        QToolBar#plotToolbar {{
            background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 5px; padding: 3px; spacing: 3px;
        }}
        QToolBar#plotToolbar::separator {{ width: 1px; margin: 3px 4px; background: {BORDER}; }}
        QToolBar#plotToolbar QToolButton {{
            min-width: 28px; min-height: 28px; border: 1px solid transparent; border-radius: 4px;
        }}
        QToolBar#plotToolbar QToolButton:hover, QToolBar#plotToolbar QToolButton:checked {{
            background: {PRIMARY_LIGHT}; border-color: {BORDER};
        }}
        QSplitter::handle {{ background: {BACKGROUND}; }}
        QSplitter::handle:hover {{ background: {PRIMARY_LIGHT}; }}
        QScrollBar:vertical {{ width: 10px; background: {ALTERNATE}; border: 0; margin: 0; }}
        QScrollBar:horizontal {{ height: 10px; background: {ALTERNATE}; border: 0; margin: 0; }}
        QScrollBar::handle {{ background: {BORDER}; border-radius: 4px; min-height: 22px; min-width: 22px; }}
        QScrollBar::handle:hover {{ background: {DISABLED}; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
        QToolTip {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {BORDER}; }}
    """
