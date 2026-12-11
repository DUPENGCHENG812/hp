"""Dense experiment monitor with independent measurement and trend panes."""

from collections.abc import Callable
from datetime import UTC, datetime
import json
from math import isfinite

from PySide6.QtCore import QByteArray, QSettings, Qt
from PySide6.QtWidgets import (
    QFormLayout, QInputDialog, QLineEdit, QSizePolicy, QSpinBox,
    QComboBox, QDialog, QDialogButtonBox, QFrame, QHeaderView,
    QHBoxLayout, QMenu, QPlainTextEdit, QPushButton, QSplitter, QTabWidget, QTableView, QVBoxLayout, QWidget,
)

from hp_atp.acquisition.airflow import FANS, airflow_formula
from hp_atp.acquisition.circuit_readings import UNITS
from hp_atp.gui.channel_table import FAVORITE, GROUP, ChannelSummaryModel, ChannelTable
from hp_atp.gui.circuit_ph import CircuitPH
from hp_atp.gui.components import SectionHeader, StatusBadge, configure_table
from hp_atp.gui.measurement_layout import MeasurementLayout
from hp_atp.gui.monitor_indicators import IndicatorDialog, IndicatorStrip
from hp_atp.gui.monitor_panels import MonitorGrid
from hp_atp.gui.home_cards import ACTUATORS, ActuatorTable, AirflowDialog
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
STATUS_KEYS = ("status", "connection", "alarm", "elapsed", "record")
CONTROL_ROWS = (
    ("mode", "control_mode"), ("phase", "control_phase"), ("protection", "protection_state"),
    ("sa", "control_loop_sa"), ("sh", "control_loop_sh"), ("ff", "control_ff"),
    ("output", "control_output"), ("reason", "protection_reason"), ("valid", "control_valid"),
)
PROTECTION_ROWS = (
    ("high", "protection_high"), ("low", "protection_low"), ("discharge", "protection_discharge"),
    ("level", "protection_state"), ("reason", "protection_reason"), ("valid", "control_valid"),
    ("comm", "communication"), ("permission", "protection_permission"), ("latch", "protection_latch"),
)
STABILITY_ROWS = (
    ("status", "stability_state"), ("item", "stability_item"), ("window", "stability_window"),
    ("range", "stability_range"), ("stddev", "stability_stddev"), ("slope", "stability_slope"),
    ("ratio", "stability_valid_ratio"), ("stable", "stability_stable_time"),
)
INDICATORS = (
    ("role:high", "MPa(a)"), ("role:low", "MPa(a)"), ("role:discharge", "°C"),
    ("role:sa_temperature", "°C"), ("role:sh", "K"), ("metric:heating_cop", ""),
)


