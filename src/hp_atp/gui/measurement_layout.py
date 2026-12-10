"""Measurement table layout shared by the dashboard's column panes."""

import json

from PySide6.QtCore import QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QHeaderView, QHBoxLayout, QStyleOptionViewItem, QTableView, QWidget

from hp_atp.gui.components import configure_table


class MeasurementPartition(QSortFilterProxyModel):
    def __init__(self, source, parent):
        super().__init__(parent)
        self.column, self.count = 0, 1
        self.source_count = -1
        self.setSourceModel(source)

    def filterAcceptsRow(self, row, _parent):
        # Preserve the shared sort order when reading down each pane.
        size = (self.sourceModel().rowCount() + self.count - 1) // self.count
        return self.column * size <= row < (self.column + 1) * size

    def set_partition(self, column, count, force=False):
        rows = self.sourceModel().rowCount()
        if force or (self.column, self.count, self.source_count) != (column, count, rows):
            self.column, self.count, self.source_count = column, count, rows
            self.invalidate()


class MeasurementLayout(QWidget):
    details_requested = Signal(object)
    context_requested = Signal(object, object)

    def __init__(self, tr, summary, preferences, parent=None):
        super().__init__(parent)
        self.tr, self.summary, self.preferences = tr, summary, preferences
        self.density = preferences.value("measurements/density", "compact", type=str)
        self.mode = preferences.value("measurements/layout", "auto", type=str)
        self.combined = preferences.value("measurements/combined", True, type=bool)
        stored_widths = self.read_json("measurements/widths", {})
        self.widths = {int(key): value for key, value in stored_widths.items()
                       if key in {"0", "1", "2", "3", "4"} and type(value) is int and 24 <= value <= 1400}
        self.hidden = {col for col in self.read_json("measurements/hidden", [])
                       if type(col) is int and col in range(1, 5)}
        self.summary.combine_units(self.combined)
        self.pane_layout = QHBoxLayout(self)
        self.pane_layout.setContentsMargins(0, 0, 0, 0)
        self.pane_layout.setSpacing(3)
        self.views, self.partitions = [], []
        self.pane_count = 0
        self.sort_column, self.sort_order = -1, Qt.SortOrder.AscendingOrder
        self.applying = False
        self.create_pane()
        self.refresh_timer = QTimer(self, interval=200, singleShot=True)
        self.refresh_timer.timeout.connect(self.refresh)
        self.refresh()

    def read_json(self, key, default):
        try:
            value = json.loads(self.preferences.value(key, "", type=str))
        except (TypeError, ValueError):
            return default
        return value if isinstance(value, type(default)) else default

    def settings_menu(self, menu):
        tr = self.tr
        groups = []
        for title, options, current, callback in (
            ("measurement_density", ("compact", "standard"), self.density, self.set_density),
            ("measurement_layout", ("single", "double", "auto"), self.mode, self.set_mode),
        ):
            subsection = menu.addMenu(tr(title))
            group = QActionGroup(subsection)
            groups.append((group, options, title))
            for key in options:
                action = subsection.addAction(tr(f"measurement_{key}"))
                action.setCheckable(True)
                action.setChecked(key == current)
                group.addAction(action)
                action.triggered.connect(lambda checked, value=key, apply=callback: apply(value) if checked else None)
        combined = menu.addAction(tr("measurement_combine_unit"))
        combined.setCheckable(True)
        combined.setChecked(self.combined)
        combined.toggled.connect(self.set_combined)
        columns = menu.addMenu(tr("measurement_visible_columns"))
        for column, label in enumerate(self.summary.headers[1:], 1):
            action = columns.addAction(label)
            action.setCheckable(True)
            action.setChecked(column not in self.hidden)
            if column == 2:
                action.setEnabled(not self.combined)
            action.toggled.connect(lambda checked, index=column: self.set_column_visible(index, checked))
        menu.addAction(tr("measurement_auto_width"), self.reset_widths)
        menu.addAction(tr("measurement_default_order"), lambda: self.sort(-1))
        # The same settings menu can also be opened from any table header.
        menu.aboutToShow.connect(lambda: self.sync_menu(combined, columns, groups))

    def sync_menu(self, combined, columns, groups):
        old = combined.blockSignals(True)
        combined.setChecked(self.combined)
        combined.blockSignals(old)
        for column, action in enumerate(columns.actions(), 1):
            old = action.blockSignals(True)
            action.setChecked(column not in self.hidden)
            if column == 2:
                action.setEnabled(not self.combined)
            action.blockSignals(old)
        for group, options, title in groups:
            current = self.density if title == "measurement_density" else self.mode
            for key, action in zip(options, group.actions(), strict=True):
                old = action.blockSignals(True)
                action.setChecked(key == current)
                action.blockSignals(old)

    def set_density(self, value):
        self.density = value
        self.preferences.setValue("measurements/density", value)
        self.refresh()

    def set_mode(self, value):
        self.mode = value
        self.preferences.setValue("measurements/layout", value)
        self.refresh()

    def set_combined(self, value):
        self.combined = value
        self.preferences.setValue("measurements/combined", value)
        self.summary.combine_units(value)
        self.refresh()

    def set_column_visible(self, column, visible):
        (self.hidden.discard if visible else self.hidden.add)(column)
        self.preferences.setValue("measurements/hidden", json.dumps(sorted(self.hidden)))
        self.refresh()

    def reset_widths(self):
        self.widths.clear()
        self.preferences.remove("measurements/widths")
        self.refresh()

    def create_pane(self):
        view = QTableView()
        view.setObjectName("measurementTable")
        configure_table(view)
        view.setWordWrap(False)
        view.setMinimumSize(90, 80)
        header = view.horizontalHeader()
        header.setMinimumSectionSize(24)
        header.setSectionsClickable(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.sectionClicked.connect(self.sort)
        header.sectionResized.connect(lambda index, _, width: self.save_width(index, width))
        view.doubleClicked.connect(self.details_requested.emit)
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(lambda pos: self.context_requested.emit(view, pos))
        self.pane_layout.addWidget(view, 1)
        self.views.append(view)
        self.partitions.append(MeasurementPartition(self.summary, view))
        return view

    def save_width(self, column, width):
        if self.applying or width < 24:
            return
        self.widths[column] = width
        self.preferences.setValue("measurements/widths", json.dumps(self.widths))
        self.request_refresh()

    def sort(self, column):
        self.sort_order = (Qt.SortOrder.DescendingOrder
                           if self.sort_column == column and self.sort_order == Qt.SortOrder.AscendingOrder
                           else Qt.SortOrder.AscendingOrder)
        self.sort_column = column
        self.summary.sort(column, self.sort_order)
        self.refresh(repartition=True)

    def request_refresh(self):
        if not self.refresh_timer.isActive():
            self.refresh_timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "refresh_timer"):
            self.request_refresh()

    def auto_widths(self):
        view = self.views[0]
        option = QStyleOptionViewItem()
        option.initFrom(view)
        option.font = view.font()
        option.fontMetrics = view.fontMetrics()
        option.widget = view
        header_metrics = view.horizontalHeader().fontMetrics()
        limits = ((67, 190), (85 if self.combined else 50, 180), (42, 100), (40, 105), (36, 115))
        widths = []
        for column, (minimum, maximum) in enumerate(limits):
            if column in self.widths:
                widths.append(self.widths[column])
                continue
            width = header_metrics.horizontalAdvance(self.summary.headers[column]) + 14
            for row in range(self.summary.rowCount()):
                index = self.summary.index(row, column)
                width = max(width, view.itemDelegateForIndex(index).sizeHint(option, index).width() + 2)
            widths.append(max(minimum, min(maximum, width)))
        return widths

    def refresh(self, repartition=False):
        compact = self.density == "compact"
        self.apply_density(self.views[0], compact)
        widths = self.auto_widths()
        hidden = self.hidden | ({2} if self.combined else set())
        footprint = sum(width for col, width in enumerate(widths) if col not in hidden) + 14
        count = {"single": 1, "double": 2}.get(self.mode)
        if count is None:
            count = max(1, self.width() // (footprint + self.pane_layout.spacing()))
        while count > len(self.views):
            self.create_pane()
        changed = self.pane_count != count
        self.pane_count = count
        self.applying = True
        try:
            for index, (view, model) in enumerate(zip(self.views, self.partitions, strict=True)):
                view.setVisible(index < count)
                if index >= count:
                    # Drop the partition's model so hidden panes don't keep rebuilding.
                    if view.model() is not None:
                        view.setModel(None)
                    continue
                if changed or view.model() is None:
                    view.setModel(self.summary if count == 1 else model)
                if count > 1:
                    model.set_partition(index, count, repartition)
                metrics = view.fontMetrics()
                height = max(19, metrics.height() + 2) if compact else max(24, metrics.height() + 7)
                view.verticalHeader().setDefaultSectionSize(height)
                header = view.horizontalHeader()
                header_font = header.fontMetrics().height()
                header.setFixedHeight(max(20, header_font + 4) if compact else max(24, header_font + 9))
                header.setSortIndicatorShown(self.sort_column >= 0)
                if self.sort_column >= 0:
                    header.setSortIndicator(self.sort_column, self.sort_order)
                self.apply_density(view, compact)
                for column, width in enumerate(widths):
                    view.setColumnHidden(column, column in hidden)
                    if column not in hidden and width != view.columnWidth(column):
                        view.setColumnWidth(column, width)
        finally:
            self.applying = False

    @staticmethod
    def apply_density(view, compact):
        standard = not compact
        if view.property("standardDensity") != standard:
            view.setProperty("standardDensity", standard)
            view.style().unpolish(view)
            view.style().polish(view)
