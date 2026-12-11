from concurrent.futures import ThreadPoolExecutor
from csv import Error as CSVError
from dataclasses import asdict
from datetime import datetime
import json
from math import isfinite, log10
from pathlib import Path
from threading import Event
from time import monotonic, time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QSettings, QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton,
    QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)
from pyqtgraph.exporters import ImageExporter

from hp_atp.acquisition.trend_buffer import LiveTrendBuffer, read_history
from hp_atp.gui import theme
from hp_atp.gui.trend_axes import AxisDialog, AxisSpec, axis_layout, convert_value, units_compatible
from hp_atp.gui.trend_events import CATEGORIES, CATEGORY_COLORS, TrendEventStore


class TimeAxis(pg.DateAxisItem):
    """Choose a clock format from the tick spacing while avoiding duplicate labels."""

    def tickStrings(self, values, scale, spacing):
        labels = []
        previous = None
        for value in values:
            try:
                moment = datetime.fromtimestamp(float(value)).astimezone()
                if spacing < 60:
                    label = f"{moment:%H:%M:%S}"
                elif spacing < 3600:
                    label = f"{moment:%H:%M}"
                elif spacing < 86400:
                    label = f"{moment:%m-%d %H:%M}"
                else:
                    label = f"{moment:%Y-%m-%d}"
            except (OverflowError, OSError, TypeError, ValueError):
                label = ""
            if label and label == previous:
                label = ""
            previous = label or previous
            labels.append(label)
        return labels


