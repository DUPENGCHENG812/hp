"""Configurable overview composed of live data rows and status tiles."""

from collections.abc import Callable
from datetime import UTC, datetime
from math import isfinite

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFrame, QGridLayout, QHeaderView,
    QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QTableView, QTabWidget, QVBoxLayout, QWidget,
)

from hp_atp.acquisition.circuit_readings import UNITS
from hp_atp.gui import theme
from hp_atp.gui.channel_table import ChannelSummaryModel, ChannelTable
from hp_atp.gui.circuit import scrollable
from hp_atp.gui.circuit_ph import CircuitPH
from hp_atp.gui.components import MetricCard, SectionHeader, StatusCard, configure_table
from hp_atp.gui.home_cards import ACTUATORS, DEFAULT_HEIGHTS, FANS, SECTIONS, ActuatorCard, LayoutDialog
from hp_atp.gui.thermo import metric_display_units
from hp_atp.gui.trend import TrendPage
from hp_atp.models.circuit_analysis import PointDefinition, formula_variable, sensor_variable

# Presentation of the calculations implemented in thermodynamics.cycle.analyze.
BUILTIN_DETAILS = {
    "te": ("Tₛₐₜ(Pₗ, x=1)", ("low",)),
    "tc": ("Tₛₐₜ(Pₕ, x=0)", ("high",)),
    "sh": ("Tₛᵤ꜀ − Tₛₐₜ(Pₗ, x=1)", ("low", "suction")),
    "sc": ("Tₛₐₜ(Pₕ, x=0) − Tₕₓ,ₒᵤₜ", ("high", "hx_out")),
    "ratio": ("Pₕ / Pₗ", ("high", "low")),
    "efficiency": ("Δhᵢₛₑₙₜᵣₒₚᵢ꜀ / Δhₐ꜀ₜᵤₐₗ", ("high", "low", "suction", "discharge")),
    "quality": ("x(Pₗ, hₑₑᵥ,ᵢₙ)", ("low", "high", "eev_in")),
    "heating": ("ṁ × (h꜀ₒₘₚ,ₒᵤₜ − hₕₓ,ₒᵤₜ)", ("high", "discharge", "hx_out", "flow")),
    "cooling": ("ṁ × (hₑᵥₐₚ,ₒᵤₜ − hₑₑᵥ,ₒᵤₜ)", ("low", "high", "evap_out", "eev_in", "flow")),
    "heating_cop": ("Qₕ / Pₑₗ", ("high", "discharge", "hx_out", "flow", "power")),
    "cooling_cop": ("Q꜀ / Pₑₗ", ("low", "high", "evap_out", "eev_in", "flow", "power")),
    "balance": ("Qₕ − Q꜀ − ṁ × Δh꜀ₒₘₚ", ("high", "low", "discharge", "suction", "hx_out", "evap_out", "eev_in", "flow")),
    "approach": ("T₁ − T₂", ()),
}
STATUS_KEYS = ("status", "connection", "record", "alarm")


