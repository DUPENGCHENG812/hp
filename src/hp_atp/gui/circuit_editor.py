"""Create, edit and select saved refrigerant diagrams."""

from collections import deque
from dataclasses import asdict, replace
import json
from uuid import uuid4

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QPushButton, QVBoxLayout,
)

from hp_atp.core.config_manager import ConfigError
from hp_atp.gui.circuit import PIPE_ATTACHMENTS, Circuit, LinkItem, NodeItem
from hp_atp.models.circuit_analysis import CircuitAnalysis, SENSOR_UNITS
from hp_atp.storage.circuit_layout import AIR_SENSORS, COMPONENTS, CircuitLayout, CircuitNode, SavedCircuit, SensorBinding

CIRCUIT_CLIPBOARD_MIME = "application/x-thermolab-circuit"


def _combo(choices, current=None) -> QComboBox:
    combo = QComboBox()
    for label, value in choices:
        combo.addItem(label, value)
    index = combo.findData(current)
    if index >= 0:
        combo.setCurrentIndex(index)
    return combo


def _button(layout, text, action):
    button = QPushButton(text)
    button.clicked.connect(action)
    layout.addWidget(button)
    return button


def _buttons(tr, layout, dialog, accept, *, required=False):
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("plan_save"))
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("circuit_exit") if required else tr("plan_cancel"))
    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)


class NodeDialog(QDialog):
    def __init__(self, tr, node, channels, boards, parent) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("circuit_edit_node" if node.name else "circuit_node_settings"))
        self.node = node
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.name = QLineEdit(node.name)
        self.name.setMaxLength(64)
        form.addRow(tr("circuit_label"), self.name)
        if node.sensor is None:
            self.component = _combo(((tr(kind), kind) for kind in COMPONENTS), node.kind)
            form.addRow(tr("data_kind"), self.component)
        else:
            sensor = node.sensor
            unit = SENSOR_UNITS.get(node.kind)
            channel_choices = [("—", ""), *((tr(key), key) for key, channel in channels.items()
                                           if unit is None or channel.unit_si == unit)]
            if sensor.display_channel and sensor.display_channel not in channels:
                channel_choices.append((sensor.display_channel, sensor.display_channel))
            self.registry_mode = bool(channels) and all(hasattr(item, "binding") for item in channels.values())
            if self.registry_mode:
                channel_choices = [("—", ""), *((item.name, key) for key, item in channels.items()
                                               if unit is None or item.unit == unit)]
                self.channel = _combo(channel_choices, sensor.measurement_id or node.id)
                form.addRow(tr("measurement_registry"), self.channel)
                self.error = QLabel()
                layout.addWidget(self.error)
                self.tr = tr
                _buttons(tr, layout, self, self.validate)
                return
            self.channel = _combo(channel_choices, sensor.display_channel)
            self.source = _combo(((tr("circuit_source_unset"), ""), ("LOGGER · LR8450", "logger"),
                                  (tr("device_boards"), "board"), (tr("device_meter"), "meter")), sensor.source)
            self.source.setEnabled(node.kind != "flow_meter")
            board_choices = [("—", ""), *((board.name, board.identifier) for board in boards)]
            if sensor.board_id and not any(board.identifier == sensor.board_id for board in boards):
                board_choices.append((tr("circuit_board_missing"), sensor.board_id))
            self.board = _combo(board_choices, sensor.board_id)
            self.input = QLineEdit(sensor.input_channel)
            self.input_unit = QLineEdit(sensor.input_unit)
            self.scale = QLineEdit(str(sensor.scale))
            self.offset = QLineEdit(str(sensor.offset))
            self.input.setMaxLength(80)
            form.addRow(tr("circuit_display_channel"), self.channel)
            form.addRow(tr("source"), self.source)
            form.addRow(tr("device_boards"), self.board)
            form.addRow(tr("circuit_input_channel"), self.input)
            form.addRow(tr("input_unit"), self.input_unit)
            form.addRow(tr("analysis_scale"), self.scale)
            form.addRow(tr("analysis_offset"), self.offset)
            self.source.currentIndexChanged.connect(
                lambda _: form.setRowVisible(self.board, self.source.currentData() == "board")
            )
            form.setRowVisible(self.board, sensor.source == "board")
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        self.tr = tr
        _buttons(tr, layout, self, self.validate)

    def validate(self):
        try:
            self.value()
        except (ConfigError, ValueError) as exc:
            self.error.setText(self.tr(str(exc)))
        else:
            self.accept()

    def value(self) -> CircuitNode:
        name = self.name.text().strip()
        if self.node.sensor is None:
            return replace(self.node, name=name, kind=self.component.currentData())
        if self.registry_mode:
            return replace(self.node, name=name, sensor=replace(
                self.node.sensor, measurement_id=self.channel.currentData() or "",
            ))
        source = self.source.currentData()
        binding = SensorBinding(self.channel.currentData(), source, self.board.currentData() if source == "board" else "",
                                self.input.text().strip() if source else "", self.input_unit.text().strip(),
                                float(self.scale.text()), float(self.offset.text()))
        return replace(self.node, name=name, sensor=binding)