class TrendChart(pg.GraphicsLayoutWidget):
    """Overlay independent Y axes on one time axis."""

    cursor_moved = Signal(object, bool)
    maximize_requested = Signal()
    event_clicked = Signal(object)
    legend_clicked = Signal(object)

    def __init__(self, time_label: str, *, compact=False) -> None:
        super().__init__()
        self.setBackground(theme.SURFACE)
        self.time_label = time_label
        self.compact = compact
        if compact:
            self.ci.setContentsMargins(3, 2, 3, 1)
        self.plot = None
        self.time_axis = None
        self.axes = {}
        self.guides = ()
        self.position = None
        self.has_data = False
        self.stability_regions = ()
        self.event_lines = []
        self.event_signature = None
        self.scene().sigMouseMoved.connect(self.move_cursor)

    def sizeHint(self) -> QSize:
        return QSize(480, 235)

    def init_plot(self, column):
        self.plot = self.addPlot(row=0, col=column)
        for side in ("left", "right", "top", "bottom"):
            self.plot.hideAxis(side)
        self.ci.layout.setColumnStretchFactor(column, 100)
        self.ci.layout.setRowStretchFactor(0, 100)
        self.time_axis = TimeAxis(orientation="bottom")
        self.ci.addItem(self.time_axis, row=1, col=column)
        self.time_axis.linkToView(self.plot.getViewBox())
        self.time_axis.setTextPen(pg.mkPen(theme.MUTED))
        self.time_axis.setGrid(110)
        if self.compact:
            self.time_axis.setHeight(21)
        else:
            self.time_axis.setLabel(self.time_label, color=theme.MUTED)
        self.plot.addLegend(labelTextColor=theme.TEXT, offset=(8, 8), labelTextSize="9pt")
        self.plot.legend.sigSampleClicked.connect(
            lambda sample: self.legend_clicked.emit(getattr(sample, "item", sample)))
        self.stability_regions = tuple(
            pg.LinearRegionItem(brush=pg.mkBrush(*color), pen=pg.mkPen(None), movable=False)
            for color in ((22, 99, 200, 20), (0, 140, 70, 42))
        )
        for region in self.stability_regions:
            region.setZValue(-5)
            self.plot.addItem(region, ignoreBounds=True)
            region.hide()
        self.plot.hideButtons()
        view = self.plot.getViewBox()
        view.setBorder(pg.mkPen(theme.BORDER))
        view.sigResized.connect(self.align_axes)
        pen = pg.mkPen(theme.MUTED, width=1, style=Qt.PenStyle.DashLine)
        self.guides = tuple(pg.InfiniteLine(angle=angle, pen=pen) for angle in (90, 0))
        for guide in self.guides:
            self.plot.addItem(guide, ignoreBounds=True)
            guide.setZValue(100)
            guide.hide()

    def build_axes(self, specs):
        if not specs:
            return {}
        sides = {side: [spec for spec in specs if spec.side == side] for side in ("left", "right")}
        plot_column = max(1, len(sides["left"]))
        self.init_plot(plot_column)
        primary = self.plot.getViewBox()
        plotted = {}
        visible = sum(spec.visible for spec in specs)
        width = min(62, max(5, int(self.viewport().width() * .43 / max(1, visible))))
        for side, direction in (("left", -1), ("right", 1)):
            side_specs = sides[side]
            if not side_specs and self.compact:
                blank = pg.AxisItem(side)
                blank.setWidth(53)
                blank.setStyle(showValues=False)
                blank.setPen(pg.mkPen(None))
                self.ci.addItem(blank, row=0, col=plot_column + direction)
            for index, spec in enumerate(side_specs):
                axis = pg.AxisItem(side)
                self.ci.addItem(axis, row=0, col=plot_column + direction * (index + 1))
                view = primary if spec.key == specs[0].key else pg.ViewBox(enableMenu=False)
                if view is not primary:
                    view.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                    view.setAcceptHoverEvents(False)
                    view.setMouseEnabled(x=False, y=True)
                    self.scene().addItem(view)
                    view.setXLink(primary)
                axis.linkToView(view)
                axis.setLogMode(spec.logarithmic)
                if spec.spacing is not None:
                    axis.setTickSpacing(levels=[(spec.spacing, 0)])
                if self.compact or visible > 3:
                    axis.setWidth(width)
                axis.enableAutoSIPrefix(False)
                axis.setLabel(spec.name or spec.unit, units=spec.unit if spec.name else None, color=spec.color)
                axis.setPen(pg.mkPen(spec.color))
                axis.setTextPen(pg.mkPen(spec.color))
                axis.setVisible(spec.visible)
                axis.showLabel(width >= 34)
                if view is primary and spec.visible:
                    axis.setGrid(46)
                self.axes[spec.key] = axis, view
                plotted[spec.key] = view
        self.align_axes()
        return plotted

    def show_stability_intervals(self, result, end):
        for region, start in zip(self.stability_regions, (result.valid_since, result.stable_since)):
            visible = start is not None and end is not None and end >= start
            if visible:
                region.setRegion((start, end))
            region.setVisible(visible)

    def set_events(self, events):
        """Draw one vertical marker per visible event, rebuilding only on change."""
        signature = tuple((event.timestamp, event.label) for event in events)
        if signature == self.event_signature:
            return
        self.event_signature = signature
        for line in self.event_lines:
            self.plot.removeItem(line)
        self.event_lines = []
        for event in events:
            color = CATEGORY_COLORS.get(event.category, theme.MUTED)
            line = pg.InfiniteLine(pos=event.timestamp, angle=90, movable=False,
                                   pen=pg.mkPen(color, width=1, style=Qt.PenStyle.DotLine))
            line.setZValue(40)
            stamp = datetime.fromtimestamp(event.timestamp).astimezone().strftime("%H:%M:%S")
            line.setToolTip(f"{stamp} · {event.label}" + (f"\n{event.detail}" if event.detail else ""))
            line.sigClicked.connect(lambda _line, target=event: self.event_clicked.emit(target))
            self.plot.addItem(line, ignoreBounds=True)
            self.event_lines.append(line)

    def align_axes(self) -> None:
        primary = self.plot.getViewBox()
        for _, view in self.axes.values():
            if view is not primary:
                view.setGeometry(primary.sceneBoundingRect())
                view.linkedViewChanged(primary, view.XAxis)

    def set_populated_axes(self, units: set[str]) -> None:
        self.has_data = bool(units)
        for unit, (axis, _) in self.axes.items():
            axis.setStyle(showValues=unit in units)
        if self.time_axis is not None:
            self.time_axis.setStyle(showValues=self.has_data)
        if not self.has_data:
            self.show_cursor(None)

    def show_cursor(self, position) -> float | None:
        point = None
        if self.has_data and position is not None:
            view = self.plot.getViewBox()
            if view.sceneBoundingRect().contains(position):
                point = view.mapSceneToView(position)
        for guide in self.guides:
            guide.setVisible(point is not None)
        if point is None:
            return None
        self.guides[0].setPos(point.x())
        self.guides[1].setPos(point.y())
        return point.x()

    def show_peer_cursor(self, stamp, value=None):
        if self.guides:
            vertical, horizontal = self.guides
            visible = stamp is not None and self.has_data
            if visible:
                vertical.setPos(stamp)
            vertical.setVisible(visible)
            if visible and value is not None:
                horizontal.setPos(value)
            horizontal.setVisible(visible and value is not None)

    def mouseDoubleClickEvent(self, event):
        if self.compact and event.button() == Qt.MouseButton.LeftButton:
            self.maximize_requested.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def move_cursor(self, position) -> None:
        self.position = position
        self.cursor_moved.emit(position, bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier))

    def enterEvent(self, event) -> None:
        QApplication.instance().installEventFilter(self)
        super().enterEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease) and event.key() == Qt.Key.Key_Shift:
            self.cursor_moved.emit(self.position, event.type() == QEvent.Type.KeyPress)
        return False

    def leaveEvent(self, event) -> None:
        self.clear_pointer()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:
        self.clear_pointer()
        super().hideEvent(event)

    def clear_pointer(self) -> None:
        if app := QApplication.instance():
            app.removeEventFilter(self)
        self.position = None
        self.cursor_moved.emit(None, False)