class HomePage(QWidget):
    def __init__(self, tr: Callable[[str], str], channels,
                 trend: TrendPage, open_connections: Callable[[], None],
                 configure_analysis=None, *, status_actions=None, describe_device=None, edit_limit=None,
                 layout_path=None, actuators=None, submit=None):
        super().__init__()
        self.tr_key, self.channels = tr, channels
        self.open_connections = open_connections
        self.status_actions = status_actions or {}
        self.status_buttons = {}
        self.status_details = {}
        self.diagram = None
        self.describe_device = describe_device or (lambda binding: binding.source)
        self.entries = {}
        self.configure_analysis, self.edit_limit = configure_analysis, edit_limit
        self.rows = {}
        self.details_row = None
        self.row_ids = []
        self.icon_values = {}
        self.status_columns = 0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        content = QWidget()
        self.scroll = scrollable(content)
        outer.addWidget(self.scroll)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(theme.PAGE_MARGIN, 10, theme.PAGE_MARGIN, 10)
        layout.setSpacing(8)
        self.icons = QGridLayout()
        self.icons.setSpacing(theme.GAP)
        layout.addLayout(self.icons)
        self.preferences = QSettings(str(layout_path), QSettings.Format.IniFormat)
        self.section_order = self.read_order("home/sections", SECTIONS)
        self.actuator_order = self.read_order("home/actuators", ACTUATORS)
        self.card_heights = {}
        for key, default in DEFAULT_HEIGHTS.items():
            try:
                value = self.preferences.value(f"home/height/{key}", default, type=int)
            except (TypeError, ValueError):
                value = default
            self.card_heights[key] = min(1400, max(260 if key == "ph" else 220, value))
        self.stacked = self.preferences.value("home/stack_charts", False, type=bool)
        self.airflow_formulas = {}
        for key in FANS:
            expression = self.preferences.value(f"home/airflow/{key}", "", type=str)
            try:
                if expression:
                    formula = Formula(key, expression, "m³/h")
                    if formula.names == {"rpm"}:
                        self.airflow_formulas[key] = formula
            except ValueError:
                continue

        workspace = QWidget()
        self.workspace_scroll = scrollable(workspace)
        outer.addWidget(self.workspace_scroll, 1)
        self.workspace = QVBoxLayout(workspace)
        self.workspace.setContentsMargins(theme.PAGE_MARGIN, 0, theme.PAGE_MARGIN, 10)
        self.workspace.setSpacing(theme.GAP)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel(tr("control_mode")))
        self.control_modes = QComboBox()
        self.control_modes.setAccessibleName(tr("control_mode"))
        self.control_modes.addItem(tr("manual"), "manual")
        self.control_modes.addItem(tr("automatic_control"), "automatic")
        toolbar.addWidget(self.control_modes)
        toolbar.addStretch(1)
        layout_button = QPushButton(tr("home_layout"))
        layout_button.clicked.connect(self.configure_layout)
        toolbar.addWidget(layout_button)
        self.workspace.addLayout(toolbar)

        actuator_panel = QWidget()
        actuator_layout = QVBoxLayout(actuator_panel)
        actuator_layout.setContentsMargins(0, 0, 0, 0)
        actuator_layout.addWidget(SectionHeader(tr("home_actuators")))
        self.actuator_row = QHBoxLayout()
        actuator_layout.addLayout(self.actuator_row)
        self.actuator_cards = {key: ActuatorCard(tr, key, (actuators or {}).get(key), submit)
                               for key in ACTUATORS}

        panel = QFrame()
        panel.setObjectName("panel")
        measurements = QVBoxLayout(panel)
        measurements.setContentsMargins(8, 6, 8, 8)
        measurements.setSpacing(5)
        titles = QHBoxLayout()
        titles.addWidget(SectionHeader(tr("measure")), 1)
        if configure_analysis:
            configure = QPushButton(tr("monitor_select"))
            configure.clicked.connect(lambda: configure_analysis())
            titles.addWidget(configure)
        measurements.addLayout(titles)
        self.table = ChannelTable(tr)
        self.measurement_details = QDialog(self)
        self.measurement_details.resize(595, 360)
        details = QVBoxLayout(self.measurement_details)
        self.detail_text = QPlainTextEdit()
        self.detail_text.setReadOnly(True)
        details.addWidget(self.detail_text)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.button(QDialogButtonBox.StandardButton.Close).setText(tr("measurement_details_close"))
        close.rejected.connect(self.measurement_details.reject)
        if configure_analysis:
            edit_formula = close.addButton(tr("analysis_formulas"), QDialogButtonBox.ButtonRole.ActionRole)
            edit_formula.clicked.connect(lambda: configure_analysis(self.details_row))
        if edit_limit:
            limit = close.addButton(tr("monitor_limits"), QDialogButtonBox.ButtonRole.ActionRole)
            limit.clicked.connect(lambda: edit_limit(self.details_row))
        details.addWidget(close)

        self.summary_model = ChannelSummaryModel(tr, self)
        self.summary_model.setSourceModel(self.table.source)
        self.measurement_views = []
        self.measurement_summary = self.measurement_view()
        measurements.addWidget(self.measurement_summary, 1)
        self.metrics = QGridLayout()
        self.metrics.setSpacing(theme.GAP)
        measurements.addLayout(self.metrics)
        self.metric_cards = {}
        self.charts = QTabWidget()
        self.trend = trend
        self.circuit_ph = CircuitPH(tr)
        self.sections = {"actuators": actuator_panel, "measurements": panel,
                         "trend": self.chart_panel("trend"), "ph": self.chart_panel("analysis_ph")}
        self.narrow = False
        self.rebuild()
        self.apply_layout()

    def read_order(self, key, defaults):
        value = self.preferences.value(key, "", type=str).split(",")
        return tuple(dict.fromkeys(key for key in (*value, *defaults) if key in defaults))

    def chart_panel(self, title):
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.addWidget(SectionHeader(self.tr_key(title)))
        return panel

    def apply_layout(self):
        while self.actuator_row.count():
            self.actuator_row.takeAt(0)
        for key in self.actuator_order:
            self.actuator_row.addWidget(self.actuator_cards[key], 1)
        while self.workspace.count() > 1:
            widget = self.workspace.takeAt(1).widget()
            if widget is not None:
                widget.hide()

        while self.charts.count():
            self.charts.removeTab(0)
        for key, chart in (("trend", self.trend), ("ph", self.circuit_ph)):
            self.sections[key].layout().removeWidget(chart)
        if self.stacked:
            charts = {"trend": (self.trend, "trend"), "ph": (self.circuit_ph, "analysis_ph")}
            for key in self.section_order:
                if key in charts:
                    chart, title = charts[key]
                    self.charts.addTab(chart, self.tr_key(title))
            self.charts.setMinimumHeight(max(self.card_heights["trend"], self.card_heights["ph"]))
        else:
            self.sections["trend"].layout().addWidget(self.trend, 1)
            self.sections["ph"].layout().addWidget(self.circuit_ph, 1)
        stack_added = False
        for key in self.section_order:
            if self.stacked and key in ("trend", "ph"):
                if not stack_added:
                    self.workspace.addWidget(self.charts)
                    self.charts.show()
                    stack_added = True
                continue
            widget = self.sections[key]
            if key in self.card_heights:
                widget.setMinimumHeight(self.card_heights[key])
            self.workspace.addWidget(widget)
            widget.show()
        if not self.stacked:
            self.trend.show()
            self.circuit_ph.show()
        self.workspace.addStretch(1)

    def configure_layout(self):
        dialog = LayoutDialog(self.tr_key, self.section_order, self.actuator_order, self.card_heights,
                              self.stacked, self.airflow_formulas, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.section_order = dialog.order(dialog.sections)
            self.actuator_order = dialog.order(dialog.actuators)
            self.stacked = dialog.stacked.isChecked()
            self.card_heights = {key: spin.value() for key, spin in dialog.heights.items()}
            self.airflow_formulas = dialog.result_formulas
            self.preferences.setValue("home/sections", ",".join(self.section_order))
            self.preferences.setValue("home/actuators", ",".join(self.actuator_order))
            self.preferences.setValue("home/stack_charts", self.stacked)
            for key, value in self.card_heights.items():
                self.preferences.setValue(f"home/height/{key}", value)
            for key in FANS:
                formula = self.airflow_formulas.get(key)
                self.preferences.setValue(f"home/airflow/{key}", formula.expression if formula else "")
            self.preferences.sync()
            self.apply_layout()
        dialog.deleteLater()

    def show_trend(self):
        if self.stacked:
            self.charts.setCurrentWidget(self.trend)
        self.workspace_scroll.ensureWidgetVisible(self.charts if self.stacked else self.sections["trend"])

    def update_actuators(self, feedback, *, manual, enabled, targets=None, source="SIMULATED"):
        for key, card in self.actuator_cards.items():
            card.update_feedback(feedback.get(key), manual, enabled, self.airflow_formulas.get(key),
                                 target=(targets or {}).get(key), source=source)

    def measurement_view(self):
        view = QTableView()
        view.setModel(self.summary_model)
        configure_table(view)
        view.verticalHeader().setDefaultSectionSize(30)
        view.setWordWrap(False)
        view.setMinimumHeight(85)
        header = view.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.summary_model.action_column, QHeaderView.ResizeMode.Fixed)
        view.doubleClicked.connect(lambda index: self.show_measurement_details(index.row()))
        self.measurement_views.append(view)
        return view

    def show_measurement_details(self, row):
        self.details_row = self.row_ids[row]
        self.update_details()
        self.measurement_details.open()

    def update_details(self):
        entry = self.entries.get(self.details_row)
        if entry is None:
            self.measurement_details.close()
            return
        name = entry[1]
        self.measurement_details.setWindowTitle(f"{self.tr_key('measurement_details')} · {name}")
        details = list(self.rows.get(self.details_row, ()))
        rule = next((rule for rule in self.diagram.analysis.monitor_limits if rule.key == self.details_row), None)
        if rule:
            details.append(("monitor_limits", f"{rule.lower if rule.lower is not None else '—'} / "
                            f"{rule.upper if rule.upper is not None else '—'} · {self.tr_key(rule.action)}"))
        text = "\n".join(
            f"{self.tr_key(key)}  {self.describe_device(value) if key == 'connection' else value}"
            for key, value in details
        )
        if self.detail_text.toPlainText() != text:
            self.detail_text.setPlainText(text)

    def set_circuit(self, diagram, node_name):
        self.diagram = diagram
        self.entries = {}
        self.rows.clear()
        if diagram:
            self.entries.update((f"measurement:{node.id}", ("measurement", node_name(node), node))
                                for node in diagram.layout.nodes if node.sensor and node.id not in diagram.analysis.hidden_sensors)
            self.entries.update((f"formula:{item.key}", ("metric", item.name, item))
                                for item in diagram.analysis.formulas if item.show_in_measurements)
            self.entries.update((f"enthalpy:{item.key}", ("metric", f"{item.name} · {self.tr_key('enthalpy')}", item))
                                for item in diagram.analysis.points if item.show_enthalpy)
            self.entries.update((f"metric:{key}", ("metric", self.tr_key(key), key))
                                for key in dict.fromkeys(diagram.analysis.displayed_metrics))
        for card in self.metric_cards.values():
            card.deleteLater()
        self.metric_cards = {key: MetricCard(name, self.tr_key(kind))
                             for key, (kind, name, _) in self.entries.items() if kind == "metric"}
        self.arrange_cards()
        self.rebuild_measurements()
        self.update_details()
        self.fit_overview()

    def rebuild_measurements(self):
        self.row_ids = list(self.entries)
        self.table.set_rows([(name, self.tr_key(kind)) for kind, name, _ in self.entries.values()])
        for view in self.measurement_views:
            width = 0
            for row, key in enumerate(self.row_ids):
                caption = self.tr_key("measurement_details")
                button = QPushButton(caption)
                button.setObjectName("measurementRowDetails")
                button.setAccessibleName(f"{caption} · {self.entries[key][1]}")
                button.ensurePolished()
                button.setMinimumSize(button.sizeHint().width(), 24)
                button.clicked.connect(lambda _checked, row=row: self.show_measurement_details(row))
                column = self.summary_model.action_column
                view.setIndexWidget(self.summary_model.index(row, column), button)
                width = max(width, button.minimumWidth() + 12)
            if width:
                view.setColumnWidth(self.summary_model.action_column, width)

    def update_circuit_metrics(self, frame, formulas, points, cycle, reading_service):
        now = datetime.now(UTC)
        tr = self.tr_key
        names = {sensor_variable(item.id): name for kind, name, item in self.entries.values()
                 if kind == "measurement"}
        if self.diagram:
            names.update(("h_" + point.key, point.name) for point in self.diagram.analysis.points)
            names.update((formula_variable(item.key), item.name) for item in self.diagram.analysis.formulas)
            names.update(("m_" + key, tr(key)) for key in BUILTIN_DETAILS)
        for row, key in enumerate(self.row_ids):
            kind, name, item = self.entries[key]
            raw, value, stamp = "—", None, None
            details = [("channel", name)]
            if kind == "measurement":
                binding = item.sensor
                reading = frame.get(item.id)
                source = str(reading.source) if reading else "MEASURED"
                unit = reading_service.sensor_unit(item)
                channel = self.channels.get(binding.display_channel)
                display = channel if channel and channel.unit_si == unit else None
                preferred = getattr(item, "display_unit", "")
                conversion_to_si = UNITS.get(preferred)
                custom_display = conversion_to_si if conversion_to_si and conversion_to_si[0] == unit else None
                if reading is not None:
                    stamp = reading.timestamp
                    if reading.valid:
                        value = reading.value_si
                        if custom_display:
                            value = (value - custom_display[2]) / custom_display[1]
                        elif display and not preferred:
                            value = value * display.scale + display.offset
                if custom_display:
                    unit = preferred
                elif display and not preferred:
                    unit = display.display_unit
                sample = reading_service.raw_sample(item, now)
                if sample is not None:
                    raw = f"{sample[0]:.9g} {sample[1]}".strip()
                status = ("data_offline" if not binding.source else
                          ("waiting_data" if reading is None else (reading.invalid_reason or source)))
                input_unit = binding.input_unit or (sample[1] if sample else "")
                conversion = ((reading_service.sensor_unit(item), binding.scale, binding.offset)
                              if binding.input_unit else UNITS.get(input_unit))
                conversion_text = f"{input_unit} × {conversion[1]:g} + {conversion[2]:g} → {conversion[0]}" if conversion else "—"
                if display and (display.scale, display.offset) != (1, 0):
                    conversion_text += f" → × {display.scale:g} + {display.offset:g} {unit}"
                details.extend((("data_kind", tr(source)), ("sensor_type", tr(item.kind)),
                                ("circuit_position", f"x={item.x:g}, y={item.y:g}" if hasattr(item, "x") else "—"),
                                ("connection", binding),
                                ("communication_status", tr(reading_service.connection_state(binding))),
                                ("device_logger_channel" if binding.source == "logger" else "channel",
                                 binding.input_channel or "—"),
                                ("raw_reading", raw), ("conversion", conversion_text)))
            else:
                source, status = "metric", "waiting_data"
                if isinstance(item, str):
                    unit, scale, offset = metric_display_units(item)
                    metric = cycle.metrics[item] if cycle else None
                    if metric and metric.value is not None:
                        value, stamp = metric.value * scale + offset, cycle.timestamp
                    description, roles = BUILTIN_DETAILS[item]
                    used = [name for kind, name, node in self.entries.values()
                            if kind == "measurement" and node.sensor.display_channel in roles]
                    details.extend((("analysis_expression", description),
                                    ("analysis_inputs", ", ".join(used) or "—")))
                elif isinstance(item, PointDefinition):
                    unit = "kJ/kg"
                    if item.key in points:
                        properties, stamp = points[item.key]
                        value = properties.enthalpy_j_kg / 1000
                    used = [name for kind, name, node in self.entries.values()
                            if kind == "measurement" and node.id in (item.pressure, item.temperature)]
                    details.extend((("analysis_expression", "h(P, T) · REFPROP"),
                                    ("analysis_inputs", ", ".join(used) or "—")))
                else:
                    value, stamp = formulas.get(item.key, (None, None))
                    unit = item.unit
                    details.extend((("analysis_expression", item.expression),
                                    ("analysis_inputs", ", ".join(names.get(name, name) for name in sorted(item.names)) or "—")))
                details.insert(1, ("data_kind", tr(source)))
                if value is not None:
                    status = source
            if value is not None and not isfinite(value):
                value, stamp, status = None, None, "invalid_data"
            current = f"{value:.6g}" if value is not None else "—"
            rate = (reading_service.comparison(key, value, stamp, self.diagram.analysis.comparison_seconds)
                    if stamp else None)
            display_status = tr(status)
            label = self.table.source.item(row, 1)
            caption = f"{name} · {tr(source)}"
            if label.text() != caption:
                label.setText(caption)
            self.table.update_reading(row, raw, current, unit, display_status,
                                      "primary" if value is not None else "neutral", rate)
            if card := self.metric_cards.get(key):
                card.update_value(current, unit, display_status)
                card.update_change(rate)
            details.extend((("current_value", f"{current} {unit}".strip()),
                            ("updated_at", stamp.astimezone().isoformat(timespec="seconds") if stamp else "—"),
                            ("status", display_status)))
            self.rows[key] = details
        if self.measurement_details.isVisible():
            self.update_details()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        narrow = event.size().width() < 850
        if narrow != self.narrow:
            self.narrow = narrow
            self.arrange_cards()
        self.fit_overview()

    def fit_overview(self) -> None:
        content = self.scroll.widget()
        available_width = self.width() - self.scroll.verticalScrollBar().sizeHint().width()
        self.arrange_status_cards(available_width - 2 * theme.PAGE_MARGIN)
        width = max(content.minimumSizeHint().width(), available_width)
        preferred = content.heightForWidth(width) if content.hasHeightForWidth() else content.sizeHint().height()
        content.setMinimumHeight(preferred)
        available_height = self.height() // 2
        height = min(preferred, max(0, available_height))
        if self.scroll.maximumHeight() != height:
            self.scroll.setFixedHeight(height)

    def arrange_cards(self) -> None:
        while self.metrics.count():
            self.metrics.takeAt(0)
        columns = 3 if self.narrow else 4
        for column in range(4):
            self.metrics.setColumnStretch(column, int(column < columns))
        for index, card in enumerate(self.metric_cards.values()):
            self.metrics.addWidget(card, index // columns, index % columns)

    def arrange_status_cards(self, width: int) -> None:
        cards = [badge.parentWidget() for badge in self.icon_values.values()]
        sizes = [card.minimumSizeHint().width() for card in cards]
        columns = min(len(cards), 3 if self.narrow else 5)
        while columns > 1:
            required = sum(max(sizes[column::columns]) for column in range(columns))
            if required + (columns - 1) * self.icons.spacing() <= width:
                break
            columns -= 1
        if columns == self.status_columns:
            return
        self.status_columns = columns
        while self.icons.count():
            self.icons.takeAt(0)
        for column in range(5):
            self.icons.setColumnStretch(column, int(column < columns))
        for index, card in enumerate(cards):
            self.icons.addWidget(card, index // columns, index % columns)

    def rebuild(self):
        while self.icons.count():
            self.icons.takeAt(0).widget().deleteLater()
        self.status_columns = 0
        self.icon_values.clear()
        self.status_buttons.clear()
        self.status_details.clear()
        keys = (*STATUS_KEYS, "elapsed")
        for key in keys:
            show_detail = key in ("connection", "record")
            actions = self.status_actions.get(key)
            tile = StatusCard(
                self.tr_key({"status": "system_state", "record": "record_state"}.get(key, key)),
                key,
                action=self.open_connections if key == "connection" else None, action_label=self.tr_key("device_settings"),
                has_secondary=show_detail or bool(actions),
            )
            self.icons.addWidget(tile)
            self.icon_values[key] = tile.badge
            if show_detail:
                detail = QLabel("—")
                detail.setObjectName("statusDetail")
                detail.setTextFormat(Qt.TextFormat.PlainText)
                tile.secondary.addWidget(detail)
                self.status_details[key] = detail
            if actions:
                buttons = QHBoxLayout()
                buttons.setSpacing(4)
                for action_id, title, description, callback in actions:
                    button = QPushButton(self.tr_key(title))
                    button.setObjectName(action_id)
                    button.setProperty("compactStatusAction", True)
                    button.setToolTip(self.tr_key(description))
                    button.setAccessibleName(self.tr_key(description))
                    button.setEnabled(False)
                    button.clicked.connect(callback)
                    buttons.addWidget(button)
                    self.status_buttons[action_id] = button
                buttons.addStretch(1)
                tile.secondary.addLayout(buttons)
            if show_detail or actions:
                tile.secondary.addStretch()
        self.arrange_cards()
        self.fit_overview()

    def update_quick_status(self, *, devices, started, duration, enabled):
        if connection := self.status_details.get("connection"):
            connection.setText("\n".join(devices) if devices else "—")
        if record := self.status_details.get("record"):
            record.setText(f"{self.tr_key('home_record_started')}  {started}\n"
                           f"{self.tr_key('home_record_duration')}  {duration}")
        for name, button in self.status_buttons.items():
            button.setEnabled(enabled[name])
        self.fit_overview()

    def update_data(self, statuses):
        for key, label in self.icon_values.items():
            label.update_value(*statuses.get(key, ("—", "neutral")))