class HomePage(QWidget):
    def __init__(self, tr: Callable[[str], str], channels,
                 trend: TrendPage, open_connections: Callable[[], None],
                 configure_analysis=None, *, status_actions=None, describe_device=None, edit_limit=None,
                 layout_path=None, actuators=None, submit=None, secondary_trend=None, config_stability=None, show_limits=None):
        super().__init__()
        self.tr_key, self.channels = tr, channels
        self.open_connections = open_connections
        self.status_actions = status_actions or {}
        self.status_buttons = {}
        self.diagram = None
        self.describe_device = describe_device or (lambda binding: binding.source)
        self.entries = {}
        self.configure_analysis, self.edit_limit = configure_analysis, edit_limit
        self.row_stamps = {}
        self.row_sources = {}
        self.received_times = {}
        self.reading_service = None
        self.details_row = None
        self.row_ids = []
        self.icon_values = {}
        self.setObjectName("monitorWorkspace")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(7, 2, 7, 3)
        outer.setSpacing(3)
        self.status_strip = QWidget()
        status_line = QHBoxLayout(self.status_strip)
        status_line.setContentsMargins(0, 0, 0, 0)
        status_line.setSpacing(4)
        for key in STATUS_KEYS:
            title = {"status": "system_state", "record": "record_state"}.get(key, key)
            badge = StatusBadge(tr(title), compact=True)
            badge.setWordWrap(False)
            status_line.addWidget(badge)
            self.icon_values[key] = badge
        status_line.addStretch()
        outer.addWidget(self.status_strip)
        self.hardware_notice = StatusBadge(compact=True)
        self.hardware_notice.update_value(tr("hardware_monitor_only"), "warning")
        self.hardware_notice.hide()
        status_line.addWidget(self.hardware_notice)
        connect = QPushButton(tr("device_settings"), clicked=open_connections)
        connect.setObjectName("monitorConnections")
        status_line.addWidget(connect)
        self.preferences = QSettings(str(layout_path), QSettings.Format.IniFormat)
        self.actuator_order = self.read_order("home/actuators", ACTUATORS)
        self.actuator_feedback = {}
        self.airflow_formulas = {}
        for key in FANS:
            expression = self.preferences.value(f"home/airflow/{key}", "", type=str)
            try:
                if expression:
                    self.airflow_formulas[key] = airflow_formula(key, expression)
            except ValueError:
                continue
        self.airflow_calibrations = {}
        for fan, calibration in self.read_json_preference("home/airflow/calibration", {}).items():
            if fan not in FANS or not isinstance(calibration, dict):
                continue
            lower, upper = calibration.get("min"), calibration.get("max")
            if type(lower) not in (int, float) or type(upper) not in (int, float) or not 0 <= lower <= upper:
                continue
            self.airflow_calibrations[fan] = {
                "min": float(lower), "max": float(upper),
                "version": str(calibration.get("version") or ""),
            }

        self.precision = {key: value for key, value in self.read_json_preference("monitor2/precision", {}).items()
                          if type(value) is int and -1 <= value <= 10}
        self.favorites = {value for value in self.read_json_preference("monitor2/favorites", [])
                          if isinstance(value, str)}
        records = self.read_json_preference("monitor2/indicators", list(INDICATORS))
        self.indicators = tuple(tuple(pair) for pair in records
                                if isinstance(pair, (list, tuple)) and len(pair) == 2
                                and all(isinstance(value, str) for value in pair))
        self.indicator_data = {}
        self.indicator_names = {}
        self.indicator_strip = IndicatorStrip()
        outer.addWidget(self.indicator_strip)
        self.indicator_cells = []
        self.build_indicators()

        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        for actions in self.status_actions.values():
            for key, title, description, callback in actions:
                button = QPushButton(tr(title), clicked=callback)
                button.setObjectName(key)
                button.setProperty("monitorControl", True)
                button.setToolTip(tr(description))
                button.setEnabled(False)
                toolbar.addWidget(button)
                self.status_buttons[key] = button
        self.control_modes = QComboBox()
        self.control_modes.setAccessibleName(tr("control_mode"))
        self.control_modes.addItem(tr("manual"), "manual")
        self.control_modes.addItem(tr("automatic_control"), "automatic")
        toolbar.addWidget(self.control_modes)
        toolbar.addStretch(1)
        layout_button = QPushButton(tr("home_layout"))
        layout_button.setObjectName("monitorButton")
        menu = QMenu(layout_button)
        layout_button.setMenu(menu)
        menu.addAction(tr("monitor_reset_layout"), self.reset_layout)
        menu.addAction(tr("monitor_save_layout"), self.save_splitters)
        self.templates_menu = menu.addMenu(tr("monitor_layout_templates"))
        self.templates_menu.aboutToShow.connect(self.refresh_template_menu)
        menu.addAction(tr("monitor_save_template"), self.save_layout_template)
        menu.addAction(tr("monitor_fullscreen"), self.toggle_fullscreen)
        menu.addAction(tr("monitor_indicators"), self.edit_indicators)
        menu.addAction(tr("home_airflow"), self.configure_layout)
        if config_stability:
            menu.addAction(tr("stability_settings"), config_stability)
        if show_limits:
            menu.addAction(tr("monitor_limits"), show_limits)
        self.layout_menu = menu
        toolbar.addWidget(layout_button)
        outer.addLayout(toolbar)

        actuator_panel = QWidget()
        actuator_layout = QVBoxLayout(actuator_panel)
        actuator_layout.setContentsMargins(0, 0, 0, 0)
        actuator_layout.setSpacing(1)
        actuator_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        actuator_layout.addWidget(SectionHeader(tr("home_actuators")))
        self.actuator_table = ActuatorTable(tr, actuators or {}, self.actuator_order, submit)
        actuator_layout.addWidget(self.actuator_table, alignment=Qt.AlignmentFlag.AlignLeft)

        panel = QWidget()
        measurements = QVBoxLayout(panel)
        measurements.setContentsMargins(0, 0, 0, 0)
        measurements.setSpacing(2)
        titles = QHBoxLayout()
        titles.setSpacing(4)
        titles.addWidget(SectionHeader(tr("measure")))
        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText(tr("monitor_filter"))
        self.filter_input.setMinimumWidth(65)
        self.filter_input.setAccessibleName(tr("monitor_filter"))
        titles.addWidget(self.filter_input, 1)
        self.groups = QComboBox()
        self.groups.setMaximumWidth(115)
        self.groups.setAccessibleName(tr("measurement_group"))
        titles.addWidget(self.groups)
        if configure_analysis:
            configure = QPushButton(tr("monitor_select"), clicked=lambda: configure_analysis())
            configure.setObjectName("monitorButton")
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
        self.filter_input.textChanged.connect(self.filter_measurements)
        self.groups.currentIndexChanged.connect(self.filter_measurements)
        self.measurement_layout = MeasurementLayout(tr, self.summary_model, self.preferences, panel)
        self.measurement_summary = self.measurement_layout.views[0]
        self.measurement_layout.details_requested.connect(self.open_details_for_index)
        self.measurement_layout.context_requested.connect(self.measurement_menu)
        table_options = menu.addMenu(tr("measurement_table_settings"))
        self.measurement_layout.settings_menu(table_options)
        self.favorites_action = table_options.addAction(tr("monitor_only_favorites"))
        self.favorites_action.setCheckable(True)
        self.favorites_action.setChecked(self.preferences.value("measurements/favorites_only", False, type=bool))
        self.favorites_action.toggled.connect(self.set_favorites_only)
        self.compact_columns = None
        measurements.addWidget(self.measurement_layout, 1)
        self.trend = trend
        self.secondary_trend = secondary_trend
        self.circuit_ph = CircuitPH(tr)
        self.control_grid = MonitorGrid(tr, None, CONTROL_ROWS)
        self.protection_grid = MonitorGrid(tr, None, PROTECTION_ROWS)
        self.stability_grid = MonitorGrid(tr, None, STABILITY_ROWS)
        tabs = QTabWidget()
        tabs.setObjectName("monitorTabs")
        tabs.addTab(self.control_grid, tr("automatic_control"))
        tabs.addTab(self.protection_grid, tr("protection"))
        tabs.addTab(self.stability_grid, tr("stability_settings"))
        self.monitor_tabs = tabs
        control = QFrame()
        control.setObjectName("monitorPanel")
        control_layout = QVBoxLayout(control)
        control_layout.setContentsMargins(3, 2, 3, 2)
        control_layout.setSpacing(1)
        control_layout.addWidget(tabs)
        self.sections = {"measurements": panel, "actuators": actuator_panel,
                         "trend": self.trend, "trend_secondary": self.secondary_trend,
                         "ph": self.chart_panel("analysis_ph"), "automatic_control": control}
        self.sections["ph"].layout().addWidget(self.circuit_ph, 1)
        self.workspace_scroll = QSplitter(Qt.Orientation.Horizontal)
        self.left = QSplitter(Qt.Orientation.Vertical)
        self.right = QSplitter(Qt.Orientation.Vertical)
        self.lower = QSplitter(Qt.Orientation.Horizontal)
        self.splitters = {"main": self.workspace_scroll, "left": self.left, "right": self.right, "lower": self.lower}
        for splitter in self.splitters.values():
            splitter.setHandleWidth(5)
        self.workspace_scroll.addWidget(self.left)
        self.workspace_scroll.addWidget(self.right)
        self.workspace_scroll.setStretchFactor(0, 2)
        self.workspace_scroll.setStretchFactor(1, 3)
        outer.addWidget(self.workspace_scroll, 1)
        self.left.addWidget(panel)
        self.left.addWidget(actuator_panel)
        self.left.setStretchFactor(0, 1)
        self.left.setStretchFactor(1, 0)
        self.right.addWidget(self.trend)
        self.right.addWidget(self.secondary_trend)
        self.right.addWidget(self.lower)
        self.right.setStretchFactor(0, 3)
        self.right.setStretchFactor(1, 3)
        self.right.setStretchFactor(2, 1)
        self.lower.addWidget(self.sections["ph"])
        self.lower.addWidget(control)
        self.trend.maximize_requested.connect(lambda: self.maximize_region("trend"))
        self.secondary_trend.maximize_requested.connect(lambda: self.maximize_region("trend_secondary"))
        self.section_actions = {}
        for key, widget in self.sections.items():
            title = tr("measure" if key == "measurements" else "home_actuators" if key == "actuators" else key)
            action = menu.addAction(title)
            action.setCheckable(True)
            action.setChecked(self.preferences.value(f"monitor2/visible/{key}", True, type=bool))
            action.toggled.connect(lambda visible, name=key: self.set_region_visible(name, visible))
            widget.setHidden(not action.isChecked())
            self.section_actions[key] = action
            menu.addAction(f"{tr('monitor_maximize')} · {title}", lambda name=key: self.maximize_region(name))
        self.focused_region = None
        self.focus_sizes = {}
        self.restore_splitters()
        self.update_columns()
        self.sections["actuators"].setMinimumHeight(self.actuator_table.sizeHint().height() + 24)
        for splitter in self.splitters.values():
            splitter.setChildrenCollapsible(False)
            splitter.splitterMoved.connect(self.save_splitters)

    def read_json_preference(self, key, default):
        try:
            value = json.loads(self.preferences.value(key, "", type=str))
        except (TypeError, ValueError):
            return default
        return value if isinstance(value, type(default)) else default

    def build_indicators(self):
        self.indicator_cells = self.indicator_strip.rebuild(len(self.indicators))
        self.render_indicators()

    def update_indicators(self, samples, names, mapping):
        self.indicator_names = {**names, **{f"role:{role}": self.tr_key(role)
                                           for role in ("high", "low", "discharge", "sa_temperature", "sh")}}
        self.indicator_data = dict(samples)
        for role, key in mapping.items():
            lookup = key if key.startswith("metric:") else f"measurement:{key}"
            self.indicator_data[f"role:{role}"] = samples.get(lookup)
        self.render_indicators()

    @staticmethod
    def indicator_conversion(key, unit):
        difference = key in ("role:sh", "metric:sh", "metric:sc", "metric:approach")
        if difference and unit in ("°C", "degC"):
            return "K", 1, 0
        return UNITS.get(unit, (unit, 1, 0))

    def indicator_units(self, key):
        sample = self.indicator_data.get(key)
        if not sample:
            return [""]
        return list(dict.fromkeys(["", sample.unit, *(unit for unit, (canonical, _, _) in UNITS.items()
                                                      if canonical == sample.unit)]))

    def render_indicators(self):
        for (key, preferred), (name, value, label_unit) in zip(self.indicators, self.indicator_cells, strict=True):
            caption = self.indicator_names.get(key, self.tr_key(key.split(":")[-1]))
            if name.text() != caption:
                name.setText(caption)
                name.setToolTip(caption)
            sample = self.indicator_data.get(key)
            if sample is None or sample.value is None or not isfinite(sample.value):
                value.setText("—")
                unit = preferred or (sample.unit if sample else "")
                label_unit.setText("" if unit == "1" else unit)
                value.setToolTip("")
                continue
            unit = preferred or sample.unit
            canonical, scale, offset = self.indicator_conversion(key, unit)
            if canonical != sample.unit:
                unit, scale, offset = sample.unit, 1, 0
            display = (sample.value - offset) / scale
            digits = self.precision.get(key, -1)
            if digits < 0:
                digits = 1 if unit in ("°C", "K") else 2
            value.setText(f"{display:.{digits}f}")
            label_unit.setText("" if unit == "1" else unit)
            value.setToolTip(f"{value.text()} {label_unit.text()}".strip())

    def edit_indicators(self):
        dialog = IndicatorDialog(self.tr_key, self.indicators, self.indicator_names, self.indicator_units, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.indicators = dialog.indicators()
            self.preferences.setValue("monitor2/indicators", json.dumps(self.indicators))
            self.build_indicators()
        dialog.deleteLater()

    def read_order(self, key, defaults):
        value = self.preferences.value(key, "", type=str).split(",")
        return tuple(dict.fromkeys(key for key in (*value, *defaults) if key in defaults))

    def chart_panel(self, title):
        panel = QFrame()
        panel.setObjectName("monitorPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(5, 2, 5, 2)
        layout.setSpacing(2)
        layout.addWidget(SectionHeader(self.tr_key(title)))
        return panel

    def save_splitters(self, *_):
        if self.focused_region is None:
            for key, splitter in self.splitters.items():
                self.preferences.setValue(f"monitor2/splitter/{key}", splitter.saveState())
            self.preferences.sync()

    def restore_splitters(self):
        actuator_height = max(self.sections["actuators"].sizeHint().height(),
                              self.actuator_table.sizeHint().height() + 24)
        defaults = {"main": [480, 720], "left": [440, actuator_height],
                    "right": [190, 190, 230], "lower": [360, 340]}
        for key, sizes in defaults.items():
            splitter = self.splitters[key]
            state = self.preferences.value(f"monitor2/splitter/{key}")
            if not state or not splitter.restoreState(state):
                splitter.setSizes(sizes)
            splitter.setChildrenCollapsible(False)

    def set_region_visible(self, key, visible):
        if self.focused_region is not None:
            self.maximize_region(self.focused_region)
        self.sections[key].setVisible(visible)
        self.trend.redraw_requested.emit()
        self.update_columns()
        self.preferences.setValue(f"monitor2/visible/{key}", visible)

    def set_ph_available(self, available):
        """Collapse the whole P-h pane while REFPROP is unavailable, keeping manual re-open."""
        action = self.section_actions.get("ph")
        if action is None:
            return
        if available:
            if getattr(self, "_ph_auto_collapsed", False):
                action.setChecked(True)
                self._ph_auto_collapsed = False
        elif action.isChecked():
            action.setChecked(False)
            self._ph_auto_collapsed = True

    def update_columns(self):
        for splitter in (self.lower, self.left, self.right):
            splitter.setVisible(any(not splitter.widget(i).isHidden() for i in range(splitter.count())))

    def maximize_region(self, key):
        previous = self.focused_region
        if previous is None:
            self.focus_sizes = {name: splitter.sizes() for name, splitter in self.splitters.items()}
        self.focused_region = None if previous == key else key
        for name, widget in self.sections.items():
            widget.setVisible(name == self.focused_region if self.focused_region else self.section_actions[name].isChecked())
        self.update_columns()
        self.trend.redraw_requested.emit()
        if self.focused_region is None:
            for name, sizes in self.focus_sizes.items():
                self.splitters[name].setSizes(sizes)

    def reset_layout(self):
        if self.focused_region is not None:
            self.maximize_region(self.focused_region)
        for key, action in self.section_actions.items():
            action.setChecked(True)
            self.sections[key].show()
        self.update_columns()
        for key in self.splitters:
            self.preferences.remove(f"monitor2/splitter/{key}")
        self.restore_splitters()

    def toggle_fullscreen(self):
        window = self.window()
        if window.isFullScreen():
            window.showNormal()
        else:
            window.showFullScreen()

    def airflow_ranges(self):
        return {fan: (calibration["min"], calibration["max"])
                for fan, calibration in self.airflow_calibrations.items()}

    def configure_layout(self):
        dialog = AirflowDialog(self.tr_key, self.airflow_formulas, self, self.actuator_feedback,
                               self.airflow_calibrations)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.airflow_formulas = dialog.result_formulas
            self.airflow_calibrations = dialog.result_calibrations
            for key in FANS:
                formula = self.airflow_formulas.get(key)
                self.preferences.setValue(f"home/airflow/{key}", formula.expression if formula else "")
            self.preferences.setValue("home/airflow/calibration", json.dumps(self.airflow_calibrations))
            self.preferences.sync()
        dialog.deleteLater()

    def set_favorites_only(self, value):
        self.preferences.setValue("measurements/favorites_only", value)
        self.summary_model.set_favorites_only(value)
        self.measurement_layout.refresh(repartition=True)

    def toggle_favorite(self, key):
        (self.favorites.discard if key in self.favorites else self.favorites.add)(key)
        self.preferences.setValue("monitor2/favorites", json.dumps(sorted(self.favorites)))
        if key in self.row_ids:
            row = self.row_ids.index(key)
            self.table.source.item(row, 1).setData(key in self.favorites, FAVORITE)
        self.filter_measurements()

    def layout_templates(self):
        prefix = "monitor2/templates/"
        return sorted(name[len(prefix):] for name in self.preferences.allKeys() if name.startswith(prefix))

    def refresh_template_menu(self):
        self.templates_menu.clear()
        names = self.layout_templates()
        if not names:
            empty = self.templates_menu.addAction(self.tr_key("monitor_no_templates"))
            empty.setEnabled(False)
            return
        for name in names:
            self.templates_menu.addAction(name, lambda checked=False, target=name: self.load_layout_template(target))
            self.templates_menu.addAction(f"{self.tr_key('monitor_delete_template')} · {name}",
                                          lambda checked=False, target=name: self.delete_layout_template(target))

    def layout_state(self):
        return {
            "splitters": {key: bytes(splitter.saveState()).hex() for key, splitter in self.splitters.items()},
            "visible": {key: action.isChecked() for key, action in self.section_actions.items()},
            "density": self.measurement_layout.density,
            "mode": self.measurement_layout.mode,
            "combined": self.measurement_layout.combined,
        }

    def save_layout_template(self):
        name, accepted = QInputDialog.getText(self, self.tr_key("monitor_save_template"),
                                              self.tr_key("monitor_layout_name"), text="")
        name = name.strip()
        if not accepted or not name:
            return
        self.preferences.setValue(f"monitor2/templates/{name}", json.dumps(self.layout_state()))
        self.preferences.sync()

    def load_layout_template(self, name):
        try:
            state = json.loads(self.preferences.value(f"monitor2/templates/{name}", "", type=str))
            splitters, visible = state["splitters"], state["visible"]
        except (TypeError, ValueError, KeyError):
            return
        if self.focused_region is not None:
            self.maximize_region(self.focused_region)
        for key, splitter in self.splitters.items():
            if key in splitters:
                splitter.restoreState(QByteArray(bytes.fromhex(splitters[key])))
        for key, action in self.section_actions.items():
            action.setChecked(bool(visible.get(key, True)))
            self.sections[key].setVisible(action.isChecked())
        self.measurement_layout.set_density(state.get("density", "compact"))
        self.measurement_layout.set_mode(state.get("mode", "auto"))
        self.measurement_layout.set_combined(bool(state.get("combined", True)))
        self.update_columns()
        self.trend.redraw_requested.emit()

    def delete_layout_template(self, name):
        self.preferences.remove(f"monitor2/templates/{name}")
        self.preferences.sync()

    def show_trend(self):
        if self.focused_region is not None and self.focused_region != "trend":
            self.maximize_region(self.focused_region)
        self.section_actions["trend"].setChecked(True)

    def update_actuators(self, feedback, *, manual, enabled, targets=None, sent=None, source="SIMULATED",
                         statuses=None, events=None, airflow=None):
        self.actuator_feedback = feedback
        self.actuator_table.update_values(feedback, manual=manual, enabled=enabled, targets=targets or {},
                                          sent=sent or {}, statuses=statuses or {}, events=events or {},
                                          airflow=airflow or {})

    def measurement_view(self):
        view = QTableView()
        view.setObjectName("measurementTable")
        view.setModel(self.summary_model)
        configure_table(view)
        view.verticalHeader().setDefaultSectionSize(23)
        view.setWordWrap(False)
        view.setSortingEnabled(True)
        view.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
        view.setMinimumHeight(80)
        view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        header = view.horizontalHeader()
        header.setSortIndicatorClearable(True)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        view.setColumnWidth(0, 165)
        view.setColumnHidden(2, self.measurement_layout.combined)
        for column, width in enumerate((76, 56, 54, 70), 1):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            view.setColumnWidth(column, width)
        view.doubleClicked.connect(self.open_details_for_index)
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(lambda position: self.measurement_menu(view, position))
        return view

    def filter_measurements(self, *_):
        self.summary_model.set_favorites_only(self.favorites_action.isChecked())
        self.summary_model.set_filters(self.filter_input.text(), self.groups.currentData() or "")
        self.measurement_layout.refresh(repartition=True)

    def measurement_menu(self, view, position):
        index = view.indexAt(position)
        menu = QMenu(view)
        if index.isValid():
            key = self.row_ids[self.measurement_source_row(index)]
            menu.addAction(self.tr_key("measurement_details"), lambda: self.open_details_for_index(index))
            menu.addAction(self.tr_key("monitor_precision"), lambda: self.edit_precision(key))
            menu.addAction(self.tr_key("monitor_unfavorite" if key in self.favorites else "monitor_favorite"),
                           lambda: self.toggle_favorite(key))
            menu.addSeparator()
        self.measurement_layout.settings_menu(menu.addMenu(self.tr_key("measurement_table_settings")))
        menu.exec(view.viewport().mapToGlobal(position))

    def measurement_source_row(self, index):
        while index.model() is not self.table.source:
            index = index.model().mapToSource(index)
        return index.row()

    def open_details_for_index(self, index):
        if index.isValid():
            self.show_measurement_details(self.measurement_source_row(index))

    def show_measurement_details(self, row):
        self.details_row = self.row_ids[row]
        self.update_details()
        self.measurement_details.open()

    def edit_precision(self, key):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr_key("monitor_precision"))
        form = QFormLayout(dialog)
        digits = QSpinBox()
        digits.setRange(-1, 10)
        digits.setSpecialValueText(self.tr_key("monitor_precision_default"))
        digits.setValue(self.precision.get(key, -1))
        form.addRow(self.entries[key][1], digits)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.precision[key] = digits.value()
            self.preferences.setValue("monitor2/precision", json.dumps(self.precision))

    def update_details(self):
        entry = self.entries.get(self.details_row)
        if entry is None:
            self.measurement_details.close()
            return
        name = entry[1]
        self.measurement_details.setWindowTitle(f"{self.tr_key('measurement_details')} · {name}")
        details = self.detail_fields(self.details_row, entry)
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
        self.row_stamps.clear()
        self.row_sources.clear()
        self.received_times.clear()
        if diagram:
            self.entries.update((f"measurement:{node.id}", ("measurement", node_name(node), node))
                                for node in diagram.layout.nodes if node.sensor and node.id not in diagram.analysis.hidden_sensors)
            self.entries.update((f"formula:{item.key}", ("metric", item.name, item))
                                for item in diagram.analysis.formulas if item.show_in_measurements)
            self.entries.update((f"enthalpy:{item.key}", ("metric", f"{item.name} · {self.tr_key('enthalpy')}", item))
                                for item in diagram.analysis.points if item.show_enthalpy)
            self.entries.update((f"metric:{key}", ("metric", self.tr_key(key), key))
                                for key in dict.fromkeys(diagram.analysis.displayed_metrics))
        self.rebuild_measurements()
        self.update_details()

    def rebuild_measurements(self):
        self.row_ids = list(self.entries)
        self.table.set_rows([(name, self.tr_key(kind)) for kind, name, _ in self.entries.values()])
        for row, key in enumerate(self.row_ids):
            self.table.source.item(row, 1).setData(key in self.favorites, FAVORITE)
        groups = set()
        for row, (kind, _, item) in enumerate(self.entries.values()):
            group = getattr(item, "group", "") or self.tr_key(kind)
            groups.add(group)
            self.table.source.item(row, 1).setData(group, GROUP)
        current = self.groups.currentData()
        self.groups.blockSignals(True)
        self.groups.clear()
        self.groups.addItem(self.tr_key("monitor_all_groups"), "")
        for group in sorted(groups):
            self.groups.addItem(group, group)
        self.groups.setCurrentIndex(max(0, self.groups.findData(current)))
        self.groups.blockSignals(False)
        self.filter_measurements()

    def update_circuit_metrics(self, frame, formulas, points, cycle, reading_service, *, present=True):
        now = datetime.now(UTC)
        tr = self.tr_key
        self.reading_service = reading_service
        for row, key in enumerate(self.row_ids):
            kind, name, item = self.entries[key]
            raw, value, stamp = "—", None, None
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
                sample = reading_service.raw_sample(item, now) if present else None
                if sample is not None:
                    raw = f"{sample[0]:.9g} {sample[1]}".strip()
                status = (reading.invalid_reason or source) if reading else (
                    "waiting_data" if binding.source else "data_offline"
                )
            else:
                source, status = "metric", "waiting_data"
                if isinstance(item, str):
                    unit, scale, offset = metric_display_units(item)
                    metric = cycle.metrics[item] if cycle else None
                    if metric and metric.value is not None:
                        value, stamp = metric.value * scale + offset, cycle.timestamp
                elif isinstance(item, PointDefinition):
                    unit = "kJ/kg"
                    if item.key in points:
                        properties, stamp = points[item.key]
                        value = properties.enthalpy_j_kg / 1000
                else:
                    value, stamp = formulas.get(item.key, (None, None))
                    unit = item.unit
                if value is not None:
                    status = source
            if value is not None and not isfinite(value):
                value, stamp, status = None, None, "invalid_data"
            rate = (reading_service.comparison(key, value, stamp, self.diagram.analysis.comparison_seconds)
                    if stamp else None)
            if not present:
                continue
            digits = self.precision.get(key, -1)
            if digits < 0:
                channel = self.channels.get(item.sensor.display_channel) if kind == "measurement" else None
                digits = channel.decimals if channel and unit == channel.display_unit else {
                    "MPa(a)": 2, "°C": 1, "K": 1, "rpm": 0, "pulse": 0, "m³/h": 0, "%RH": 1,
                }.get(unit, 2)
            current = f"{value:.{digits}f}" if value is not None else "—"
            tones = {"SIMULATED": ("monitor_sim_short", "simulation"), "MEASURED": ("monitor_valid_marker", "success"),
                     "TEST_INPUT": ("monitor_test_short", "warning"), "metric": ("monitor_calc_short", "primary"),
                     "data_offline": ("monitor_offline_short", "neutral"),
                     "waiting_data": ("monitor_waiting_short", "neutral"),
                     "airflow_unconfigured": ("airflow_unconfigured_short", "neutral"),
                     "airflow_out_of_range": ("airflow_out_of_range", "warning"),
                     "stale": ("stale", "warning")}
            compact_status, tone = tones.get(status, ("monitor_invalid_marker", "danger"))
            display_status = tr(status)
            self.table.update_reading(row, raw, current, unit, tr(compact_status), tone, rate, detail_status=display_status)
            self.row_stamps[key] = stamp
            self.row_sources[key] = tr(source)
            self.received_times[key] = (reading.received_at, reading.device_timestamp) if kind == "measurement" and reading else (None, None)
        if present:
            self.measurement_layout.request_refresh()
        if self.measurement_details.isVisible():
            self.update_details()

    def detail_fields(self, key, entry):
        kind, name, item = entry
        fields = [("channel", name)]
        readings = self.reading_service
        stamp = self.row_stamps.get(key)
        row = self.row_ids.index(key)
        current, unit = (self.table.source.item(row, column).text() for column in (4, 5))
        if kind == "measurement" and readings is not None:
            binding = item.sensor
            sample = readings.raw_sample(item, datetime.now(UTC))
            channel = self.channels.get(binding.display_channel)
            input_unit = binding.input_unit or (sample[1] if sample else "")
            conversion = ((readings.sensor_unit(item), binding.scale, binding.offset)
                          if binding.input_unit else UNITS.get(input_unit))
            conversion_text = (f"{input_unit} × {conversion[1]:g} + {conversion[2]:g} → {conversion[0]}"
                               if conversion else "—")
            if channel and channel.unit_si == readings.sensor_unit(item) and (channel.scale, channel.offset) != (1, 0):
                conversion_text += f" → × {channel.scale:g} + {channel.offset:g} {unit}"
            fields.extend((("sensor_type", self.tr_key(item.kind)),
                           ("circuit_position", f"x={item.x:g}, y={item.y:g}" if hasattr(item, "x") else "—"),
                           ("connection", binding),
                           ("communication_status", self.tr_key(readings.connection_state(binding))),
                           ("device_logger_channel" if binding.source == "logger" else "channel", binding.input_channel or "—"),
                           ("raw_reading", self.table.source.item(row, 3).text()), ("conversion", conversion_text)))
        elif kind == "metric":
            if isinstance(item, str):
                description, roles = BUILTIN_DETAILS[item]
                used = [label for kind, label, node in self.entries.values()
                        if kind == "measurement" and node.sensor.display_channel in roles]
            elif isinstance(item, PointDefinition):
                description = "h(P, T) · REFPROP"
                used = [label for kind, label, node in self.entries.values()
                        if kind == "measurement" and node.id in (item.pressure, item.temperature)]
            else:
                description = item.expression
                names = {sensor_variable(node.id): label for kind, label, node in self.entries.values()
                         if kind == "measurement"}
                names.update(("h_" + point.key, point.name) for point in self.diagram.analysis.points)
                names.update((formula_variable(formula.key), formula.name) for formula in self.diagram.analysis.formulas)
                names.update(("m_" + metric, self.tr_key(metric)) for metric in BUILTIN_DETAILS)
                used = [names.get(variable, variable) for variable in sorted(item.names)]
            fields.extend((("analysis_expression", description), ("analysis_inputs", ", ".join(used) or "—")))
        received, device_time = self.received_times.get(key, (None, None))
        if received is not None:
            fields.append(("pc_receive_time", received.astimezone().isoformat(timespec="seconds")))
        if device_time is not None:
            fields.append(("device_sample_time", device_time.astimezone().isoformat(timespec="seconds")))
        fields.extend((("data_kind", self.row_sources.get(key, self.tr_key(kind))),
                       ("current_value", f"{current} {unit}".strip()),
                       ("updated_at", stamp.astimezone().isoformat(timespec="seconds") if stamp else "—"),
                       ("status", self.table.source.item(row, 6).toolTip())))
        return fields

    def resizeEvent(self, event):
        super().resizeEvent(event)
        chart_minimum = 95 if event.size().height() < 520 else 114
        for trend in (self.trend, self.secondary_trend):
            if trend.graph.minimumHeight() != chart_minimum:
                trend.graph.setMinimumHeight(chart_minimum)
        compact = event.size().width() < 1090
        if compact == self.compact_columns:
            return
        self.compact_columns = compact
        self.actuator_table.resize_columns(compact)
        self.filter_input.setPlaceholderText(self.tr_key("monitor_filter_compact" if compact else "monitor_filter"))

    def update_quick_status(self, *, devices, enabled):
        badge = self.icon_values["connection"]
        tooltip = "\n".join(devices)
        if badge.toolTip() != tooltip:
            badge.setToolTip(tooltip)
        for name, button in self.status_buttons.items():
            button.setEnabled(enabled[name])

    def update_record_tooltip(self, started, duration):
        tr = self.tr_key
        badge = self.icon_values["record"]
        tooltip = (f"{tr('home_record_started')}  {started}\n"
                   f"{tr('home_record_duration')}  {duration}")
        if badge.toolTip() != tooltip:
            badge.setToolTip(tooltip)

    def update_data(self, statuses):
        for key, label in self.icon_values.items():
            value, tone = statuses.get(key, ("—", "neutral"))
            if key == "alarm" and tone == "danger" and len(value) > 23:
                label.update_value(self.tr_key("monitor_active_alarm"), tone)
                label.setToolTip(value)
            else:
                label.update_value(value, tone)
