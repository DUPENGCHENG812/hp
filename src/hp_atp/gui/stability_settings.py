from dataclasses import asdict

from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel

from hp_atp.acquisition.stability import StabilityConfig


class StabilityDialog(QDialog):
    def __init__(self, tr, settings, catalog, apply, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("stability_settings"))
        layout = QFormLayout(self)
        self.key = QComboBox()
        self.key.addItem("—", "")
        for key, name in catalog.items():
            self.key.addItem(name, key)
        self.key.setCurrentIndex(max(self.key.findData(settings.key), 0))
        layout.addRow(tr("measurement"), self.key)
        self.fields = {}
        for name, value in asdict(settings).items():
            if name == "key":
                continue
            spin = QDoubleSpinBox()
            spin.setDecimals(8)
            spin.setRange(0, 1e12)
            spin.setValue(value)
            layout.addRow(tr(f"stability_{name}"), spin)
            self.fields[name] = spin
        error = QLabel()
        layout.addRow(error)

        def save():
            try:
                apply(StabilityConfig(self.key.currentData(), **{key: field.value() for key, field in self.fields.items()}))
            except (OSError, ValueError) as exc:
                error.setText(tr(str(exc)))
            else:
                self.accept()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        layout.addRow(buttons)
        buttons.accepted.connect(save)
        buttons.rejected.connect(self.reject)
