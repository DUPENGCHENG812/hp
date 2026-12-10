"""Device-side editor for the same binding stored on a circuit sensor."""

from dataclasses import replace

from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QVBoxLayout

from hp_atp.core.config_manager import ConfigError
from hp_atp.gui.circuit import Circuit, NodeItem
from hp_atp.gui.circuit_editor import NodeDialog
from hp_atp.models.circuit_analysis import SENSOR_UNITS
from hp_atp.storage.circuit_layout import SensorBinding


class DeviceBinding(QDialog):
    def __init__(self, tr, store, channels, boards, source, board_id="", address="", calibration=None, parent=None):
        super().__init__(parent)
        self.tr, self.store, self.channels, self.boards = tr, store, channels, boards
        self.source, self.board_id, self.address, self.calibration = source, board_id, address, calibration
        self.setWindowTitle(tr("analysis_bind_sensor"))
        self.resize(740, 480)
        self.library = store.load()
        if not self.library.active:
            raise ConfigError("circuit_none")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.choice = QComboBox()
        form.addRow(tr("circuit_sensor"), self.choice)
        self.canvas = Circuit(tr, self.library.active.layout, channels, editable=True)
        self.canvas.pick_mode = True
        self.canvas.position_picked.connect(self.select)
        layout.addWidget(self.canvas, 1)
        for node in self.library.active.layout.nodes:
            if node.sensor and (node.kind != "flow_meter" or source == "logger"):
                self.choice.addItem(self.canvas.node_name(node), node.id)
        self.message = QLabel(tr("analysis_pick_sensor"))
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(self.choice.count() > 0)
        buttons.accepted.connect(self.confirm)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def select(self, item, _position):
        if isinstance(item, NodeItem):
            index = self.choice.findData(item.node.id)
            if index >= 0:
                self.choice.setCurrentIndex(index)
                self.canvas.scene().clearSelection()
                item.setSelected(True)

    def confirm(self):
        node = self.canvas.nodes[self.choice.currentData()].node
        old = node.sensor
        unit, gain, offset = old.input_unit, old.scale, old.offset
        if self.calibration:
            unit, gain, offset, output = self.calibration
            display = self.channels.get(old.display_channel)
            expected = SENSOR_UNITS.get(node.kind) or (display.unit_si if display else None)
            if expected is not None and output != expected:
                self.message.setText(self.tr("analysis_units_invalid"))
                return
        binding = SensorBinding(old.display_channel, self.source, self.board_id, self.address or old.input_channel,
                                unit, gain, offset)
        dialog = NodeDialog(self.tr, replace(node, sensor=binding), self.channels, self.boards, self)
        dialog.source.setEnabled(False)
        dialog.board.setEnabled(False)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            dialog.deleteLater()
            return
        try:
            current = self.store.load()
            if current != self.library:
                raise ConfigError("circuit_changed")
            self.store.save(current.bind_active(node.id, dialog.value().sensor))
        except (ConfigError, OSError) as exc:
            self.message.setText(self.tr(str(exc)))
        else:
            self.accept()
        dialog.deleteLater()
