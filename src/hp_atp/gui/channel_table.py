"""Sortable channel presentation with stable source rows and selection."""

from PySide6.QtCore import QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor, QFont, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView

from hp_atp.gui import theme
from hp_atp.gui.components import change_display, configure_table

SORT_VALUE = Qt.ItemDataRole.UserRole + 1
CHANGE_RATE = SORT_VALUE + 1
NUMBER_COLUMNS = (3, 4)


GROUP = CHANGE_RATE + 1
FAVORITE = GROUP + 1


class ChannelSummaryModel(QSortFilterProxyModel):
    def __init__(self, tr, parent=None):
        super().__init__(parent)
        self.headers = tuple(tr(key) for key in ("channel", "measurement_value", "unit", "measurement_change", "status"))
        self.query = self.group = ""
        self.combined = False
        self.favorites_only = False
        self.setSortRole(SORT_VALUE)
        self.setDynamicSortFilter(False)

    def combine_units(self, value):
        if self.combined == value:
            return
        self.combined = value
        if self.rowCount():
            self.dataChanged.emit(self.index(0, 1), self.index(self.rowCount() - 1, 1),
                                  [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole])

    def set_favorites_only(self, value):
        if self.favorites_only == value:
            return
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self.favorites_only = value
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self.favorites_only = value
            self.invalidateFilter()

    def set_filters(self, query, group):
        if hasattr(self, "endFilterChange"):
            self.beginFilterChange()
            self.query, self.group = query.strip().casefold(), group
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self.query, self.group = query.strip().casefold(), group
            self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        source = self.sourceModel()
        name = source.index(row, 1, parent)
        if self.favorites_only and not name.data(FAVORITE):
            return False
        group = name.data(GROUP) or ""
        return (not self.group or group == self.group) and self.query in f"{name.data()} {group}".casefold()

    def filterAcceptsColumn(self, source_column, source_parent):
        return source_column in (1, 2, 4, 5, 6)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.column() == 1 and role == Qt.ItemDataRole.FontRole and self.data(index, FAVORITE):
            font = QFont()
            font.setBold(True)
            return font
        if index.column() == 3:
            rate = super().data(index, CHANGE_RATE)
            if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ForegroundRole):
                text, color = change_display(rate)
                return text if role == Qt.ItemDataRole.DisplayRole else QColor(color)
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        # The hidden source column contains the provenance description, not a unit.
        if index.column() in (1, 2):
            source = self.sourceModel()
            row = self.mapToSource(index).row()
            value = source.index(row, 4 if index.column() == 1 else 5)
            if index.column() == 1 and self.combined and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
                number, unit = value.data(), source.index(row, 5).data()
                display = f"{number} {unit}" if number and number != "—" and unit and unit != "1" else number
                if role == Qt.ItemDataRole.ToolTipRole:
                    return "\n".join(filter(None, (display, value.data(role))))
                return display
            return value.data(role)
        return super().data(index, role)

    def lessThan(self, left, right):
        column = {2: 4, 4: 5}.get(left.column(), left.column())
        source = self.sourceModel()
        if left.column() == 5:
            lhs, rhs = left.data(CHANGE_RATE), right.data(CHANGE_RATE)
            return (float("-inf") if lhs is None else lhs) < (float("-inf") if rhs is None else rhs)
        return super().lessThan(source.index(left.row(), column), source.index(right.row(), column))


class ChannelTable(QTableView):
    columns = ("row_number", "channel", "data_kind", "raw_reading", "current_value", "unit", "status")

    def __init__(self, tr) -> None:
        super().__init__()
        self.source = QStandardItemModel(self)
        self.source.setHorizontalHeaderLabels([tr(key) for key in self.columns])
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.source)
        self.proxy.setSortRole(SORT_VALUE)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.proxy.setSortCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.proxy.setFilterKeyColumn(-1)
        self.proxy.setDynamicSortFilter(False)
        self.setModel(self.proxy)
        configure_table(self)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setWordWrap(False)
        self.setSortingEnabled(True)
        header = self.horizontalHeader()
        header.setSortIndicatorClearable(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((44, 140, 82, 125, 88, 73, 140)):
            self.setColumnWidth(column, width)
        self.restore_order()

    def restore_order(self) -> None:
        self.sortByColumn(-1, Qt.SortOrder.AscendingOrder)

    def set_filter(self, text: str) -> None:
        self.proxy.setFilterFixedString(text.strip())

    def selected_source_rows(self) -> list[int]:
        return [self.proxy.mapToSource(row).row() for row in self.selectionModel().selectedRows()]

    def current_source_row(self) -> int:
        return self.proxy.mapToSource(self.currentIndex()).row()

    def select_source_row(self, row: int) -> None:
        index = self.proxy.mapFromSource(self.source.index(row, 0))
        if index.isValid():
            self.selectRow(index.row())

    def set_rows(self, rows: list[tuple[str, str]]) -> None:
        self.source.removeRows(0, self.source.rowCount())
        numeric_font = theme.number_font()
        for row, (name, kind) in enumerate(rows, 1):
            items = [QStandardItem(value) for value in (str(row), name, kind, "", "", "", "")]
            for item in items:
                item.setData(item.text(), SORT_VALUE)
            items[1].setToolTip(name)
            items[0].setData(row, SORT_VALUE)
            items[0].setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            for column in NUMBER_COLUMNS:
                items[column].setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                items[column].setFont(numeric_font)
            self.source.appendRow(items)

    def update_reading(self, row: int, raw: str, current: str, unit: str, status: str, tone: str,
                       rate: float | None = None, *, detail_status: str | None = None) -> None:
        for column, value in enumerate((raw, current, unit, status), 3):
            item = self.source.item(row, column)
            if item.text() != value:
                item.setText(value)
                sort_value = value
                if column in NUMBER_COLUMNS:
                    sort_value = float("-inf") if value in ("", "—", "N/A") else float(value.split()[0])
                item.setData(sort_value, SORT_VALUE)
        if self.source.item(row, 5).data(CHANGE_RATE) != rate:
            self.source.item(row, 5).setData(rate, CHANGE_RATE)
        indicator = self.source.item(row, 6)
        ink, bg = theme.TONES[tone]
        color = QColor(ink)
        background = QColor(bg) if tone in ("danger", "warning") else QColor(Qt.GlobalColor.transparent)
        if indicator.background().color() != background:
            indicator.setBackground(background)
        if indicator.foreground().color() != color:
            indicator.setForeground(color)
        for column in (4, 6):
            item = self.source.item(row, column)
            tooltip = detail_status if detail_status is not None else status
            if item.toolTip() != tooltip:
                item.setToolTip(tooltip)
        raw_item = self.source.item(row, 3)
        if raw_item.toolTip() != raw:
            raw_item.setToolTip(raw)
