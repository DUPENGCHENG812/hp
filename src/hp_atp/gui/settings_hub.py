"""Grouped application, laboratory and diagnostic settings."""

from dataclasses import replace

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from hp_atp.core.config_manager import ConfigError
from hp_atp.gui import theme
from hp_atp.gui.circuit import scrollable
from hp_atp.gui.components import SectionHeader, configure_table


def _directory_picker(field, label):
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(field, 1)
    button = QPushButton(label)
    button.clicked.connect(lambda: _choose_directory(field, label))
    layout.addWidget(button)
    return row


def _choose_directory(field, title):
    result = QFileDialog.getExistingDirectory(field, title, field.text())
    if result:
        field.setText(result)


class StorageSettings(QFrame):
    def __init__(self, tr, manager, settings) -> None:
        super().__init__()
        self.tr, self.manager = tr, manager
        self.setObjectName("panel")
        form = QFormLayout(self)
        form.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        self.data = QLineEdit(settings.data_directory)
        self.logs = QLineEdit(settings.logging.directory)
        self.level = QComboBox()
        self.level.addItems(["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"])
        self.level.setCurrentText(settings.logging.level)
        form.addRow(tr("settings_data_path"), _directory_picker(self.data, tr("settings_browse")))
        form.addRow(tr("settings_log_path"), _directory_picker(self.logs, tr("settings_browse")))
        form.addRow(tr("settings_log_level"), self.level)
        actions = QWidget()
        buttons = QHBoxLayout(actions)
        buttons.setContentsMargins(0, 0, 0, 0)
        save = QPushButton(tr("plan_save"))
        save.clicked.connect(self.save)
        buttons.addWidget(save)
        self.restore = QPushButton(tr("restore_defaults"))
        self.restore.clicked.connect(self.restore_defaults)
        buttons.addWidget(self.restore)
        buttons.addStretch(1)
        form.addRow(actions)
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.setObjectName("caption")
        form.addRow(self.feedback)

    def save(self) -> None:
        try:
            original = self.manager.load()
            logs = replace(original.logging, directory=self.logs.text().strip(), level=self.level.currentText())
            self.manager.save(replace(original, logging=logs, data_directory=self.data.text().strip()))
        except (ConfigError, OSError) as exc:
            self.feedback.setText(f"{self.tr('device_save_failed')} · {exc}")
        else:
            self.feedback.setText(self.tr("settings_restart"))

    def restore_defaults(self) -> None:
        try:
            settings = self.manager.restore_defaults()
        except (ConfigError, OSError) as exc:
            self.feedback.setText(f"{self.tr('device_save_failed')} · {exc}")
            return
        self.data.setText(settings.data_directory)
        self.logs.setText(settings.logging.directory)
        self.level.setCurrentText(settings.logging.level)
        self.feedback.setText(self.tr("settings_restored"))


class SettingsHub(QWidget):
    def __init__(self, tr, language, storage, properties, open_connections, open_circuits, checks,
                 open_analysis, system_diagnostics=None, version_management=None) -> None:
        super().__init__()
        self.tr, self.checks = tr, checks
        self.storage = storage
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.PAGE_MARGIN, 14, theme.PAGE_MARGIN, 14)
        layout.addWidget(SectionHeader(tr("settings"), page=True))
        body = QHBoxLayout()
        body.setSpacing(theme.GAP)
        layout.addLayout(body, 1)
        self.menu = QListWidget()
        self.menu.setObjectName("settingsMenu")
        self.menu.setMinimumWidth(155)
        self.menu.setMaximumWidth(193)
        body.addWidget(self.menu)
        self.pages = QStackedWidget()
        body.addWidget(self.pages, 1)
        self.indexes = {}
        self.connection_detail = QLabel(tr("settings_devices_detail"))
        self.connection_detail.setWordWrap(True)
        self.circuit_detail = QLabel()
        self.circuit_detail.setWordWrap(True)
        analysis_detail = QLabel(tr("analysis_settings_help"))
        analysis_detail.setWordWrap(True)
        self.table = QTableWidget(0, 3)
        configure_table(self.table)
        self.table.setMinimumHeight(235)
        self.table.setHorizontalHeaderLabels([tr(key) for key in ("device_model", "status", "startup_detail")])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        application = [("settings_general", language), ("settings_storage", storage)]
        if version_management is not None:
            application.append(("version_management", version_management))
        self._group("settings_application", application)
        self._group("settings_lab", (
            ("device_settings", self._action(self.connection_detail, "settings_open_devices", open_connections)),
            ("circuit_library", self._action(self.circuit_detail, "settings_open_circuits", open_circuits)),
            ("analysis_settings", self._action(analysis_detail, "analysis_settings_open", open_analysis)),
            ("settings_properties", properties),
        ))
        description = QLabel(tr("startup_scope"))
        description.setWordWrap(True)
        diagnostics = self._action(description, "startup_rescan", checks.start)
        diagnostics.layout().addWidget(self.table, 1)
        status_pages = [("startup_checks", diagnostics)]
        if system_diagnostics is not None:
            status_pages.append(("system_diagnostics", system_diagnostics))
        self._group("settings_status", status_pages)
        self.menu.currentItemChanged.connect(self._open)
        self.show_section("settings_general")
        checks.changed.connect(self.show_checks)

    def _group(self, label, entries) -> None:
        group = QListWidgetItem(self.tr(label))
        group.setFlags(Qt.ItemFlag.NoItemFlags)
        group.setSizeHint(QSize(0, 30))
        group.setForeground(QColor(theme.MUTED))
        self.menu.addItem(group)
        for key, widget in entries:
            content = QWidget()
            layout = QVBoxLayout(content)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(SectionHeader(self.tr(key)))
            layout.addWidget(widget)
            layout.addStretch(1)
            item = QListWidgetItem(self.tr(key))
            item.setSizeHint(QSize(0, 38))
            item.setData(Qt.ItemDataRole.UserRole, self.pages.addWidget(scrollable(content)))
            self.indexes[key] = self.menu.count()
            self.menu.addItem(item)

    def _open(self, item, _previous) -> None:
        if item is not None and item.data(Qt.ItemDataRole.UserRole) is not None:
            self.pages.setCurrentIndex(item.data(Qt.ItemDataRole.UserRole))

    def show_section(self, key) -> None:
        self.menu.setCurrentRow(self.indexes[key])

    def _action(self, detail, label, action):
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        layout.addWidget(detail)
        button = QPushButton(self.tr(label))
        button.clicked.connect(action)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        return panel

    def update_diagram(self, diagram) -> None:
        self.circuit_detail.setText(
            f"{self.tr('circuit_default')} · {diagram.name}" if diagram else self.tr("circuit_none")
        )

    def show_checks(self) -> None:
        rows = self.checks.snapshot()
        self.table.setRowCount(len(rows))
        for row, check in enumerate(rows):
            for col, value in enumerate((self.tr(check.device), self.tr(check.status), check.detail)):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if col == 1:
                    item.setForeground(QColor(theme.TONES.get(check.tone, theme.TONES["neutral"])[0]))
                self.table.setItem(row, col, item)