class TrendPage(QWidget):
    redraw_requested = Signal()
    maximize_requested = Signal()
    user_marked = Signal(str)
    redraw_interval_s = 0.25

    def __init__(self, tr, variables, capacity=7201, *, initial=("high", "low"), compact=False, title="trend",
                 preference_path=None, difference_keys=()):
        super().__init__()
        self.tr, self.variables = tr, variables
        self.difference_keys = set(difference_keys)
        self.buffer = LiveTrendBuffer(capacity)
        self.history = None
        self.history_path = None
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trend-history")
        self.pending = None
        self.last_draw = float("-inf")
        self.rendered_revision = None
        self.view_generation = 0
        self.colors = {}
        self.y_ranges = {}
        self.axis_specs = ()
        self.axis_bindings = {}
        self.trace_axes = {}
        self.active_axes = {}
        self.readout_data = {}
        self.profile_selection = tuple(initial)
        self.profile_key = f"trendProfile/{title}"
        self.preferences = QSettings(str(preference_path), QSettings.Format.IniFormat) if preference_path else None
        self.events = TrendEventStore()
        stored_categories = self.read_setting("events/categories")
        self.event_categories = ({category for category in stored_categories if category in CATEGORIES}
                                 if isinstance(stored_categories, list) else set(CATEGORIES))
        self.dirty = True
        self.custom_minutes = 15
        self.peer = None
        self.syncing = False
        self.reference_values = ()
        self.references = []
        self.include_references = compact
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*((3, 2, 3, 2) if compact else (8, 6, 8, 6)))
        layout.setSpacing(1 if compact else 5)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(4)
        if compact:
            title_label = QLabel(tr(title))
            title_label.setObjectName("trendTitle")
            bar.addWidget(title_label)
            bar.addStretch()
        self.span = QComboBox()
        for seconds in (60, 300, 600, 1800, 3600, -1, 0):
            label = tr("custom_span") if seconds < 0 else (f"{seconds // 60} min" if seconds else tr("all"))
            self.span.addItem(label, seconds)
        self.span.currentIndexChanged.connect(self.span_changed)
        self.span.activated.connect(self.select_custom_span)
        self.last_span_index = 0
        bar.addWidget(self.span)
        channels = QPushButton(tr("trend_select_data"))
        channels.clicked.connect(self.choose_channels)
        if not compact:
            bar.addWidget(channels)
        else:
            channels.deleteLater()
        axes = QPushButton(tr("trend_y_axes"))
        axes.clicked.connect(self.configure_y_axes)
        if compact:
            axes.deleteLater()
        else:
            bar.addWidget(axes)
        self.pause = QCheckBox(tr("pause"))
        self.pause.toggled.connect(self.pause_changed)
        if not compact:
            bar.addWidget(self.pause)
        else:
            self.pause.setParent(self)
            self.pause.hide()
        more = QToolButton()
        more.setText(tr("trend_more"))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(more)
        more.setMenu(menu)
        bar.addWidget(more)
        if not compact:
            bar.addStretch()
        self.scroll = menu.addAction(tr("autoscroll"))
        self.scroll.setCheckable(True)
        self.scroll.setChecked(True)
        self.scroll.toggled.connect(self.invalidate)
        if compact:
            menu.addAction(tr("trend_select_data"), self.choose_channels)
            menu.addAction(tr("trend_y_axes"), self.configure_y_axes)
            reference_range = menu.addAction(tr("trend_reference_range"))
            reference_range.setCheckable(True)
            reference_range.setChecked(self.include_references)
            reference_range.toggled.connect(self.set_reference_range)
            pause = menu.addAction(tr("pause"))
            pause.setCheckable(True)
            pause.toggled.connect(self.pause.setChecked)
            presets = menu.addMenu(tr("trend_presets"))
            for title_key, keys in (
                ("trend_pressure", ("high", "low")),
                ("trend_temperature", ("sa_temperature", "discharge", "suction")),
                ("sh", ("sh", "auto_eev_target")),
                ("home_actuators", ("fb_compressor", "fb_eev", "fb_sa_fan", "fb_ea_fan")),
            ):
                presets.addAction(tr(title_key), lambda channels=keys: self.set_channels(channels))
        templates = menu.addMenu(tr("trend_templates"))
        for key, action in (("trend_template_save", self.save_template),
                            ("trend_template_load", self.load_template),
                            ("trend_template_delete", self.delete_template)):
            templates.addAction(tr(key), action)
        events = menu.addMenu(tr("trend_events"))
        for category in CATEGORIES:
            action = events.addAction(tr(f"event_{category}"))
            action.setCheckable(True)
            action.setChecked(category in self.event_categories)
            action.toggled.connect(lambda checked, name=category: self.set_event_category(name, checked))
        events.addSeparator()
        events.addAction(tr("trend_event_mark"), self.mark_event)
        events.addAction(tr("trend_event_clear"), self.clear_events)
        for key, callback in (("live", self.live), ("open_history", self.open_history), ("color", self.color)):
            menu.addAction(tr(key), callback)
        self.export_button = menu.addAction(tr("export_png"), self.export)
        self.export_button.setEnabled(False)
        self.message = QLabel()
        self.message.setObjectName("caption")
        self.message.setWordWrap(True)
        self.message.hide()
        layout.addWidget(self.message)
        self.channel_picker = QDialog(self)
        self.channel_picker.setWindowTitle(tr("trend_select_data"))
        self.channel_picker.resize(360, 450)
        channel_layout = QVBoxLayout(self.channel_picker)
        self.list = QListWidget()
        for key, (label, _, _) in variables.items():
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(label)
            item.setSizeHint(QSize(0, 25))
            item.setCheckState(Qt.CheckState.Checked if key in initial else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        self.list.itemChanged.connect(self.selection_changed)
        channel_layout.addWidget(self.list)
        palette = QPushButton(tr("color"))
        palette.clicked.connect(self.color)
        channel_layout.addWidget(palette)
        done = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        done.button(QDialogButtonBox.StandardButton.Close).setText(tr("measurement_details_close"))
        done.rejected.connect(self.channel_picker.reject)
        channel_layout.addWidget(done)
        self.graph = TrendChart(tr("local_time"), compact=compact)
        self.graph.setMinimumHeight(114 if compact else 105)
        self.graph.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout.addWidget(self.graph, 1)
        self.empty = QLabel(tr("trend_empty"))
        self.empty.setObjectName("caption")
        if compact:
            self.empty.setParent(self.graph.viewport())
            self.empty.move(8, 8)
        else:
            layout.addWidget(self.empty)
        self.readout = QLabel(self.graph.viewport())
        self.readout.setTextFormat(Qt.TextFormat.PlainText)
        self.readout.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.readout.setStyleSheet(
            f"background: {theme.SURFACE}; color: {theme.TEXT}; border: 1px solid {theme.BORDER}; padding: 5px;"
        )
        self.readout.hide()
        self.graph.cursor_moved.connect(self.hover)
        self.graph.maximize_requested.connect(self.maximize_requested.emit)
        self.graph.event_clicked.connect(self.show_event)
        self.graph.legend_clicked.connect(self.toggle_curve)
        self.plots = {}
        self.curves = {}
        if profile := self.read_setting(self.profile_key):
            try:
                self.restore_profile(profile)
            except (KeyError, ValueError, TypeError, AttributeError):
                pass

    def read_setting(self, key):
        if self.preferences is not None:
            try:
                return json.loads(self.preferences.value(key, "null", type=str))
            except (ValueError, TypeError):
                pass
        return None

    def write_setting(self, key, value):
        if self.preferences is not None:
            self.preferences.setValue(key, json.dumps(value, ensure_ascii=False))
            self.preferences.sync()

    def profile(self):
        return {"axes": [asdict(axis) for axis in self.axis_specs], "bindings": self.axis_bindings,
                "curves": list(self.profile_selection), "colors": {key: QColor(color).name() for key, color in self.colors.items()}}

    def restore_profile(self, profile):
        axes = tuple(AxisSpec(**row) for row in profile["axes"])
        bindings, selected, colors = profile["bindings"], profile["curves"], profile["colors"]
        if (not isinstance(bindings, dict) or not isinstance(selected, list) or not isinstance(colors, dict)
                or not all(isinstance(key, str) for key in selected)
                or not all(isinstance(key, str) and isinstance(val, str) and QColor(val).isValid()
                           for key, val in colors.items())):
            raise ValueError("trend_axis_invalid")
        self.set_axis_configuration(axes, bindings, persist=False)
        self.colors = {key: QColor(color) for key, color in colors.items()}
        self.set_channels(selected)

    def save_template(self):
        name, ok = QInputDialog.getText(self, self.tr("trend_template_save"), self.tr("trend_axis_name"))
        if ok and (name := name.strip()):
            templates = self.read_setting("trendTemplates") or {}
            templates[name] = self.profile()
            self.write_setting("trendTemplates", templates)

    def choose_template(self, title):
        templates = self.read_setting("trendTemplates") or {}
        if not templates:
            return "", templates
        name, ok = QInputDialog.getItem(self, self.tr(title), self.tr("trend_templates"), sorted(templates), editable=False)
        return (name if ok else ""), templates

    def load_template(self):
        name, templates = self.choose_template("trend_template_load")
        if name:
            try:
                self.restore_profile(templates[name])
            except (KeyError, ValueError, TypeError, AttributeError):
                self.message.setText(self.tr("trend_axis_invalid"))
                self.message.show()

    def delete_template(self):
        name, templates = self.choose_template("trend_template_delete")
        if name:
            del templates[name]
            self.write_setting("trendTemplates", templates)

    def set_channels(self, keys):
        blocked = self.list.blockSignals(True)
        for row in range(self.list.count()):
            item = self.list.item(row)
            item.setCheckState(Qt.CheckState.Checked if item.data(Qt.ItemDataRole.UserRole) in keys
                               else Qt.CheckState.Unchecked)
        self.list.blockSignals(blocked)
        self.selection_changed()
        self.profile_selection = tuple(dict.fromkeys(keys))
        self.write_setting(self.profile_key, self.profile())

    def link(self, other):
        self.peer = other
        other.peer = self
        for page in (self, other):
            page.scroll.toggled.connect(page.sync_scroll)

    def linked_peer(self):
        return self.peer if self.peer and self.history_path == self.peer.history_path else None

    def sync_scroll(self, checked):
        peer = self.linked_peer()
        if peer and peer.scroll.isChecked() != checked:
            peer.scroll.setChecked(checked)

    def sync_span(self):
        peer = self.linked_peer()
        if peer:
            peer.custom_minutes = self.custom_minutes
            if peer.span.currentIndex() != self.span.currentIndex():
                peer.span.setCurrentIndex(self.span.currentIndex())
            else:
                peer.invalidate()

    def sync_range(self, _view, bounds):
        peer = self.linked_peer()
        if peer and not self.syncing and peer.graph.plot is not None:
            current = peer.graph.plot.getViewBox().viewRange()[0]
            if any(abs(a - b) > 1e-6 for a, b in zip(current, bounds, strict=True)):
                peer.syncing = True
                try:
                    peer.graph.plot.setXRange(*bounds, padding=0)
                finally:
                    peer.syncing = False

    def set_references(self, values):
        values = tuple(values)
        if values != self.reference_values:
            self.reference_values = values
            self.update_references()

    def set_reference_range(self, enabled):
        self.include_references = enabled
        self.update_references()
        self.invalidate()

    def set_event_category(self, category, checked):
        if category not in CATEGORIES:
            return
        (self.event_categories.add if checked else self.event_categories.discard)(category)
        self.write_setting("events/categories", sorted(self.event_categories))
        self.graph.event_signature = None
        self.invalidate()

    def record_event(self, category, label, detail="", timestamp=None):
        event = self.events.add(time() if timestamp is None else timestamp, category, label, detail)
        if event is not None:
            self.graph.event_signature = None
            self.invalidate()
        return event

    def mark_event(self):
        note, accepted = QInputDialog.getText(self, self.tr("trend_event_mark"), self.tr("trend_event_note"))
        if accepted and note.strip():
            self.record_event("user", note.strip(), detail=self.tr("trend_event_manual"))
            self.user_marked.emit(note.strip())

    def show_event(self, event):
        stamp = datetime.fromtimestamp(event.timestamp).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        text = f"{stamp}\n{self.tr(f'event_{event.category}')} · {event.label}"
        if event.detail:
            text += f"\n{event.detail}"
        QMessageBox.information(self, self.tr("trend_event_details"), text)

    def clear_events(self):
        self.events = TrendEventStore()
        self.graph.event_signature = None
        self.invalidate()

    def toggle_curve(self, item):
        """Hide or show the curve whose legend sample was clicked."""
        for curve in self.curves.values():
            if curve is item:
                curve.setVisible(not curve.isVisible())
                return

    def update_references(self):
        for view, line in self.references:
            view.removeItem(line)
        self.references.clear()
        if self.history_path is not None:
            return
        for index, (series, value, caption, color) in enumerate(self.reference_values):
            if series not in self.curves or value is None or not isfinite(value):
                continue
            axis = self.trace_axes[series]
            spec = self.active_axes[axis]
            display = self.display_value(series, value)
            if not isfinite(display) or spec.logarithmic and display <= 0:
                continue
            line = pg.InfiniteLine(pos=log10(display) if spec.logarithmic else display, angle=0, movable=False,
                                   pen=pg.mkPen(color, style=Qt.PenStyle.DashLine),
                                   label=f"{caption} {display:.4g} {spec.unit}".strip(),
                                   labelOpts={"position": (0.75, 0.35, 0.55)[index % 3], "color": color,
                                              "movable": False})
            line.setToolTip(caption)
            view = self.plots[axis]
            view.addItem(line, ignoreBounds=not self.include_references)
            self.references.append((view, line))

    def choose_channels(self) -> None:
        self.channel_picker.open()

    def configure_y_axes(self):
        axes, bindings = axis_layout(self.selected(), self.variables, self.axis_specs, self.axis_bindings, theme.CURVES)
        if not axes:
            axes = (AxisSpec("left"), AxisSpec("right", side="right"))
        elif not self.axis_specs and len(axes) == 1:
            axes = (*axes, AxisSpec("axis:right", side="right"))
        dialog = AxisDialog(self.tr, axes, self.selected(), bindings, self.variables, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected = set(self.selected())
            ids = {axis.key for axis in dialog.axes}
            bindings = {key: axis for key, axis in self.axis_bindings.items()
                        if key not in selected and axis in ids}
            self.set_axis_configuration(dialog.axes, {**bindings, **dialog.bindings})
        dialog.deleteLater()

    def set_axis_configuration(self, axes, bindings, *, persist=True):
        by_id = {axis.key: axis for axis in axes}
        if len(by_id) != len(axes):
            raise ValueError("trend_axis_invalid")
        for key, axis in bindings.items():
            if (not isinstance(key, str) or not isinstance(axis, str) or axis not in by_id
                    or key in self.variables and not units_compatible(self.variables[key][1], by_id[axis].unit)):
                raise ValueError("trend_axis_invalid")
        self.axis_specs, self.axis_bindings = tuple(axes), dict(bindings)
        self.dirty = True
        self.invalidate()
        if persist:
            self.write_setting(self.profile_key, self.profile())

    def set_y_ranges(self, requested: dict[str, tuple[float, float] | None]) -> None:
        for bounds in requested.values():
            if bounds is not None and (not all(map(isfinite, bounds)) or bounds[0] >= bounds[1]):
                raise ValueError("trend_axis_invalid")
        for unit, bounds in requested.items():
            if bounds is None:
                self.y_ranges.pop(unit, None)
            else:
                self.y_ranges[unit] = bounds
        self.apply_y_ranges()

    def apply_y_ranges(self):
        for key, view in self.plots.items():
            spec = self.active_axes[key]
            bounds = (spec.minimum, spec.maximum) if spec.minimum is not None else self.y_ranges.get(spec.unit)
            view.enableAutoRange(axis="y", enable=bounds is None)
            if bounds is not None:
                if spec.logarithmic:
                    if bounds[0] <= 0:
                        view.enableAutoRange(axis="y")
                        continue
                    bounds = tuple(log10(value) for value in bounds)
                view.setYRange(*bounds, padding=0)

    def invalidate(self):
        self.rendered_revision = None
        self.view_generation += 1
        self.export_button.setEnabled(False)
        self.redraw_requested.emit()

    def span_changed(self) -> None:
        self.invalidate()
        if self.span.currentData() != -1:
            self.last_span_index = self.span.currentIndex()
        self.sync_span()
        if not self.span.currentData():
            if self.graph.plot is not None:
                self.graph.plot.enableAutoRange(axis="x")

    def select_custom_span(self, index: int) -> None:
        if self.span.itemData(index) != -1:
            return
        minutes, accepted = QInputDialog.getInt(
            self, self.tr("custom_span"), self.tr("custom_minutes"), self.custom_minutes, 1, 1440,
        )
        if accepted:
            self.custom_minutes = minutes
            self.sync_span()
            self.span.setItemText(index, f"{self.tr('custom_span')} · {minutes} min")
            self.invalidate()
        else:
            self.span.setCurrentIndex(self.last_span_index)

    def pause_changed(self, paused: bool) -> None:
        if not paused:
            self.draw()

    def clear_view(self) -> None:
        self.invalidate()
        self.readout_data.clear()
        for curve in self.curves.values():
            curve.setData([], [])
        if self.graph.plot is not None:
            self.graph.plot.enableAutoRange(axis="x")
        self.graph.set_populated_axes(set())
        self.readout.hide()
        self.empty.setVisible(True)

    def clear_live_data(self) -> None:
        self.buffer = LiveTrendBuffer(self.buffer.capacity)
        if self.history_path is None:
            self.clear_view()
        if peer := self.peer:
            peer.buffer = self.buffer
            if peer.history_path is None:
                peer.clear_view()

    def cancel_history(self) -> None:
        if self.pending:
            cancel, future = self.pending
            cancel.set()
            future.cancel()

    def selected(self):
        return [self.list.item(index).data(Qt.ItemDataRole.UserRole) for index in range(self.list.count())
                if self.list.item(index).checkState() == Qt.CheckState.Checked]

    def selection_changed(self):
        self.profile_selection = tuple(self.selected())
        self.write_setting(self.profile_key, self.profile())
        self.dirty = True
        if self.history_path:
            self._load_history(self.history_path)
        else:
            self.clear_view()

    def live(self):
        self.history_path = None
        self.history = None
        self.cancel_history()
        self.message.clear()
        self.message.hide()
        self.clear_view()
        self.draw()

    def load(self, path: Path):
        self.span.setCurrentIndex(self.span.count() - 1)
        self._load_history(path)

    def open_history(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, self.tr("open_history"), "", "CSV (*.csv)")
        if path:
            self.load(Path(path))

    def _load_history(self, path: Path) -> None:
        self.cancel_history()
        self.history_path = path
        self.history = None
        self.clear_view()
        self.message.setText(f"{path.parent.name} …")
        self.message.show()
        if self.pending is None:
            self._load_requested()

    def _load_requested(self) -> None:
        if self.history_path:
            cancel = Event()
            future = self.executor.submit(read_history, self.history_path, set(self.selected()), cancel=cancel)
            self.pending = cancel, future

    def register_measurements(self, items, analysis=None):
        from hp_atp.acquisition.circuit_readings import UNITS

        definitions = {}
        for item in items:
            key = f"measurement:{item.id}"
            unit, scale, offset = UNITS.get(item.display_unit, (item.unit, 1, 0))
            if unit != item.unit:
                scale, offset = 1, 0
            definitions[key] = (item.name, item.display_unit or item.unit,
                                lambda value, s=scale, o=offset: (value - o) / s)
            if item.kind in ("sh", "sc", "approach", "temperature_difference"):
                self.difference_keys.add(key)
        if analysis is not None:
            definitions.update((f"formula:{item.key}", (item.name, item.unit, float)) for item in analysis.formulas)
            self.difference_keys.update(f"formula:{item.key}" for item in analysis.formulas if item.unit == "K")
            definitions.update((f"enthalpy:{item.key}", (item.name, "J/kg", float)) for item in analysis.points)
        for row in reversed(range(self.list.count())):
            key = self.list.item(row).data(Qt.ItemDataRole.UserRole)
            if key.startswith(("measurement:", "formula:", "enthalpy:")):
                self.variables.pop(key, None)
                self.list.takeItem(row)
        self.variables.update(definitions)
        blocked = self.list.blockSignals(True)
        for key, (name, _, _) in definitions.items():
            entry = QListWidgetItem(name)
            entry.setData(Qt.ItemDataRole.UserRole, key)
            entry.setCheckState(Qt.CheckState.Checked if key in self.profile_selection else Qt.CheckState.Unchecked)
            self.list.addItem(entry)
        self.list.blockSignals(blocked)
        self.dirty = True
        self.invalidate()

    def capture_live(self, frame, roles, calculated, now):
        aliases = {key: f"measurement:{key}" for key in frame if key in self.variables}
        aliases.update((role, f"measurement:{point.channel_id}") for role, point in roles.items()
                       if point.channel_id in frame and role in self.variables)
        aliases.update((key.partition(":")[2], key) for key in calculated if key.startswith("metric:"))
        if any(self.buffer.aliases.get(key) != value for key, value in aliases.items()):
            self.buffer.aliases.update(aliases)
            self.buffer.revision += 1
        samples = {
            f"measurement:{key}": (point.value_si if point.valid else None, point.timestamp)
            for key, point in frame.items()
        }
        samples.update((key, (point.value, point.timestamp)) for key, point in calculated.items()
                       if key.startswith(("formula:", "enthalpy:", "metric:")))
        self.buffer.capture_frame(samples, now, prefixes=("measurement:", "formula:", "enthalpy:", "metric:"))

    def poll_history(self) -> None:
        if self.pending and self.pending[1].done():
            cancel, future = self.pending
            self.pending = None
            if cancel.is_set():
                self._load_requested()
                return
            experiment = self.history_path.parent.name
            try:
                self.history = future.result()
                self.message.setText(experiment)
            except (OSError, ValueError, KeyError, TypeError, CSVError) as exc:
                self.message.setText(f"{experiment} · {exc}")

    def replace_chart(self):
        previous = self.graph
        if previous.plot is None:
            return
        previous.cursor_moved.disconnect(self.hover)
        primary = previous.plot.getViewBox()
        primary.sigXRangeChanged.disconnect(self.sync_range)
        primary.sigRangeChangedManually.disconnect(self.auto_scroll_interaction)
        previous.clear_pointer()
        self.graph = TrendChart(previous.time_label, compact=previous.compact)
        self.graph.setMinimumHeight(previous.minimumHeight())
        self.graph.setSizePolicy(previous.sizePolicy())
        self.graph.cursor_moved.connect(self.hover)
        self.graph.maximize_requested.connect(self.maximize_requested.emit)
        self.graph.event_clicked.connect(self.show_event)
        self.graph.legend_clicked.connect(self.toggle_curve)
        if previous.compact:
            self.empty.setParent(self.graph.viewport())
        self.readout.setParent(self.graph.viewport())
        self.layout().replaceWidget(previous, self.graph)
        previous.hide()
        # Retire the entire view with its scene. Removing and recreating axes
        # inside a scene with a queued paint can leave native items dangling.
        previous.deleteLater()

    def draw(self):
        if self.pause.isChecked():
            return
        series = self.history if self.history_path else self.buffer
        if series is None:
            return
        now = monotonic()
        if not self.dirty and self.rendered_revision is not None:
            if (self.rendered_revision == series.revision
                    or (self.graph.has_data and now - self.last_draw < self.redraw_interval_s)):
                return
        if self.dirty:
            self.references.clear()
            self.replace_chart()
            axes, self.trace_axes = axis_layout(
                self.selected(), self.variables, self.axis_specs, self.axis_bindings, theme.CURVES,
            )
            self.active_axes = {axis.key: axis for axis in axes}
            self.plots = self.graph.build_axes(axes)
            self.curves, self.readout_data = {}, {}
            if self.graph.plot is not None:
                primary = self.graph.plot.getViewBox()
                primary.sigRangeChangedManually.connect(self.auto_scroll_interaction)
                primary.sigXRangeChanged.connect(self.sync_range)
            for index, key in enumerate(self.selected()):
                label, _, _ = self.variables[key]
                color = self.colors.get(key, theme.CURVES[index % len(theme.CURVES)])
                curve = pg.PlotDataItem(name=label, pen=pg.mkPen(color, width=1.8))
                self.plots[self.trace_axes[key]].addItem(curve)
                self.graph.plot.legend.addItem(curve, label)
                self.curves[key] = curve
            self.apply_y_ranges()
            self.update_references()
            self.dirty = False
        span = self.span.currentData()
        if span == -1:
            span = self.custom_minutes * 60
        newest = series.latest
        since = newest - span if span else float("-inf")
        populated_units = set()
        for key, curve in self.curves.items():
            times, values = series.display_data(key, since)
            display = np.fromiter((self.display_value(key, value) for value in values),
                                  dtype=float, count=len(values))
            axis = self.trace_axes[key]
            if self.active_axes[axis].logarithmic:
                display[display <= 0] = np.nan
                with np.errstate(invalid="ignore", divide="ignore"):
                    plotted = np.log10(display)
            else:
                plotted = display
            self.readout_data[key] = times, display
            if np.isfinite(plotted).any():
                populated_units.add(axis)
            curve.setData(times, plotted, connect="finite",
                          symbol="o" if len(plotted) == 1 and np.isfinite(plotted[0]) else None, symbolSize=4)
        if self.graph.plot is not None and self.scroll.isChecked() and newest:
            if span:
                self.graph.plot.setXRange(since, newest + 0.5, padding=0)
            else:
                first = min((times.min() for curve in self.curves.values()
                             if (times := curve.getData()[0]) is not None and len(times)), default=newest)
                self.graph.plot.setXRange(min(first, newest - 0.5), newest + 0.5, padding=0)
        self.rendered_revision = series.revision
        self.graph.set_events(self.events.visible(self.event_categories))
        self.last_draw = now
        self.graph.set_populated_axes(populated_units)
        self.export_button.setEnabled(bool(populated_units))
        self.empty.setVisible(not populated_units)
        if not populated_units and self.empty.parentWidget() is self.graph.viewport():
            self.empty.adjustSize()
            rect = self.graph.viewport().rect()
            self.empty.move(max(0, (rect.width() - self.empty.width()) // 2), max(0, rect.height() // 2 - 12))
            self.empty.raise_()

    def auto_scroll_interaction(self, axes):
        if axes[0]:
            self.scroll.setChecked(False)

    def display_value(self, key, value):
        _, unit, transform = self.variables[key]
        axis = self.active_axes[self.trace_axes[key]]
        temperature_delta = key in self.difference_keys or key in (
            "sh", "sc", "approach", "metric:sh", "metric:sc", "metric:approach")
        return convert_value(transform(value), unit, axis.unit, difference=temperature_delta)

    def primary_value_at(self, stamp):
        if stamp is None or self.graph.plot is None:
            return None
        primary = self.graph.plot.getViewBox()
        for key, curve in self.curves.items():
            if self.plots[self.trace_axes[key]] is not primary:
                continue
            times, values = curve.getData()
            if times is not None and len(times) and times[0] <= stamp <= times[-1]:
                value = float(values[np.argmin(np.abs(times - stamp))])
                if isfinite(value):
                    return value
        return None

    def hover(self, position, shift: bool = False) -> None:
        stamp = self.graph.show_cursor(position)
        if peer := self.linked_peer():
            peer.graph.show_peer_cursor(stamp, peer.primary_value_at(stamp))
        if not shift or stamp is None or not 0 < stamp < 32_503_680_000:
            self.readout.hide()
            return
        lines = [f"{datetime.fromtimestamp(stamp):%Y-%m-%d %H:%M:%S}"]
        for key, (times, values) in self.readout_data.items():
            text = "—"
            if times is not None and len(times) and times.min() <= stamp <= times.max() + 0.5:
                value = values[np.argmin(np.abs(times - stamp))]
                if isfinite(value):
                    text = f"{value:.6g} {self.active_axes[self.trace_axes[key]].unit}".strip()
            lines.append(f"{self.variables[key][0]}  ·  {text}")
        self.readout.setText("\n".join(lines))
        self.readout.adjustSize()
        cursor = self.graph.mapFromScene(position)
        viewport = self.graph.viewport()
        x = max(0, min(cursor.x() + 12, viewport.width() - self.readout.width()))
        y = max(0, min(cursor.y() + 12, viewport.height() - self.readout.height()))
        self.readout.move(x, y)
        self.readout.show()
        self.readout.raise_()

    def color(self):
        item = self.list.currentItem()
        if item:
            value = QColorDialog.getColor(parent=self)
            if value.isValid():
                self.colors[item.data(Qt.ItemDataRole.UserRole)] = value
                self.write_setting(self.profile_key, self.profile())
                self.dirty = True
                self.invalidate()

    def export(self):
        if not self.export_button.isEnabled():
            return
        generation = self.view_generation
        name, _ = QFileDialog.getSaveFileName(self, self.tr("export_png"), "trend.png", "PNG (*.png)")
        if name and generation == self.view_generation and self.export_button.isEnabled():
            try:
                ImageExporter(self.graph.scene()).export(name)
            except (OSError, ValueError, RuntimeError) as exc:
                self.message.setText(str(exc))
                self.message.show()

    def close_worker(self):
        self.cancel_history()
        self.executor.shutdown(wait=True, cancel_futures=True)
        if self.peer is not None:
            self.peer.peer = None
            self.peer = None
        self.graph.cursor_moved.disconnect(self.hover)
        self.graph.clear_pointer()
        self.curves.clear()
        self.plots.clear()
