"""Persist the next launch's locale without restarting an active session."""

from dataclasses import replace

from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from hp_atp.core.config_manager import ConfigError, ConfigManager
from hp_atp.gui import theme


class LanguageSettings(QFrame):
    def __init__(self, tr, manager: ConfigManager, language: str) -> None:
        super().__init__()
        self.tr = tr
        self.manager = manager
        self.running_language = self.saved_language = language
        self.setObjectName("panel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        row = QHBoxLayout()
        layout.addLayout(row)
        label = QLabel(tr("interface_language"))
        row.addWidget(label)
        self.choice = QComboBox()
        for name, code in (("简体中文", "zh"), ("日本語", "ja"), ("English", "en")):
            self.choice.addItem(name, code)
        self.choice.setCurrentIndex(self.choice.findData(language))
        self.choice.setAccessibleName(label.text())
        label.setBuddy(self.choice)
        row.addWidget(self.choice)
        self.save_button = QPushButton(tr("save_language"))
        self.save_button.clicked.connect(self.save)
        row.addWidget(self.save_button)
        row.addStretch()
        self.feedback = QLabel()
        self.feedback.setObjectName("caption")
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)
        self.choice.currentIndexChanged.connect(self.update_controls)
        self.update_controls()

    def update_controls(self) -> None:
        self.save_button.setEnabled(self.choice.currentData() != self.saved_language)

    def save(self) -> None:
        language = self.choice.currentData()
        try:
            settings = self.manager.load()
            self.manager.save(replace(settings, language=language))
        except (ConfigError, OSError) as exc:
            self.feedback.setText(f"{self.tr('language_save_failed')} · {exc}")
            return
        self.saved_language = language
        self.update_controls()
        key = "language_saved" if language == self.running_language else "language_restart"
        self.feedback.setText(self.tr(key))