class CircuitEditor(QDialog):
    def __init__(self, tr, channels, boards, commit, parent=None, *, diagram=None, required=False) -> None:
        super().__init__(parent)
        self.tr, self.channels, self.boards, self.commit = tr, channels, boards, commit
        self.placing = None
        self.wire_origin = None
        self.undo_layouts: deque[CircuitLayout] = deque(maxlen=100)
        self.diagram_id = diagram.id if diagram else uuid4().hex
        self.analysis = diagram.analysis if diagram else CircuitAnalysis()
        self.setObjectName("circuitEditor")
        self.setWindowTitle(tr("circuit_edit_diagram" if diagram else "circuit_new_diagram"))
        self.resize(1050, 675)
        layout = QVBoxLayout(self)
        intro = QLabel(tr("circuit_required_intro" if required else "circuit_editor_hint"))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.name = QLineEdit(diagram.name if diagram else "")
        self.name.setMaxLength(80)
        self.name.setPlaceholderText(tr("circuit_name"))
        row.addWidget(QLabel(tr("circuit_name")))
        row.addWidget(self.name, 1)
        tools = QHBoxLayout()
        layout.addLayout(tools)
        _button(tools, tr("circuit_add_component"), self.add_node)
        self.instrument = _combo(((tr(key), kind) for key, kind in (
            ("circuit_pressure_sensor", "pressure_sensor"), ("circuit_temperature_sensor", "temperature_sensor"),
            ("circuit_flow_meter", "flow_meter"),
            *((kind, kind) for kind in AIR_SENSORS),
        )))
        tools.addWidget(self.instrument)
        self.place_button = _button(tools, tr("circuit_place_instrument"), self.begin_placement)
        self.place_button.setCheckable(True)
        self.connect_button = _button(tools, tr("circuit_draw_wire"), self.begin_wiring)
        self.connect_button.setCheckable(True)
        self.line_type = _combo(((tr(f"circuit_line_{kind}"), kind) for kind in ("pipe", "high", "low")))
        tools.addWidget(self.line_type)
        self.edit_button = _button(tools, tr("circuit_edit_node"), self.edit_selected)
        self.remove_button = _button(tools, tr("circuit_remove"), self.remove_selected)
        self.remove_button.setToolTip("Delete")
        self.undo_button = _button(tools, tr("circuit_undo"), self.undo_edit)
        self.undo_button.setToolTip("Ctrl+Z")
        tools.addStretch(1)
        self.canvas = Circuit(tr, diagram.layout if diagram else CircuitLayout.template(), channels, editable=True)
        self.canvas.set_board_names(boards)
        for item in self.canvas.nodes.values():
            item.refresh(self.canvas.sensor_label(item.node) if item.node.kind != "flow_meter" else "")
        _button(tools, tr("circuit_fit"), self.canvas.fit_view)
        layout.addWidget(self.canvas, 1)
        self.message = QLabel()
        self.message.setObjectName("caption")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        _buttons(tr, layout, self, self.save, required=required)
        self.canvas.scene().selectionChanged.connect(self.update_buttons)
        self.canvas.edit_requested.connect(self.edit_node)
        self.canvas.position_picked.connect(self.pick_position)
        self.canvas.move_completed.connect(self.remember_edit)
        for key, action in (
            (QKeySequence.StandardKey.Copy, self.copy_selection),
            (QKeySequence.StandardKey.Paste, self.paste_selection),
            (QKeySequence.StandardKey.Undo, self.undo_edit),
            (QKeySequence.StandardKey.Delete, self.remove_selected),
        ):
            shortcut = QShortcut(key, self.canvas)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)
        self.update_buttons()

    def update_buttons(self) -> None:
        selected = self.canvas.scene().selectedItems()
        self.connect_button.setEnabled(len(self.canvas.nodes) > 1)
        self.edit_button.setEnabled(len(selected) == 1 and isinstance(selected[0], NodeItem))
        self.remove_button.setEnabled(bool(selected))
        self.undo_button.setEnabled(bool(self.undo_layouts))

    def describe(self, error) -> None:
        self.message.setText(self.tr(str(error)))

    def add_node(self) -> None:
        self.cancel_pick()
        positions = [(145 + col * 190, 90 + row * 100) for row in range(4) for col in range(4)]
        for x, y in positions:
            if all(abs(x - item.x()) >= 160 or abs(y - item.y()) >= 60 for item in self.canvas.nodes.values()):
                break
        else:
            x = 145
            y = max(item.y() for item in self.canvas.nodes.values()) + 100
        node = CircuitNode(uuid4().hex, "circuit_component", x, y)
        dialog = NodeDialog(self.tr, node, self.channels, self.boards, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            before = self.canvas.layout_document()
            item = self.canvas.add_node(dialog.value())
            self.canvas.scene().clearSelection()
            item.setSelected(True)
            self.canvas.fit_view()
            self.remember_edit(before)
            self.canvas.setFocus()
        dialog.deleteLater()
        self.update_buttons()

    def edit_selected(self) -> None:
        items = self.canvas.scene().selectedItems()
        if len(items) == 1 and isinstance(items[0], NodeItem):
            self.edit_node(items[0])

    def edit_node(self, item: NodeItem) -> None:
        current = replace(item.node, x=item.x(), y=item.y())
        dialog = NodeDialog(self.tr, current, self.channels, self.boards, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            before = self.canvas.layout_document()
            item.node = dialog.value()
            item.refresh(self.canvas.sensor_label(item.node) if item.node.kind != "flow_meter" else "")
            self.canvas.refresh_attachment_anchors()
            self.remember_edit(before)
            self.canvas.setFocus()
        dialog.deleteLater()

    def begin_placement(self, enabled: bool) -> None:
        self.cancel_pick()
        if enabled:
            self.placing = self.instrument.currentData()
            self.place_button.setChecked(True)
            self.canvas.pick_mode = True
            self.canvas.setFocus()
            self.message.setText(self.tr(self.placement_hint()))

    def placement_hint(self) -> str:
        if self.placing == "flow_meter":
            return "circuit_pick_pipe"
        return PIPE_ATTACHMENTS.get(self.placing, "circuit_pick_sensor")

    def begin_wiring(self, enabled: bool) -> None:
        self.cancel_pick()
        if enabled:
            self.connect_button.setChecked(True)
            self.canvas.pick_mode = True
            self.canvas.setFocus()
            self.message.setText(self.tr("circuit_pick_start"))

    def cancel_pick(self) -> None:
        self.placing = None
        self.wire_origin = None
        self.canvas.pick_mode = False
        self.canvas.set_wire_start(None)
        self.place_button.setChecked(False)
        self.connect_button.setChecked(False)
        self.message.clear()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape and self.canvas.pick_mode:
            self.cancel_pick()
            event.accept()
            return
        super().keyPressEvent(event)

    def pick_position(self, target, position) -> None:
        before = self.canvas.layout_document()
        try:
            if self.placing is not None:
                flow = self.placing == "flow_meter"
                binding = SensorBinding("flow", "logger") if flow else SensorBinding()
                node = CircuitNode(uuid4().hex, self.placing, position.x(), position.y(), sensor=binding)
                if isinstance(target, LinkItem) and target.model.kind != "tap" and self.placing not in AIR_SENSORS:
                    item = self.canvas.place_on_pipe(node, target, position)
                elif self.placing == "pressure_sensor" and isinstance(target, NodeItem) and target.node.kind == "exchanger":
                    self.canvas.attach_pressure_to_condenser(node, target.node.id, position)
                    item = self.canvas.nodes[node.id]
                elif self.placing in PIPE_ATTACHMENTS or flow:
                    raise ConfigError(self.placement_hint())
                elif target is None:
                    item = self.canvas.add_node(node)
                else:
                    raise ConfigError("circuit_pick_sensor")
            elif isinstance(target, NodeItem):
                start = self.canvas.wire_start
                if start is None:
                    self.canvas.set_wire_start(target)
                    self.wire_origin = position
                    self.message.setText(self.tr("circuit_pick_end"))
                    return
                port = self.wire_origin if start.node.kind == "exchanger" else position
                link = self.canvas.connect_nodes(start.node.id, target.node.id, self.line_type.currentData(), position=port)
                item = self.canvas.links[(link.start, link.end)]
            else:
                return
        except ConfigError as exc:
            self.describe(exc)
            return
        self.cancel_pick()
        self.canvas.scene().clearSelection()
        item.setSelected(True)
        self.remember_edit(before)

    def remove_selected(self) -> None:
        self.cancel_pick()
        before = self.canvas.layout_document()
        self.canvas.remove_selection()
        self.remember_edit(before)
        self.canvas.setFocus()

    def remember_edit(self, before: CircuitLayout) -> None:
        if self.canvas.layout_document() != before:
            self.undo_layouts.append(before)
        self.update_buttons()

    def undo_edit(self) -> None:
        if self.undo_layouts:
            self.cancel_pick()
            self.canvas.set_layout(self.undo_layouts.pop())
            self.update_buttons()
            self.canvas.setFocus()

    def copy_selection(self) -> None:
        selected = self.canvas.scene().selectedItems()
        node_ids = {item.node.id for item in selected if isinstance(item, NodeItem)}
        for item in selected:
            if isinstance(item, LinkItem):
                node_ids.update((item.model.start, item.model.end))
        if not node_ids:
            return
        document = self.canvas.layout_document()
        nodes = tuple(node for node in document.nodes if node.id in node_ids)
        links = tuple(link for link in document.links if link.start in node_ids and link.end in node_ids)
        data = QMimeData()
        data.setData(CIRCUIT_CLIPBOARD_MIME, json.dumps(asdict(CircuitLayout(nodes, links))).encode("utf-8"))
        QApplication.clipboard().setMimeData(data)

    def paste_selection(self) -> None:
        data = QApplication.clipboard().mimeData()
        if data is None or not data.hasFormat(CIRCUIT_CLIPBOARD_MIME):
            return
        try:
            fragment = CircuitLayout.from_json(bytes(data.data(CIRCUIT_CLIPBOARD_MIME)).decode("utf-8"))
            if not fragment.nodes:
                return
            before = self.canvas.layout_document()
            existing = {(node.x, node.y) for node in before.nodes}
            offset = 32
            while any((node.x + offset, node.y + offset) in existing for node in fragment.nodes):
                offset += 32
            ids = {node.id: uuid4().hex for node in fragment.nodes}
            nodes = tuple(replace(node, id=ids[node.id], x=node.x + offset, y=node.y + offset)
                          for node in fragment.nodes)
            links = tuple(replace(link, start=ids[link.start], end=ids[link.end]) for link in fragment.links)
            updated = CircuitLayout((*before.nodes, *nodes), (*before.links, *links))
        except UnicodeDecodeError:
            self.describe("circuit_invalid")
            return
        except ConfigError as exc:
            self.describe(exc)
            return
        self.cancel_pick()
        self.canvas.set_layout(updated)
        for node in nodes:
            self.canvas.nodes[node.id].setSelected(True)
        self.remember_edit(before)
        self.canvas.setFocus()

    def save(self) -> None:
        try:
            diagram = SavedCircuit(self.diagram_id, self.name.text().strip(), self.canvas.layout_document(), self.analysis)
            self.commit(diagram)
        except (ConfigError, OSError) as exc:
            self.describe(exc)
        else:
            self.accept()


class CircuitManager(QDialog):
    def __init__(self, tr, store, channels, boards, parent=None) -> None:
        super().__init__(parent)
        self.tr, self.store, self.channels, self.boards = tr, store, channels, boards
        self.setWindowTitle(tr("circuit_library"))
        self.resize(540, 360)
        layout = QVBoxLayout(self)
        self.diagrams = QListWidget()
        layout.addWidget(self.diagrams, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.new_button = _button(actions, tr("circuit_new_diagram"), self.create)
        self.edit_button = _button(actions, tr("circuit_edit_diagram"), self.edit)
        self.default_button = _button(actions, tr("circuit_set_default"), self.set_default)
        actions.addStretch(1)
        _button(actions, tr("circuit_close"), self.accept)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.diagrams.currentRowChanged.connect(self.selection_changed)
        self.diagrams.itemDoubleClicked.connect(lambda _: self.edit())
        self.library = None
        self.refresh()

    def refresh(self, select_id="") -> None:
        try:
            self.library = self.store.load()
        except ConfigError as exc:
            self.library = None
            self.message.setText(self.tr(str(exc)))
        self.diagrams.clear()
        self.new_button.setEnabled(self.library is not None)
        if self.library is not None:
            for row, diagram in enumerate(self.library.circuits):
                suffix = f" · {self.tr('circuit_default')}" if diagram.id == self.library.default_id else ""
                self.diagrams.addItem(diagram.name + suffix)
                if diagram.id == (select_id or self.library.default_id):
                    self.diagrams.setCurrentRow(row)
        self.selection_changed()

    def selection_changed(self) -> None:
        row = self.diagrams.currentRow()
        active = self.library is not None and row >= 0
        self.edit_button.setEnabled(active)
        self.default_button.setEnabled(active and self.library.circuits[row].id != self.library.default_id)

    def create(self) -> None:
        self.open_editor()

    def edit(self) -> None:
        if self.library is not None and self.diagrams.currentRow() >= 0:
            self.open_editor(self.library.circuits[self.diagrams.currentRow()])

    def open_editor(self, diagram=None) -> None:
        expected = self.library
        def save(edited):
            library = self.store.load()
            if library != expected:
                raise ConfigError("circuit_changed")
            self.store.save(library.put(edited))

        editor = CircuitEditor(self.tr, self.channels, self.boards, save, self, diagram=diagram)
        editor.exec()
        self.refresh(editor.diagram_id if editor.result() == QDialog.DialogCode.Accepted else "")
        editor.deleteLater()

    def set_default(self) -> None:
        if self.library is None or self.diagrams.currentRow() < 0:
            return
        diagram = self.library.circuits[self.diagrams.currentRow()]
        try:
            if self.store.load() != self.library:
                raise ConfigError("circuit_changed")
            self.store.save(replace(self.library, default_id=diagram.id))
        except (ConfigError, OSError) as exc:
            self.message.setText(self.tr(str(exc)))
        self.refresh(diagram.id)
