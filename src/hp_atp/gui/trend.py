from concurrent.futures import ThreadPoolExecutor
from csv import Error as CSVError
from datetime import datetime
from math import isfinite
from pathlib import Path
from threading import Event
from time import monotonic

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton,
    QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)
from pyqtgraph.exporters import ImageExporter

from hp_atp.acquisition.trend_buffer import TrendBuffer, read_history
from hp_atp.gui import theme


class TrendChart(pg.GraphicsLayoutWidget):
    """Overlay independent Y axes on one time axis."""

    cursor_moved = Signal(object, bool)
    maximize_requested = Signal()

    def __init__(self, time_label: str, *, compact=False) -> None:
        super().__init__()
        self.setBackground(theme.SURFACE)
        self.time_label = time_label
        self.compact = compact
        if compact:
            self.ci.setContentsMargins(3, 2, 3, 1)
        self.plot = None
        self.axes = {}
        self.guides = ()
        self.position = None
        self.has_data = False
        self.stability_regions = ()
        self.scene().sigMouseMoved.connect(self.move_cursor)

    def sizeHint(self) -> QSize:
        return QSize(480, 235)

    def add_axis(self, unit: str, color: str):
        if self.plot is None:
            self.plot = self.addPlot(axisItems={"bottom": pg.DateAxisItem()})
            if not self.compact:
                self.plot.setLabel("bottom", self.time_label, color=theme.MUTED)
            bottom = self.plot.getAxis("bottom")
            bottom.setTextPen(pg.mkPen(theme.MUTED))
            if self.compact:
                bottom.setHeight(21)
            self.plot.showGrid(x=True, y=True, alpha=0.35)
            self.plot.addLegend(labelTextColor=theme.TEXT, offset=(8, 8), labelTextSize="9pt")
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
            axis = self.plot.getAxis("left")
            if self.compact:
                axis.setWidth(62)
                self.plot.showAxis("right")
                right = self.plot.getAxis("right")
                right.setWidth(45)
                right.setStyle(showValues=False)
            pen = pg.mkPen(theme.MUTED, width=1, style=Qt.PenStyle.DashLine)
            self.guides = tuple(pg.InfiniteLine(angle=angle, pen=pen) for angle in (90, 0))
            for guide in self.guides:
                self.plot.addItem(guide, ignoreBounds=True)
                guide.setZValue(100)
                guide.hide()
        else:
            view = pg.ViewBox(enableMenu=False)
            view.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            view.setAcceptHoverEvents(False)
            self.scene().addItem(view)
            if len(self.axes) == 1:
                axis = self.plot.getAxis("right")
                axis.show()
            else:
                axis = pg.AxisItem("right")
                self.plot.layout.addItem(axis, 2, len(self.axes) + 1)
            axis.linkToView(view)
            view.setXLink(self.plot.getViewBox())
        axis.setLabel(unit, color=color)
        axis.setPen(pg.mkPen(color))
        axis.setTextPen(pg.mkPen(color))
        self.axes[unit] = (axis, view)
        self.align_axes()
        return view

    def show_stability_intervals(self, result, end):
        for region, start in zip(self.stability_regions, (result.valid_since, result.stable_since)):
            visible = start is not None and end is not None and end >= start
            if visible:
                region.setRegion((start, end))
            region.setVisible(visible)

    def align_axes(self) -> None:
        primary = self.plot.getViewBox()
        for _, view in self.axes.values():
            if view is not primary:
                view.setGeometry(primary.sceneBoundingRect())
                view.linkedViewChanged(primary, view.XAxis)

    def reset_plot(self) -> None:
        if self.plot is not None:
            primary = self.plot.getViewBox()
            primary.sigResized.disconnect(self.align_axes)
            for axis, view in self.axes.values():
                if view is not primary:
                    axis.unlinkFromView()
                    view.setXLink(None)
                    self.scene().removeItem(view)
        self.axes.clear()
        self.guides = ()
        self.stability_regions = ()
        self.plot = None
        self.has_data = False
        self.ci.clear()

    def set_populated_axes(self, units: set[str]) -> None:
        self.has_data = bool(units)
        for unit, (axis, _) in self.axes.items():
            axis.setStyle(showValues=unit in units)
        if self.plot is not None:
            self.plot.getAxis("bottom").setStyle(showValues=self.has_data)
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
    redraw_interval_s = 0.25

    def __init__(self, tr, variables, capacity=7201, *, initial=("high", "low"), compact=False, title="trend"):
        super().__init__()
        self.tr, self.variables = tr, variables
        self.buffer = TrendBuffer(capacity)
        self.history = None
        self.history_path = None
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trend-history")
        self.pending = None
        self.last_sample = None
        self.last_draw = float("-inf")
        self.rendered_revision = None
        self.view_generation = 0
        self.colors = {}
        self.y_ranges = {}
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
        self.plots = {}
        self.curves = {}

    def set_channels(self, keys):
        blocked = self.list.blockSignals(True)
        for row in range(self.list.count()):
            item = self.list.item(row)
            item.setCheckState(Qt.CheckState.Checked if item.data(Qt.ItemDataRole.UserRole) in keys
                               else Qt.CheckState.Unchecked)
        self.list.blockSignals(blocked)
        self.selection_changed()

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

    def update_references(self):
        for view, line in self.references:
            view.removeItem(line)
        self.references.clear()
        if self.history_path is not None:
            return
        for series, value, caption, color in self.reference_values:
            if series not in self.curves or value is None or not isfinite(value):
                continue
            _, unit, transform = self.variables[series]
            line = pg.InfiniteLine(pos=transform(value), angle=0, movable=False,
                                   pen=pg.mkPen(color, style=Qt.PenStyle.DashLine))
            line.setToolTip(caption)
            view = self.plots[unit]
            view.addItem(line, ignoreBounds=not self.include_references)
            self.references.append((view, line))

    def choose_channels(self) -> None:
        self.channel_picker.open()

    def configure_y_axes(self) -> None:
        units = list(dict.fromkeys(self.variables[key][1] for key in self.selected()))
        if not units:
            self.choose_channels()
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("trend_y_axes"))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(self.tr("trend_axis_auto_hint")))
        grid = QGridLayout()
        layout.addLayout(grid)
        for column, key in enumerate(("unit", "trend_axis_min", "trend_axis_max")):
            grid.addWidget(QLabel(self.tr(key)), 0, column)
        inputs = {}
        for row, unit in enumerate(units, 1):
            grid.addWidget(QLabel(unit or "—"), row, 0)
            inputs[unit] = tuple(QLineEdit(str(value)) if value is not None else QLineEdit()
                                 for value in self.y_ranges.get(unit, (None, None)))
            for column, field in enumerate(inputs[unit], 1):
                grid.addWidget(field, row, column)
        message = QLabel()
        layout.addWidget(message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(self.tr("plan_save"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self.tr("plan_cancel"))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def save() -> None:
            try:
                requested = {}
                for unit, fields in inputs.items():
                    lower, upper = (field.text().strip() for field in fields)
                    requested[unit] = (float(lower), float(upper)) if lower or upper else None
                self.set_y_ranges(requested)
            except ValueError:
                message.setText(self.tr("trend_axis_invalid"))
                return
            dialog.accept()

        buttons.accepted.connect(save)
        dialog.exec()
        dialog.deleteLater()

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

    def apply_y_ranges(self) -> None:
        for unit, view in self.plots.items():
            bounds = self.y_ranges.get(unit)
            view.setMouseEnabled(y=bounds is None)
            if bounds is None:
                view.enableAutoRange(axis="y")
            else:
                view.setYRange(*bounds, padding=0)

    def invalidate(self):
        self.rendered_revision = None
        self.view_generation += 1
        self.export_button.setEnabled(False)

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
        for curve in self.curves.values():
            curve.setData([], [])
        if self.graph.plot is not None:
            self.graph.plot.enableAutoRange(axis="x")
        self.graph.set_populated_axes(set())
        self.readout.hide()
        self.empty.setVisible(True)

    def clear_live_data(self) -> None:
        self.buffer = TrendBuffer(self.buffer.capacity)
        self.last_sample = None
        if self.history_path is None:
            self.clear_view()

    def cancel_history(self) -> None:
        if self.pending:
            cancel, future = self.pending
            cancel.set()
            future.cancel()

    def selected(self):
        return [self.list.item(index).data(Qt.ItemDataRole.UserRole) for index in range(self.list.count())
                if self.list.item(index).checkState() == Qt.CheckState.Checked]

    def selection_changed(self):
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

    def register_measurements(self, items):
        from hp_atp.acquisition.circuit_readings import UNITS

        registered = {item.id: item for item in items}
        for row in reversed(range(self.list.count())):
            entry = self.list.item(row)
            key = entry.data(Qt.ItemDataRole.UserRole)
            if key.startswith("measurement:"):
                self.variables.pop(key, None)
                self.list.takeItem(row)
        for item in registered.values():
            key = f"measurement:{item.id}"
            unit, scale, offset = UNITS.get(item.display_unit, (item.unit, 1, 0))
            if unit != item.unit:
                scale, offset = 1, 0
            self.variables[key] = (item.name, item.display_unit or item.unit,
                                   lambda value, s=scale, o=offset: (value - o) / s)
            entry = QListWidgetItem(item.name)
            entry.setData(Qt.ItemDataRole.UserRole, key)
            entry.setCheckState(Qt.CheckState.Unchecked)
            self.list.addItem(entry)

    def capture_registry(self, frame, now):
        for key, point in frame.items():
            self.buffer.append(f"measurement:{key}", now.timestamp(),
                               point.value_si if point.valid else float("nan"))

    def capture(self, session, points=None):
        points = session.measurements if points is None else points
        stamp = next((point.timestamp for point in points.values()), None)
        if stamp is not None and stamp != self.last_sample:
            self.last_sample = stamp
            for key, point in points.items():
                value = point.value_si if point.valid and point.value_si is not None else float("nan")
                self.buffer.append(key, stamp.timestamp(), value)
            feedback, setpoints = session.feedback, session.setpoints
            for key in session.config.actuators:
                self.buffer.append(f"set_{key}", stamp.timestamp(), float(setpoints.get(key, float("nan"))))
                self.buffer.append(f"fb_{key}", stamp.timestamp(), feedback.get(key, float("nan")))
        self.poll_history()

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
            self.graph.reset_plot()
            self.plots, self.curves = {}, {}
            for index, key in enumerate(self.selected()):
                label, unit, _ = self.variables[key]
                color = self.colors.get(key, theme.CURVES[index % len(theme.CURVES)])
                if unit not in self.plots:
                    view = self.graph.add_axis(unit, color)
                    if not self.plots:
                        view.sigRangeChangedManually.connect(lambda _: self.scroll.setChecked(False))
                        view.sigXRangeChanged.connect(self.sync_range)
                    self.plots[unit] = view
                curve = pg.PlotDataItem(name=label, pen=pg.mkPen(color, width=1.8))
                self.plots[unit].addItem(curve)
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
            transform = self.variables[key][2]
            times, values = series.display_data(key, since)
            display = np.fromiter(map(transform, values), dtype=float, count=len(values))
            if np.isfinite(display).any():
                populated_units.add(self.variables[key][1])
            curve.setData(times, display, connect="finite", symbol="o" if len(display) == 1 and np.isfinite(display[0]) else None, symbolSize=4)
        if self.graph.plot is not None and self.scroll.isChecked() and newest:
            if span:
                self.graph.plot.setXRange(since, newest + 0.5, padding=0)
            else:
                first = min((times.min() for curve in self.curves.values()
                             if (times := curve.getData()[0]) is not None and len(times)), default=newest)
                self.graph.plot.setXRange(min(first, newest - 0.5), newest + 0.5, padding=0)
        self.rendered_revision = series.revision
        self.last_draw = now
        self.graph.set_populated_axes(populated_units)
        self.export_button.setEnabled(bool(populated_units))
        self.empty.setVisible(not populated_units)

    def primary_value_at(self, stamp):
        if stamp is None or self.graph.plot is None:
            return None
        primary = self.graph.plot.getViewBox()
        for key, curve in self.curves.items():
            if self.plots[self.variables[key][1]] is not primary:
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
        for key, curve in self.curves.items():
            times, values = curve.getData()
            text = "—"
            if times is not None and len(times) and times.min() <= stamp <= times.max() + 0.5:
                value = values[np.argmin(np.abs(times - stamp))]
                if isfinite(value):
                    text = f"{value:.6g} {self.variables[key][1]}".strip()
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
        self.graph.reset_plot()
        self.curves.clear()
        self.plots.clear()
