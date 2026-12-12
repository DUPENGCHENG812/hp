from dataclasses import asdict, replace
import json
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from math import isfinite
import logging
import os
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox, QPushButton, QStackedWidget,
    QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from hp_atp import APP_NAME
from hp_atp.core.build_info import build_identity
from hp_atp.gui.archive_page import ArchivePage
from hp_atp.acquisition.circuit_readings import CircuitReadings
from hp_atp.acquisition.airflow import AIRFLOW_CHANNELS
from hp_atp.acquisition.runtime import poll_inputs, simulation_frame
from hp_atp.acquisition.monitor import monitor_values
from hp_atp.acquisition.stability import StabilityConfig, StabilityMonitor, StabilityResult
from hp_atp.gui.stability_settings import StabilityDialog
from hp_atp.core.config_manager import ConfigError, ConfigManager, Settings, write_json
from hp_atp.core.automatic_control import AutomaticControl, Feedback
from hp_atp.core.control_settings import ControlSettings
from hp_atp.core.control_inputs import control_values
from hp_atp.core.control_runtime import advance_controller
from hp_atp.core.diagnostics import Diagnostics
from hp_atp.gui.diagnostics import DiagnosticsPanel
from hp_atp.core.paths import RuntimePaths, installed_user_root, lifecycle_log, runtime_location
from hp_atp.communication.mock_client import MockClient
from hp_atp.gui.automatic_settings import AutomaticSettingsDialog
from hp_atp.core.protection import REQUIRED_UNITS, circuit_protection, execute_protection_stop
from hp_atp.core.protection_test import ProtectionTest
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.core.state_machine import SystemState
from hp_atp.communication.circuit_logger import CircuitLogger
from hp_atp.communication.profiles import ConnectionProfileStore
from hp_atp.gui.circuit import Circuit, scrollable
from hp_atp.gui.circuit_editor import CircuitEditor, CircuitManager
from hp_atp.gui.analysis_settings import AnalysisSettings
from hp_atp.gui import theme
from hp_atp.gui.components import (
    AlarmIndicator, ControlButton, NavigationItem, SectionHeader, StatusBadge, configure_table, line_icon,
)
from hp_atp.gui.connections import ConnectionDialog
from hp_atp.gui.device_bench import DeviceBenchDialog
from hp_atp.bench import BenchService
from hp_atp.gui.logger_debug import LoggerDebug
from hp_atp.gui.protection_test import ProtectionTestDialog
from hp_atp.simulation.config import load_channels
from hp_atp.models.circuit_analysis import MonitorLimit
from hp_atp.experiment.recorder import Recorder
from hp_atp.gui.records import ExperimentPage, LogsPage
from hp_atp.gui.trend import TrendPage
from hp_atp.gui.home import HomePage
from hp_atp.gui.language_settings import LanguageSettings
from hp_atp.gui.settings_hub import SettingsHub, StorageSettings
from hp_atp.gui.version_management import VersionManagement
from hp_atp.gui.startup_checks import StartupChecks
from hp_atp.gui.plans import PlanPage
from hp_atp.gui.presenters import CircuitPresenter, ControlPresenter, StatusPresenter
from hp_atp.gui.thermo import PropertySettings, ThermoPage
from hp_atp.acquisition.registry import MeasurementRegistry
from hp_atp.core.experiment_runtime import ExperimentRuntime
from hp_atp.core.runtime_thread import RuntimeThread
from hp_atp.gui.runtime_views import PropertyView, RecorderView, SessionView, TestView
from hp_atp.core.run_mode import RunMode, RunModeManager
from hp_atp.storage.experiment_plans import PlanStore
from hp_atp.storage.circuit_layout import CircuitLayout, CircuitStore
from hp_atp.thermodynamics.config import PropertyConfig
from hp_atp.thermodynamics.cycle import CycleResult, METRICS
from hp_atp.thermodynamics.service import PropertyService


logger = logging.getLogger(__name__)


class MonitorStack(QStackedWidget):
    def minimumSizeHint(self):
        current = self.currentWidget()
        return current.minimumSizeHint() if current else super().minimumSizeHint()


class MainWindow(QMainWindow):
    def __init__(
        self, settings: Settings, session: SimulationSession, property_path: Path = Path("runtime/refprop.json"),
        *, config_manager: ConfigManager | None = None, background=False,
    ) -> None:
        super().__init__()
        if QApplication.style().objectName() != "fusion":
            QApplication.setStyle("Fusion")
        QApplication.setPalette(theme.light_palette())
        self.session = session
        self.engine = None
        self.run_modes = RunModeManager()
        self.previous_mode = RunMode.SIMULATION
        self.protection_test = None
        self.test_dialog = None
        self.test_id = None
        self.circuit_alarms = ()
        self.monitor_frame = {}
        self.monitor_alarms = {}
        self.channels = load_channels()
        self.active_circuit = None
        self.circuit_readings = CircuitReadings(self.channels)
        self.circuit_data = CircuitPresenter(self.circuit_readings, self.tr_key)
        self.logger_debug = None
        self.bench = None
        self.paths = RuntimePaths.from_config(property_path)
        self.stability_path = self.paths.settings.with_name("stability.json")
        stability = StabilityConfig()
        try:
            if self.stability_path.exists():
                stability = StabilityConfig(**json.loads(self.stability_path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            logger.exception("Invalid stability settings")
        self.stability = StabilityMonitor(stability)
        self.auto_path = self.paths.settings.with_name("automatic-control.json")
        self.auto_settings = None
        self.automatic = None
        self.test_automatic = None
        self.control_status = {}
        self.last_control_event = None
        session.safety.mapped_inputs = {}
        try:
            if self.auto_path.is_file():
                self.auto_settings = ControlSettings.from_document(
                    json.loads(self.auto_path.read_text(encoding="utf-8")), session.config.actuators,
                )
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            logger.exception("Invalid automatic control settings")
        session.safety.settings = self.auto_settings
        self.connection_store = ConnectionProfileStore(self.paths.connections)
        self.circuit_logger = CircuitLogger(self.connection_store, self.circuit_readings, self, stale_after=session.config.stale_after_s)
        self.circuit_store = CircuitStore(self.paths.circuits)
        self.circuit_stamp = None
        self.circuit_watch = QTimer(self, interval=1000)
        self.circuit_watch.timeout.connect(self.check_circuit_file)
        self.startup_checks = StartupChecks(self.connection_store, self, logger_busy=self.logger_busy)
        resource = files("hp_atp").joinpath("locales", f"{settings.language}.json")
        self.labels = json.loads(resource.read_text(encoding="utf-8"))
        self.measurements = MeasurementRegistry(self.paths.settings.with_name("measurements.json"), self.channels,
                                                self.tr_key, session.config.actuators)
        self.registry_ready = False
        self.status_data = StatusPresenter(self.tr_key, self.startup_checks)
        self.control_data = ControlPresenter(self.tr_key)
        self.diagnostics = Diagnostics()
        data_directory = runtime_location(settings.data_directory)
        self.recorder = Recorder(data_directory, diagnostics=self.diagnostics)
        try:
            temperature_channels = {key for key, channel in self.channels.items() if channel.unit_si == "K"}
            properties = PropertyConfig.load(property_path, temperature_channels)
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).error("REFPROP configuration invalid: %s", exc)
            properties = PropertyConfig()
        self.property_service = PropertyService(properties, diagnostics=self.diagnostics)
        self.thermo = ThermoPage(self.tr_key, self.property_service)
        self.settings_page = PropertySettings(
            self.tr_key, properties, property_path, self.property_service, self.channels,
            change_allowed=lambda: self.recorder.state == "idle",
        )
        manager = config_manager if config_manager is not None else ConfigManager(self.paths.settings)
        self.language_settings = LanguageSettings(self.tr_key, manager, settings.language)
        self.diagnostic_panel = DiagnosticsPanel(self.tr_key, self.diagnostics, self.diagnostic_status, self.device_diagnostics)
        self.version_management = VersionManagement(self, manager.path.parent, data_directory)
        self.settings_hub = SettingsHub(
            self.tr_key, self.language_settings, StorageSettings(self.tr_key, manager, settings), self.settings_page,
            self.open_connection_settings, self.open_circuit_library, self.startup_checks, self.open_analysis_settings,
            self.diagnostic_panel, self.version_management,
        )
        self.result_cutoff = datetime.min.replace(tzinfo=UTC)
        self.last_system_state = session.state
        self.last_connected = session.connected
        self.recording_error = False
        variables = {
            key: (self.tr_key(key), channel.display_unit,
                  lambda value, c=channel: value * c.scale + c.offset)
            for key, channel in self.channels.items()
        }
        for key, spec in session.config.actuators.items():
            for prefix, label in (("set", "setpoint"), ("sent", "command"), ("fb", "feedback")):
                variables[f"{prefix}_{key}"] = (
                    f"{self.tr_key(key)} · {self.tr_key(label)}", spec.unit or self.tr_key("status"),
                    float,
                )
        for key, unit in METRICS.items():
            variables[key] = (self.tr_key(key), "°C" if key in {"te", "tc"} else unit,
                              (lambda value: value - 273.15) if key in {"te", "tc"} else float)
        for actuator in ("compressor", "eev"):
            for name in ("target", "actual", "error", "p", "i", "d", "calculated", "final"):
                key = f"auto_{actuator}_{name}"
                unit = "K" if name in ("target", "actual", "error") else session.config.actuators[actuator].unit
                variables[key] = (key, unit, float)
        for key in ("mode", "state", "protection"):
            variables[f"control_{key}"] = (f"Control {key} (code)", "", float)
        self.trend = TrendPage(self.tr_key, variables, 3600000 // session.config.sample_ms + 2, compact=True,
                               preference_path=self.paths.dashboard)
        self.secondary_trend = TrendPage(self.tr_key, variables.copy(), self.trend.buffer.capacity,
                                         initial=("sa_temperature", "sh"), compact=True, title="trend_secondary",
                                         preference_path=self.paths.dashboard)
        self.secondary_trend.buffer = self.trend.buffer
        self.secondary_trend.events = self.trend.events
        self.trend.user_marked.connect(self.persist_user_mark)
        self.secondary_trend.user_marked.connect(self.persist_user_mark)
        self.trend.link(self.secondary_trend)
        self._event_state = {}
        self.experiment = ExperimentPage(
            self.tr_key, self.recorder, session, self.open_trend, self.calculation_context,
            current_fluid=lambda: self.property_service.config.fluid,
            monitor_catalog=self.monitor_catalog, test_active=lambda: self.run_modes.mode == RunMode.TEST,
            run_mode=lambda: self.run_modes.mode,
        )
        self.plans = PlanPage(self.tr_key, PlanStore(self.paths.plans))
        experiment_tabs = QTabWidget()
        experiment_tabs.addTab(self.plans, self.tr_key("plan_tab"))
        experiment_tabs.addTab(self.experiment, self.tr_key("record_tab"))
        self.archive_page = ArchivePage(
            self.paths.settings.with_name("archive.json"), self.recorder.root / "ThermoLab_Data",
            lambda: self.engine, tr=self.tr_key,
        ) if background else None
        if self.archive_page:
            experiment_tabs.addTab(self.archive_page, "長期データ")
        experiment_tabs.currentChanged.connect(lambda _: self.experiment.update_controls())
        experiment_page = QWidget()
        experiment_layout = QVBoxLayout(experiment_page)
        experiment_layout.setContentsMargins(theme.PAGE_MARGIN, 14, theme.PAGE_MARGIN, 14)
        experiment_layout.addWidget(self.heading("experiment"))
        experiment_layout.addWidget(experiment_tabs, 1)
        self.home = HomePage(self.tr_key, self.channels, self.trend,
                             self.open_connection_settings, self.open_analysis_settings,
                             describe_device=self.describe_sensor_device, edit_limit=self.edit_monitor_limit,
                             layout_path=self.paths.dashboard, actuators=session.config.actuators,
                             submit=self.submit_home_actuator, secondary_trend=self.secondary_trend,
                             config_stability=self.open_stability_settings, show_limits=self.show_safety_limits,
                             status_actions={
                                 "status": (
                                     ("home_start", "start", "start", lambda: self.perform_control("start", session.start)),
                                     ("stop", "stop", "stop", lambda: self.perform_control("stop", session.stop)),
                                 ),
                                 "record": (
                                     ("record_start", "monitor_record_start", "record_start", self.start_home_recording),
                                     ("record_stop", "monitor_record_stop", "record_stop", self.stop_home_recording),
                                 ),
                             })
        self.logs = LogsPage(self.tr_key, lifecycle_log(settings.logging.directory))
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(800, 440)
        available = self.screen().availableGeometry()
        self.resize(min(1410, available.width() - 24), min(925, available.height() - 44))
        self.setStyleSheet(theme.stylesheet(settings.language))
        root = QWidget()
        root.setObjectName("workspace")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.topbar())
        middle = QHBoxLayout()
        middle.setSpacing(0)
        layout.addLayout(middle, 1)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(0, 10, 0, 8)
        self.sidebar.setFixedWidth(48)
        self.nav = QListWidget()
        self.nav.setObjectName("navigation")
        self.nav.setIconSize(QSize(20, 20))
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setAccessibleName(self.tr_key("navigation"))
        side.addWidget(self.nav, 1)
        self.nav_toggle = QPushButton(line_icon("expand"), "")
        self.nav_toggle.setToolTip(self.tr_key("expand_nav"))
        self.nav_toggle.setAccessibleName(self.tr_key("expand_nav"))
        self.nav_toggle.clicked.connect(self.toggle_navigation)
        toggle_row = QHBoxLayout()
        toggle_row.setContentsMargins(8, 0, 8, 0)
        toggle_row.addWidget(self.nav_toggle)
        side.addLayout(toggle_row)
        middle.addWidget(self.sidebar)
        self.stack = MonitorStack()
        middle.addWidget(self.stack, 1)
        self.pages = {}
        for page in ("home", "dashboard", "manual", "thermo", "experiment", "settings", "logs"):
            self.nav.addItem(NavigationItem(page, self.tr_key("control_page" if page == "manual" else page)))
            if page == "dashboard":
                widget = self.dashboard()
            elif page == "manual":
                widget = self.manual()
            elif page == "experiment":
                widget = experiment_page
            elif page == "settings":
                widget = self.settings_hub
            else:
                widget = getattr(self, page)
            self.pages[page] = self.stack.addWidget(widget)
        self.footer_bar = self.footer()
        layout.addWidget(self.footer_bar)
        self.footer_bar.hide()
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.stack.currentChanged.connect(self.page_changed)
        self.nav.setCurrentRow(self.pages["home"])
        self.update_navigation()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.sample)
        self.render_timer = QTimer(self, singleShot=True)
        self.render_timer.timeout.connect(lambda: self.diagnostics.measure("render", self.render, force=False))
        for trend in (self.trend, self.secondary_trend):
            trend.redraw_requested.connect(self.request_render)
        self.refresh()
        self.update_clock()
        self.timer.start(session.config.sample_ms)
        self.clock_timer = QTimer(self, interval=1000)
        self.clock_timer.timeout.connect(self.update_clock)
        self.clock_timer.start()
        self.reload_circuit()
        self.circuit_watch.start()
        self.startup_checks.changed.connect(self.update_startup_summary)
        self.startup_checks.changed.connect(self.request_render)
        self.startup_checks.start()
        if background:
            self.start_runtime()

    def start_runtime(self):
        session = self.session
        self.timer.stop()
        readings = CircuitReadings(self.channels)
        self.circuit_logger.readings = readings
        labels = dict(self.labels)
        model = ExperimentRuntime(session, self.recorder, self.property_service, readings,
                                  self.circuit_logger, self.diagnostics, self.stability.settings,
                                  lambda key: labels.get(key, key))
        self.recorder.archive_root = self.archive_page.root
        self.recorder.archive_rotation = self.archive_page.preferences.rotation
        self.recorder.archive_mode = self.archive_page.preferences.retention_mode
        self.recorder.archive_location_error = self.archive_page.location_error
        self.recorder.archive_project = self.archive_page.preferences.project_id
        model.recording_apparatus = self.archive_page.preferences.apparatus
        model.recording_build = build_identity()
        model.recording_circuit = asdict(self.active_circuit) if self.active_circuit else None
        if os.environ.get("THERMOLAB_SESSION"):
            model.maintenance_marker = installed_user_root() / "hardware-observed.json"
            model.hardware_observed = model.maintenance_marker.exists()
        model.test_path = self.paths.settings.with_name("protection-test.jsonl")
        model.configure(self.measurements.view(), self.monitor_catalog())
        self.engine = RuntimeThread(model, session.config.sample_ms / 1000)
        self.session = SessionView(self.engine, session.config)
        self.recorder = RecorderView(self.engine, self.recorder)
        self.property_service = PropertyView(self.engine, "properties")
        self.experiment.session, self.experiment.recorder = self.session, self.recorder
        self.thermo.service = self.settings_page.service = self.property_service
        self._runtime_options = None
        self._runtime_sequence = None
        self._runtime_epoch = None
        self._runtime_controls = None
        self.timer.start(min(100, session.config.sample_ms))
        self.consume_runtime()
        self.archive_page.start_recovery()

    def synchronize_runtime_options(self):
        options = (self.stack.currentWidget() is self.thermo or
                   (self.stack.currentWidget() is self.home and not self.home.sections["ph"].isHidden()),
                   dict(self.home.airflow_formulas), self.control_modes.currentData(), self.stability.settings,
                   dict(self.home.airflow_calibrations))
        if options != self._runtime_options:
            try:
                self.engine.submit("set_options", *options)
            except ValueError:
                return
            self._runtime_options = options

    def consume_runtime(self):
        self.synchronize_runtime_options()
        state = self.engine.snapshot
        self.run_modes.mode = state["mode"]
        sequence = state["sequence"]
        if self._runtime_epoch != state["epoch"]:
            self.trend.clear_live_data()
            self._runtime_epoch = state["epoch"]
        for epoch, frame, roles, monitor, stamp, controls in self.engine.take_events():
            if epoch != self._runtime_epoch:
                continue
            self.trend.capture_live(frame, roles, monitor, stamp)
            if state["mode"] == RunMode.SIMULATION:
                self.capture_control_trend(controls, stamp)
        self.trend.poll_history()
        self.secondary_trend.poll_history()
        self.circuit_readings.device_samples = state["raw_samples"]
        self.circuit_readings.device_errors = state["raw_errors"]
        self.circuit_data.diagram = state["diag"]
        model = self.circuit_data.model
        model.generation = state["generation"]
        model.frame, model.actual, model.formulas = state["frame"], state["actual"], state["formulas"]
        model.points, model.roles, model.cycle = state["points"], state["roles"], state["cycle"]
        self.monitor_frame, self.control_status = state["monitor"], state["control_status"]
        self.monitor_alarms, self.circuit_alarms = state["monitor_alarms"], state["circuit_alarms"]
        if state["mode"] == RunMode.HARDWARE:
            self.monitor_alarms = {key: label + f" · {self.tr_key('monitor_no_hardware_stop')}" if any(
                rule.key == key and rule.action == "stop" for rule in self.measurements.analysis.monitor_limits
            ) else label for key, label in self.monitor_alarms.items()}
        self._stability_result = state["stability"]
        self.recording_error = bool(state["record"]["error"])
        if self.recording_error:
            self.experiment.message.setText(state["record"]["error"])
        elif state["closed_recording"]:
            self.experiment.message.setText(self.tr_key("recording_stopped_connection"))
        if self.test_dialog is not None and state["test"] is not None:
            self.test_dialog.update_snapshot(model.actual)
            changed = dict(self.control_status)
            if changed != self._runtime_controls:
                self._runtime_controls = changed
                self.test_dialog.auto_live.setText(json.dumps(changed, indent=2) if changed else "")
        self.update_measurement_display()
        self._runtime_sequence = sequence

    def capture_control_trend(self, snapshot, now):
        if not snapshot:
            return
        for key, value in snapshot.items():
            if key.startswith("auto_") and value is not None:
                self.trend.buffer.append(key, now.timestamp(), value)
        for key, options in (
            ("mode", ("manual", "automatic")),
            ("state", ("Standby", "Pre-check", "Startup FF", "Running FB", "Shutdown", "Fault")),
            ("protection", ("clear", "warning", "limit", "stop")),
        ):
            self.trend.buffer.append(f"control_{key}", now.timestamp(), options.index(snapshot[key]))

    def topbar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("topbar")
        layout = QVBoxLayout(bar)
        layout.setContentsMargins(theme.PAGE_MARGIN, 6, theme.PAGE_MARGIN, 5)
        layout.setSpacing(3)
        brand_row = QHBoxLayout()
        brand = QVBoxLayout()
        brand.setSpacing(1)
        name = QLabel(APP_NAME)
        name.setObjectName("brand")
        brand.addWidget(name)
        brand_row.addLayout(brand, 1)
        self.mode = StatusBadge()
        self.mode.setObjectName("modeBadge")
        self.mode.hide()
        brand_row.addWidget(self.mode)
        self.simulation_button = ControlButton("simulation_toggle", "")
        self.simulation_button.clicked.connect(lambda: self.perform(self.toggle_simulation))
        brand_row.addWidget(self.simulation_button)
        self.mode_selector = QComboBox()
        for mode in (RunMode.SIMULATION, RunMode.HARDWARE):
            self.mode_selector.addItem(mode.value, mode)
        self.mode_selector.currentIndexChanged.connect(
            lambda: self.perform(lambda: self.switch_run_mode(self.mode_selector.currentData())))
        brand_row.addWidget(self.mode_selector)
        self.estop_button = QPushButton(self.tr_key("emergency"))
        self.estop_button.setObjectName("estop")
        self.estop_button.setAccessibleName(self.tr_key("emergency"))
        self.estop_button.setToolTip(self.tr_key("monitor_no_hardware_stop"))
        self.estop_button.setEnabled(False)
        self.estop_button.clicked.connect(lambda: self.perform_control("estop", self.session.emergency_stop))
        brand_row.addWidget(self.estop_button)
        measurements = QPushButton(self.tr_key("measurement"))
        measurements.setMinimumWidth(measurements.sizeHint().width())
        measurements.clicked.connect(self.open_measurement_registry)
        brand_row.addWidget(measurements)
        self.test_button = QPushButton(self.tr_key("test_mode"))
        self.test_button.setMinimumWidth(self.test_button.sizeHint().width())
        self.test_button.clicked.connect(self.open_protection_test)
        brand_row.addWidget(self.test_button)
        layout.addLayout(brand_row)
        self.alarm_banner = QLabel()
        self.alarm_banner.setObjectName("alarmBanner")
        self.alarm_banner.setWordWrap(False)
        self.alarm_banner.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.alarm_banner.hide()
        layout.addWidget(self.alarm_banner)
        self.header_status = QWidget()
        live = QHBoxLayout(self.header_status)
        live.setContentsMargins(0, 0, 0, 0)
        live.setSpacing(7)
        self.header_badges = {
            key: (AlarmIndicator if key == "alarm" else StatusBadge)(self.tr_key(label))
            for key, label in (("connection", "connection"), ("status", "system_state"),
                               ("record", "record_state"), ("alarm", "alarm"))
        }
        for badge in self.header_badges.values():
            live.addWidget(badge)
        live.addStretch()
        self.clock = QLabel()
        self.clock.setObjectName("clock")
        live.addWidget(self.clock)
        layout.addWidget(self.header_status)
        self.header_status.hide()
        return bar

    def footer(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("footer")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(theme.PAGE_MARGIN, 5, theme.PAGE_MARGIN, 5)
        self.status = StatusBadge()
        self.status.setWordWrap(False)
        layout.addWidget(self.status)
        layout.addStretch(1)
        self.diagnostics_button = QPushButton(self.tr_key("startup_checks"))
        self.diagnostics_button.setObjectName("startupSummary")
        self.diagnostics_button.clicked.connect(self.open_startup_report)
        layout.addWidget(self.diagnostics_button)
        self.footer_elapsed = QLabel()
        self.footer_elapsed.setObjectName("clock")
        layout.addWidget(self.footer_elapsed)
        return bar

    def toggle_navigation(self) -> None:
        compact = self.sidebar.maximumWidth() > 60
        self.sidebar.setFixedWidth(48 if compact else 206)
        label = self.tr_key("expand_nav" if compact else "collapse_nav")
        self.nav_toggle.setText("" if compact else label)
        self.nav_toggle.setToolTip(label)
        self.nav_toggle.setAccessibleName(label)
        self.nav_toggle.setIcon(line_icon("expand" if compact else "collapse"))
        self.update_navigation()

    def update_navigation(self) -> None:
        for row in range(self.nav.count()):
            self.nav.item(row).update_appearance(compact=self.sidebar.maximumWidth() <= 60,
                                                 selected=row == self.nav.currentRow())

    def calculation_context(self) -> dict[str, object]:
        if self.property_service.settings_pending:
            raise ValueError("busy")
        self.recording_error = False
        config = self.property_service.config
        return {
            "refrigerant": config.fluid,
            "refprop_version": self.property_service.version,
            "period_s": config.period_s,
            "approach_channels": config.approach,
        }

    def open_trend(self, path: Path) -> None:
        self.trend.load(path)
        self.nav.setCurrentRow(self.pages["home"])
        self.home.show_trend()

    def open_connection_settings(self) -> None:
        if self.protection_test is not None:
            return
        dialog = ConnectionDialog(self.tr_key, self.connection_store, self, bind_sensor=self.open_device_binding,
                                  logger_busy=self.logger_busy)
        result = dialog.exec()
        if result == QDialog.DialogCode.Accepted:
            self.startup_checks.start()
            self.reload_circuit()
        elif result == ConnectionDialog.logger_requested:
            self.open_logger_debug(dialog.logger_profile)
        elif result == ConnectionDialog.bench_requested:
            self.open_device_bench()
        dialog.deleteLater()

    def bench_logger_status(self):
        rows = {**self.startup_checks.rows, **self.startup_checks.runtime_rows}
        row = rows.get("device_logger")
        return {"connected": bool(row and row.tone == "ok"),
                "channels": len(self.channels),
                "last_valid": "未取得",
                "error": row.detail if row else "startup check 未完了"}

    def open_device_bench(self) -> None:
        if self.bench is not None or self.protection_test is not None or self.logger_debug is not None:
            return
        if self.recorder.state != "idle" or self.session.state not in {SystemState.IDLE, SystemState.DISCONNECTED}:
            QMessageBox.warning(self, "機器単体テスト",
                                "実験・記録の実行中は機器単体テストを開始できません。停止後に再実行してください。")
            return
        try:
            profiles = self.connection_store.load()
        except (ConfigError, OSError) as exc:
            QMessageBox.warning(self, "機器単体テスト", str(exc))
            return
        formulas = dict(getattr(self.home, "airflow_formulas", {}))
        ranges = self.home.airflow_ranges() if hasattr(self.home, "airflow_ranges") else {}
        service = BenchService(self.paths.settings.parent,
                               airflow_provider=lambda kind: (formulas.get(kind.value), ranges.get(kind.value)),
                               profiles=profiles, logger_status=self.bench_logger_status)
        dialog = DeviceBenchDialog(
            self.tr_key, service, profiles, parent=self,
            open_logger=lambda: self.open_logger_debug(profiles.logger),
            open_connections=self.open_connection_settings)
        self.bench = dialog
        try:
            dialog.exec()
        finally:
            self.bench = None
            dialog.deleteLater()

    def open_device_binding(self, source, board_id) -> None:
        self.open_measurement_registry(source, board_id)

    def open_measurement_registry(self, source="", board_id="", address="", calibration=None):
        from hp_atp.gui.measurement_registry import RegistryDialog

        if (self.protection_test is not None or not self.registry_ready or self.recorder.state != "idle"
                or self.session.state not in {SystemState.IDLE, SystemState.DISCONNECTED}):
            return
        try:
            profiles = self.connection_store.load()
        except ConfigError:
            return
        devices = (("HIOKI LR8450", ("logger", "")), ("YOKOGAWA WT1806R", ("meter", "")),
                   *((board.name, ("board", board.identifier)) for board in profiles.boards))

        def test_device():
            connections = ConnectionDialog(self.tr_key, self.connection_store, dialog, logger_busy=self.logger_busy)
            connections.tabs.setCurrentIndex({"board": 0, "logger": 1, "meter": 2}.get(dialog.selected_device()[0], 0))
            if connections.exec() == QDialog.DialogCode.Accepted:
                self.startup_checks.start()
                self.configure_runtime_logger(self.measurements.view())
            connections.deleteLater()

        dialog = RegistryDialog(
            self.measurements, self.circuit_readings, self.tr_key, self,
            source=source, board_id=board_id, address=address, calibration=calibration,
            devices=devices, test_device=test_device,
            discover=(lambda: self.open_logger_debug(owner=dialog)) if self.logger_debug is None else None,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.apply_registry()

    def apply_registry(self):
        data = self.measurements.view()
        self.circuit_data.set_diagram(data)
        self.configure_runtime_logger(data)
        self.home.set_circuit(self.measurements.view(visible=True), self.circuit.node_name)
        self.trend.register_measurements(self.measurements.items, self.measurements.analysis)
        self.secondary_trend.register_measurements(self.measurements.items, self.measurements.analysis)
        self.monitor_alarms = {}
        self.stability.reset()
        self.result_cutoff = datetime.now(UTC)

    def configure_runtime_logger(self, diagram):
        if self.engine:
            self.engine.invoke("configure", diagram, self.monitor_catalog())
        else:
            self.circuit_logger.configure(diagram)

    def switch_run_mode(self, mode):
        if self.engine:
            if self.logger_debug is not None:
                self.logger_debug.reject()
            self.startup_checks.network["device_logger"].cancel()
            self.engine.invoke("switch", RunMode(mode))
            self.consume_runtime()
            return

        def clear():
            if self.logger_debug is not None:
                self.logger_debug.reject()
            self.configure_runtime_logger(self.measurements.view())
            self.circuit_readings.device_samples.clear()
            self.circuit_readings.device_errors.clear()
            self.circuit_readings.history.clear()
            self.circuit_data.set_diagram(None)
            self.circuit_data.set_diagram(self.measurements.view())
            self.trend.clear_live_data()
            self.stability.reset()
            self.monitor_frame.clear()
            self.monitor_alarms = {}
            self.control_status.clear()
            self.automatic = self.test_automatic = None

        self.run_modes.switch(RunMode(mode), stop_recording=self.recorder.stop,
                              disconnect=lambda: self.session.connected and self.session.disconnect(), clear=clear)
        self.session.safety.mode = self.run_modes.mode
        self.session.safety.monitor_stop = False
        self.session.safety.mapped_inputs = {}

    def describe_sensor_device(self, binding):
        if not binding.source:
            return self.tr_key("data_offline")
        try:
            profiles = self.connection_store.load()
        except ConfigError:
            return self.tr_key("device_check_failed")
        if binding.source == "board":
            board = next((item for item in profiles.boards if item.identifier == binding.board_id), None)
            return f"{board.name} · RS-232C · {board.port or '—'}" if board else self.tr_key("data_offline")
        profile = profiles.logger if binding.source == "logger" else profiles.meter
        device = "LR8450" if binding.source == "logger" else "WT1806R"
        endpoint = f"{profile.host}:{profile.port}" if profile.host else profile.resource
        return f"{device} · {profile.transport.upper()} / {profile.protocol} · {endpoint or '—'}"

    def show_safety_limits(self):
        lines = []
        for level, thresholds in self.session.safety.thresholds.items():
            if not thresholds:
                continue
            lines.append(self.tr_key(f"safety_{level}"))
            for role, value in thresholds.items():
                display = f"{value / 1e6:.4g} MPa(a)" if role in ("high", "low") else f"{value - 273.15:.4g} °C"
                lines.append(f"  {self.tr_key(role)}  {display}")
        QMessageBox.information(self, self.tr_key("monitor_limits"), "\n".join(lines))

    def open_stability_settings(self):
        def apply(settings):
            write_json(self.stability_path, asdict(settings))
            self.stability = StabilityMonitor(settings)

        StabilityDialog(self.tr_key, self.stability.settings, self.monitor_catalog(), apply, self).exec()

    def open_protection_test(self):
        if self.test_dialog is not None:
            self.test_dialog.raise_()
            return
        nodes = [(item, item.name) for item in self.measurements.items if item.unit]
        if not nodes or self.session.state not in {SystemState.IDLE, SystemState.DISCONNECTED} or self.recorder.state != "idle":
            QMessageBox.information(self, self.tr_key("test_mode"), self.tr_key("test_entry_required"))
            return
        self.previous_mode = self.run_modes.mode
        self.switch_run_mode(RunMode.TEST)
        if self.logger_debug is not None:
            self.logger_debug.set_test_mode(True)
        self.protection_test = (TestView(self.engine, "test") if self.engine else
                                ProtectionTest(self.session.config, self.connection_store.path.with_name("protection-test.jsonl")))
        self.test_id = uuid4()
        self.monitor_alarms = {}
        self.circuit_readings.history.clear()
        dialog = ProtectionTestDialog(self.tr_key, self.protection_test, nodes, self.circuit_readings, self)
        self.test_dialog = dialog
        if self.engine:
            dialog.sh_value.textChanged.connect(lambda value: self.engine.submit("test_input", "sh", value))
        dialog.finished.connect(self.end_protection_test)
        dialog.show()
        self.refresh()

    def end_protection_test(self, _result):
        if self.test_dialog is None:
            return
        self.protection_test.restore()
        self.protection_test = None
        self.test_automatic = None
        self.control_status = {}
        self.test_id = None
        self.monitor_alarms = {}
        self.circuit_readings.history.clear()
        if self.logger_debug is not None:
            self.logger_debug.set_test_mode(False)
        self.test_dialog.deleteLater()
        self.test_dialog = None
        self.switch_run_mode(self.previous_mode)
        self.refresh()

    def open_logger_debug(self, profile=None, *, owner=None) -> None:
        if self.protection_test is not None:
            return
        if self.logger_debug is None:
            try:
                dialog = LoggerDebug(self.tr_key, self.connection_store, self.circuit_store, owner or self, profile=profile,
                                     bind_measurement=owner.select_logger if owner is not None else
                                     lambda address, calibration: self.open_measurement_registry(
                                         "logger", address=address, calibration=calibration,
                                     ))
            except (ConfigError, OSError) as exc:
                QMessageBox.warning(self, self.tr_key("logger_debug"), self.tr_key(str(exc)))
                return
            if self.engine:
                self.startup_checks.network["device_logger"].cancel()
                self.engine.invoke("debug_logger", True)
            else:
                self.circuit_logger.cancel()
            self.logger_debug = dialog
            if self.engine:
                dialog.sample.connect(lambda *args: self.engine.submit("debug_sample", *args))
                dialog.sample_unavailable.connect(lambda address, status: self.engine.submit(
                    "debug_sample", address, None, "", datetime.now(UTC), 1, status))
                dialog.disconnected.connect(lambda: self.engine.submit("debug_logger", True))
            else:
                dialog.sample.connect(lambda address, value, unit, stamp, lifetime: self.circuit_readings.set_device_value(
                    "logger", "", address, value, unit, stamp, lifetime,
                ))
                dialog.sample_unavailable.connect(lambda address, status: self.circuit_readings.clear_device_value(
                    "logger", "", address, status,
                ))
                dialog.disconnected.connect(lambda: self.circuit_readings.clear_source("logger"))
            dialog.binding_changed.connect(self.reload_circuit)
            dialog.finished.connect(self.close_logger_debug)
        self.logger_debug.show()
        self.logger_debug.raise_()

    def close_logger_debug(self, _result):
        if self.logger_debug is not None:
            self.logger_debug.deleteLater()
            self.logger_debug = None
            if self.engine:
                self.engine.invoke("debug_logger", False)
            self.reload_circuit()

    def open_analysis_settings(self, focus=None) -> None:
        previous = self.measurements.view()

        def persist(analysis):
            self.measurements.analysis = analysis
            self.measurements.save()

        dialog = AnalysisSettings(self.tr_key, previous, self.channels, self.circuit.node_name, persist, self, focus=focus)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.apply_registry()
        dialog.deleteLater()

    def monitor_catalog(self):
        diagram = self.measurements.view()
        return {
            **{f"measurement:{node.id}": node.name
               for node in diagram.layout.nodes if node.sensor},
            **{f"formula:{item.key}": item.name for item in diagram.analysis.formulas},
            **{f"enthalpy:{item.key}": f"{item.name} · {self.tr_key('enthalpy')}" for item in diagram.analysis.points},
            **{f"metric:{key}": self.tr_key(key) for key in METRICS},
        }

    def edit_monitor_limit(self, key):
        diagram = self.measurements.view()
        if not key:
            return
        tr = self.tr_key
        name = self.monitor_catalog().get(key, key)
        current = next((rule for rule in diagram.analysis.monitor_limits if rule.key == key), None)
        dialog = QDialog(self)
        dialog.setWindowTitle(f"{tr('monitor_limits')} · {name}")
        layout = QFormLayout(dialog)
        unit = self.monitor_frame[key].unit if key in self.monitor_frame else ""
        layout.addRow(QLabel(tr("monitor_limit_notice") + f"  {unit}"))
        lower = QLineEdit(str(current.lower) if current and current.lower is not None else "")
        upper = QLineEdit(str(current.upper) if current and current.upper is not None else "")
        action = QComboBox()
        for option in ("alarm", "stop"):
            action.addItem(tr(option), option)
        if current:
            action.setCurrentIndex(action.findData(current.action))
        layout.addRow(tr("monitor_lower"), lower)
        layout.addRow(tr("monitor_upper"), upper)
        layout.addRow(tr("monitor_action"), action)
        error = QLabel()
        layout.addRow(error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        layout.addRow(buttons)
        buttons.rejected.connect(dialog.reject)

        def commit():
            try:
                bounds = tuple(float(field.text().strip()) if field.text().strip() else None for field in (lower, upper))
                rules = tuple(rule for rule in diagram.analysis.monitor_limits if rule.key != key)
                if any(bound is not None for bound in bounds):
                    rules += (MonitorLimit(key, *bounds, action.currentData()),)
                self.measurements.analysis = replace(diagram.analysis, monitor_limits=rules)
                self.measurements.save()
            except (OSError, ConfigError, ValueError):
                error.setText(tr("monitor_limit_invalid"))
            else:
                dialog.accept()

        buttons.accepted.connect(commit)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.reload_circuit()
        dialog.deleteLater()

    def evaluate_monitor_limits(self, diagram, now, test):
        names = self.monitor_catalog()
        previous = self.monitor_alarms
        active = {}
        for rule in diagram.analysis.monitor_limits if diagram else ():
            sample = self.monitor_frame.get(rule.key)
            if sample is None or not rule.exceeded(sample.value):
                continue
            label = names.get(rule.key, rule.key)
            if rule.action == "stop" and test is None and not self.session.connected:
                label += f" · {self.tr_key('monitor_no_hardware_stop')}"
            active[rule.key] = label
            if rule.key not in previous:
                if rule.action == "stop" and test:
                    execute_protection_stop(test)
                if test:
                    test.record(now, "monitor:" + names.get(rule.key, rule.key), True,
                                "test_stop_command" if rule.action == "stop" else "alarm",
                                "test_stop_simulated" if rule.action == "stop" else "alarm",
                                condition=f"{rule.lower} / {rule.upper} {sample.unit}")
                else:
                    logger.warning("Monitor limit %s: %s %s (%s)", label, sample.value, sample.unit, rule.action)

        for key in previous.keys() - active.keys():
            if test:
                test.record(now, "monitor:" + names.get(key, key), False, "", "", condition="")
            else:
                logger.info("Monitor limit cleared: %s", previous[key])
        self.monitor_alarms = active
        if test is None:
            self.session.safety.monitor_stop = any(rule.action == "stop" and rule.key in active
                                                   for rule in diagram.analysis.monitor_limits)
            if self.session.safety.monitor_stop and self.session.state in {SystemState.RUNNING, SystemState.STOPPING}:
                self.session.protection_stop("monitor_threshold")

    def open_startup_report(self) -> None:
        self.nav.setCurrentRow(self.pages["settings"])
        self.settings_hub.show_section("startup_checks")

    def update_startup_summary(self) -> None:
        rows = self.startup_checks.snapshot()
        waiting = any(row.tone == "pending" for row in rows)
        issues = sum(row.tone == "warning" for row in rows)
        status = self.tr_key("device_checking" if waiting else ("startup_attention" if issues else "startup_ready"))
        count = f" {issues}" if issues and not waiting else ""
        self.diagnostics_button.setText(f"{self.tr_key('startup_checks')} · {status}{count}")
        self.diagnostics_button.setToolTip("\n".join(f"{self.tr_key(row.device)} · {self.tr_key(row.status)}" for row in rows))

    def configured_boards(self):
        try:
            return self.connection_store.load().boards
        except ConfigError:
            return ()

    def reload_circuit(self) -> None:
        self.circuit_stamp = self.circuit_file_stamp()
        try:
            library = self.circuit_store.load()
        except ConfigError as exc:
            self.circuit_error = self.tr_key(str(exc))
            diagram = None
        else:
            self.circuit_error = ""
            diagram = library.active
        self.circuit.set_board_names(self.configured_boards())
        self.circuit.set_layout(diagram.layout if diagram else CircuitLayout((), ()))
        self.circuit.setVisible(diagram is not None)
        self.circuit_name.setText(diagram.name if diagram else (self.circuit_error or self.tr_key("circuit_none")))
        self.settings_hub.update_diagram(diagram)
        self.active_circuit = diagram
        if self.engine:
            self.engine.submit("archive_diagram", asdict(diagram) if diagram else None)
        if not self.registry_ready:
            try:
                legacy = (() if diagram is None else
                          (diagram, *(item for item in library.circuits if item != diagram)))
                self.measurements.load(legacy)
            except (OSError, ValueError, KeyError, TypeError):
                logger.exception("Unable to load measurement registry")
            else:
                self.registry_ready = True
            self.apply_registry()
        else:
            try:
                profile = self.connection_store.load().logger
            except ConfigError:
                profile = None
            if profile != self.circuit_logger.profile:
                self.configure_runtime_logger(self.measurements.view())

    def circuit_file_stamp(self):
        try:
            info = self.circuit_store.path.stat()
            return info.st_mtime_ns, info.st_size
        except OSError:
            return None

    def check_circuit_file(self):
        if self.circuit_file_stamp() != self.circuit_stamp:
            self.reload_circuit()

    def open_circuit_library(self) -> None:
        if self.circuit_error and not self.repair_circuit_library():
            return
        dialog = CircuitManager(self.tr_key, self.circuit_store,
                                {item.id: item for item in self.measurements.items}, self.configured_boards(), self)
        dialog.exec()
        dialog.deleteLater()
        self.reload_circuit()

    def repair_circuit_library(self) -> bool:
        answer = QMessageBox.question(
            self, self.tr_key("circuit_library"),
            f"{self.circuit_error}\n\n{self.tr_key('circuit_recover_hint')}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        try:
            self.circuit_store.reset_to_template()
        except OSError as exc:
            QMessageBox.warning(self, self.tr_key("circuit_library"), str(exc))
            return False
        self.reload_circuit()
        return not self.circuit_error

    def open_startup_circuit(self) -> None:
        self.reload_circuit()
        if self.circuit_error and not self.repair_circuit_library():
            self.close()
            return
        if self.circuit_store.load().active is not None:
            self.nav.setCurrentRow(self.pages["dashboard"])
            return

        def save_first(diagram):
            library = self.circuit_store.load()
            if library.active is not None:
                raise ConfigError("circuit_changed")
            self.circuit_store.save(library.put(diagram))

        editor = CircuitEditor(self.tr_key, self.channels, self.configured_boards(), save_first, self, required=True)
        accepted = editor.exec() == QDialog.DialogCode.Accepted
        editor.deleteLater()
        if accepted:
            self.reload_circuit()
            self.nav.setCurrentRow(self.pages["dashboard"])
        else:
            self.close()

    def page_changed(self, index: int) -> None:
        self.header_status.setVisible(index != self.pages["home"])
        self.footer_bar.setVisible(index != self.pages["home"])
        self.update_navigation()
        if hasattr(self, "render_timer"):
            self.request_render()
        if index == self.pages.get("logs"):
            self.logs.refresh()

    def tr_key(self, key: str) -> str:
        return self.labels.get(key, key)

    def heading(self, key: str) -> QLabel:
        return SectionHeader(self.tr_key(key), page=True)

    def dashboard(self) -> QWidget:
        page = QWidget()
        body = QVBoxLayout(page)
        body.setContentsMargins(theme.PAGE_MARGIN, 14, theme.PAGE_MARGIN, 14)
        body.setSpacing(theme.GAP)
        body.addWidget(self.heading("dashboard"))
        circuit_header = QHBoxLayout()
        circuit_header.addWidget(SectionHeader(self.tr_key("cycle")), 1)
        manage_circuit = QPushButton(self.tr_key("circuit_library"))
        manage_circuit.clicked.connect(self.open_circuit_library)
        circuit_header.addWidget(manage_circuit)
        body.addLayout(circuit_header)
        self.circuit_name = QLabel()
        self.circuit_name.setObjectName("caption")
        self.circuit_name.setWordWrap(True)
        body.addWidget(self.circuit_name)
        self.circuit = Circuit(self.tr_key, CircuitLayout((), ()), self.channels)
        body.addWidget(self.circuit)
        monitor_header = QHBoxLayout()
        monitor_header.addWidget(SectionHeader(self.tr_key("measure")), 1)
        configure = QPushButton(self.tr_key("monitor_select"))
        configure.clicked.connect(lambda: self.open_analysis_settings())
        monitor_header.addWidget(configure)
        body.addLayout(monitor_header)
        self.channel_overview = self.home.measurement_view()
        self.channel_overview.setMinimumHeight(230)
        body.addWidget(self.channel_overview)
        return scrollable(page)

    def manual(self) -> QWidget:
        page = QWidget()
        body = QVBoxLayout(page)
        body.setContentsMargins(theme.PAGE_MARGIN, 14, theme.PAGE_MARGIN, 14)
        body.setSpacing(theme.GAP)
        body.addWidget(self.heading("control_page"))
        modes = QHBoxLayout()
        modes.addWidget(QLabel(self.tr_key("control_mode")))
        self.control_modes = QComboBox()
        self.control_modes.setAccessibleName(self.tr_key("control_mode"))
        self.control_modes.addItem(self.tr_key("manual"), "manual")
        self.control_modes.addItem(self.tr_key("automatic_control"), "automatic")
        modes.addWidget(self.control_modes)
        modes.addStretch()
        body.addLayout(modes)
        self.automatic_notice = QLabel(self.tr_key("automatic_unconfigured"))
        self.automatic_notice.setObjectName("caption")
        self.automatic_notice.setWordWrap(True)
        self.automatic_notice.hide()
        settings = QPushButton("自動制御設定")
        settings.clicked.connect(self.open_automatic_settings)
        body.addWidget(settings)
        self.automatic_live = QLabel()
        self.automatic_live.setWordWrap(True)
        body.addWidget(self.automatic_live)
        body.addWidget(self.automatic_notice)
        bar = QHBoxLayout()
        body.addLayout(bar)
        self.buttons = {}
        for key, operation in (
            ("start", self.session.start), ("stop", self.session.stop),
            ("estop", self.session.emergency_stop), ("reset", self.session.reset),
        ):
            button = ControlButton(key, self.tr_key(key))
            button.clicked.connect(lambda checked=False, control=key, action=operation:
                                   self.perform_control(control, action))
            self.buttons[key] = button
            bar.addWidget(button)
        options = QHBoxLayout()
        body.addLayout(options)
        options.addWidget(QLabel(self.tr_key("fault_test")))
        faults = QComboBox()
        self.faults = faults
        for key in ("none", "sensor", "high", "hot", "ack"):
            faults.addItem(self.tr_key(key), None if key == "none" else key)
        faults.currentIndexChanged.connect(lambda: self.perform(lambda: self.inject_fault(faults.currentData())))
        options.addWidget(faults)
        options.addStretch()
        self.message = QLabel()
        body.addWidget(self.message)
        panel = QFrame()
        panel.setObjectName("panel")
        table = QGridLayout(panel)
        table.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        table.setSpacing(8)
        body.addWidget(panel)
        for col, key in enumerate(("actuator", "draft", "setpoint", "command", "feedback", "status", "time", "apply")):
            table.addWidget(QLabel(self.tr_key(key)), 0, col)
        self.control = {}
        self.control_inputs = []
        for row, (key, spec) in enumerate(self.session.config.actuators.items(), 1):
            table.addWidget(QLabel(self.tr_key(key)), row, 0)
            spin = QDoubleSpinBox()
            spin.setDecimals(0 if key in {"relay", "eev", "sa_fan", "ea_fan"} else 1)
            spin.setRange(spec.min, spec.max)
            spin.setSingleStep(spec.step)
            spin.setValue(spec.initial)
            spin.setSuffix(f" {spec.unit}" if spec.unit else "")
            table.addWidget(spin, row, 1)
            self.control_inputs.append(spin)
            labels = [QLabel("—") for _ in range(5)]
            for col, label in enumerate(labels, 2):
                if col in (2, 3, 4, 6):
                    label.setFont(theme.number_font())
                table.addWidget(label, row, col)
            button = QPushButton(self.tr_key("apply"))
            button.clicked.connect(lambda checked=False, actuator=key, control=spin:
                                   self.perform(lambda: self.submit_setpoint(actuator, control.value())))
            table.addWidget(button, row, 7)
            self.control[key] = labels, button
        body.addWidget(SectionHeader(self.tr_key("history")))
        self.history = QTableWidget(0, 5)
        configure_table(self.history)
        self.history.setHorizontalHeaderLabels([self.tr_key(key) for key in ("time", "actuator", "setpoint", "status", "feedback")])
        self.history.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        body.addWidget(self.history, 1)
        self.home.control_modes.currentIndexChanged.connect(self.control_modes.setCurrentIndex)
        self.control_modes.currentIndexChanged.connect(self.home.control_modes.setCurrentIndex)
        self.control_modes.currentIndexChanged.connect(self.render)
        return scrollable(page)

    def submit_home_actuator(self, key, value):
        if self.control_modes.currentData() != "manual" or self.protection_test is not None:
            return None
        self.perform(lambda: self.submit_setpoint(key, value))
        return self.message.text() or self.tr_key("home_command_accepted")

    def submit_setpoint(self, key, value):
        if self.engine:
            return self.engine.invoke("setpoint", key, value)
        return self.session.submit(key, value)

    def inject_fault(self, fault):
        if self.engine:
            self.engine.invoke("inject", fault)
        else:
            self.session.inject(fault)

    def perform_control(self, key, operation) -> None:
        if self.run_modes.mode != RunMode.SIMULATION:
            return
        if key == "start" and any(
            rule.action == "stop" and rule.key in self.monitor_alarms
            for rule in self.measurements.analysis.monitor_limits
        ):
            self.message.setText(self.tr_key("start_unavailable"))
            return
        if key == "start" and self.control_modes.currentData() == "automatic":
            operation = self.start_automatic
        if key == "stop" and self.automatic:
            operation = self.stop_automatic
        if key == "reset" and self.automatic and self.automatic.state == "Fault":
            operation = self.reset_automatic
        if key in ("start", "reset"):
            answer = QMessageBox.question(
                self, self.tr_key(key), self.tr_key(f"confirm_{key}"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        if self.engine:
            if key in ("stop", "estop"):
                self.engine.stop_now("emergency_stop" if key == "estop" else "stop_control", emergency=key == "estop")
                return
            operation = lambda: self.engine.invoke("control_action", key, self.control_modes.currentData())
        self.perform(operation)

    def open_automatic_settings(self):
        def apply(document):
            settings = ControlSettings.from_document(document, self.session.config.actuators)
            if self.engine:
                self.engine.invoke("configure_controls", settings)
                write_json(self.auto_path, asdict(settings))
                self.auto_settings = settings
                return
            for controller in (self.automatic, self.test_automatic):
                if controller and any(not cfg.lower <= controller.outputs.get(key, cfg.lower) <= cfg.upper
                                      for key, cfg in settings.loops.items()):
                    raise ValueError("New bounds exclude the current output")
            write_json(self.auto_path, asdict(settings))
            self.auto_settings = settings
            self.session.safety.settings = settings
            for controller in (self.automatic, self.test_automatic):
                if controller:
                    controller.startup = settings.startup
                    controller.loops = settings.loops
                    if controller.state == "Running FB":
                        controller.feedback = {
                            key: Feedback(cfg, controller.outputs[key], controller.feedback[key].measurement,
                                          self.session.client.clock())
                            for key, cfg in settings.loops.items()
                        }
        AutomaticSettingsDialog(self.auto_settings, apply, self).exec()
        self.render()

    def control_decision(self, roles, now, *, test=False):
        mode = RunMode.TEST if test else self.run_modes.mode
        values = control_values(roles, now, self.session.config.stale_after_s, mode)
        healthy = all(key in values for key in REQUIRED_UNITS)
        if test:
            healthy = healthy and not self.protection_test.active
        else:
            healthy = healthy and self.session.measurements_fresh
        decision = self.session.safety.evaluate(roles, values, healthy=healthy,
                                                monitor_stop=bool(self.monitor_alarms) if test else None)
        return values, decision

    def control_output_allowed(self, key, value):
        decision = self.session.safety.command_decision(self.session)
        current = self.session.setpoints.get(key, self.session.feedback.get(key, 0.))
        return self.session.safety.output_allowed(decision, value, current)

    def start_automatic(self):
        if self.bench is not None:
            return
        if (self.run_modes.mode != RunMode.SIMULATION or not self.auto_settings
                or not isinstance(self.session.client, MockClient)
                or (self.automatic and self.automatic.state != "Standby")):
            raise ValueError("start_unavailable")
        settings = self.auto_settings
        values, decision = self.control_decision(
            self.circuit_readings.by_role(self.measurements.view(), self.circuit_data.frame), datetime.now(UTC),
        )
        if decision.level in ("stop", "limit") or "sa_temperature" not in values or not self.measurements.control_inputs["sh"]:
            raise ValueError("start_unavailable")
        initial = {key: cfg.lower for key, cfg in settings.loops.items()}
        self.session.start(initial=initial)
        self.automatic = AutomaticControl(settings.startup, settings.loops)
        self.automatic.start(self.session.client.clock(), initial)

    def stop_automatic(self):
        self.session.stop()
        self.automatic.stop()

    def reset_automatic(self):
        _, decision = self.control_decision(
            self.circuit_readings.by_role(self.measurements.view(), self.circuit_data.frame), datetime.now(UTC),
        )
        if decision.level not in ("clear", "warning") or self.monitor_alarms:
            raise ValueError("start_unavailable")
        self.session.reset()
        self.automatic.reset(True)

    def start_test_automatic(self):
        if self.engine:
            return self.engine.invoke("test_input", "start_control")
        if not self.auto_settings or not self.protection_test:
            raise ValueError("Configure automatic control before testing")
        if self.test_automatic and self.test_automatic.state != "Standby":
            raise ValueError("Test controller is already active or faulted")
        settings = self.auto_settings
        self.test_automatic = AutomaticControl(settings.startup, settings.loops)
        self.test_automatic.start(self.session.client.clock(), {key: cfg.lower for key, cfg in settings.loops.items()})

    def update_automatic(self, roles, result, now, *, test=False):
        controller = self.test_automatic if test else self.automatic
        settings = self.auto_settings
        if settings is None:
            return
        values, decision = self.control_decision(roles, now, test=test)
        inputs = {"compressor": values["sa_temperature"]} if "sa_temperature" in values else {}
        sh_key = self.measurements.control_inputs["sh"]
        if sh_key == "metric:sh":
            if result and result.timestamp and 0 <= (now - result.timestamp).total_seconds() < self.session.config.stale_after_s:
                if result.metrics["sh"].value is not None:
                    inputs["eev"] = result.metrics["sh"].value
        elif sh_key:
            mapped_sh = self.circuit_data.frame.get(sh_key)
            if mapped_sh is not None:
                sh_values = control_values({"sh": mapped_sh}, now, self.session.config.stale_after_s,
                                           RunMode.TEST if test else self.run_modes.mode)
                if "sh" in sh_values:
                    inputs["eev"] = sh_values["sh"]
        if test and self.test_dialog.sh_value.text().strip():
            try:
                sh = float(self.test_dialog.sh_value.text())
                if isfinite(sh):
                    inputs["eev"] = sh
                else:
                    inputs.pop("eev", None)
            except ValueError:
                inputs.pop("eev", None)
        if self.diagnostics.enabled and controller and controller.state == "Running FB":
            tick = self.session.client.clock()
            self.diagnostics.increment("overruns", sum(
                tick - loop.last > loop.config.period + self.session.config.sample_ms / 1000
                for loop in controller.feedback.values()))
        mode = "TEST" if test else self.control_modes.currentData()
        snapshot = advance_controller(self.session, controller, settings, decision, inputs, mode,
                                      self.protection_test if test else None)
        event = tuple(snapshot[key] for key in ("mode", "state", "protection", "reason"))
        if event != self.last_control_event:
            logger.info("Control %s at %s: %s", event, now.isoformat(), values)
            self.last_control_event = event
        self.control_status = snapshot
        if test:
            self.test_dialog.auto_live.setText(json.dumps(snapshot, indent=2))
        else:
            for key, value in snapshot.items():
                if key.startswith("auto_") and value is not None:
                    self.trend.buffer.append(key, now.timestamp(), value)
            for key, options in (
                ("mode", ("manual", "automatic")),
                ("state", ("Standby", "Pre-check", "Startup FF", "Running FB", "Shutdown", "Fault")),
                ("protection", ("clear", "warning", "limit", "stop")),
            ):
                self.trend.buffer.append(f"control_{key}", now.timestamp(), options.index(snapshot[key]))

    def toggle_simulation(self) -> None:
        if self.engine:
            return self.engine.invoke("toggle")
        if self.run_modes.mode != RunMode.SIMULATION:
            return
        if not self.session.connected:
            self.session.connect()
            return

        self.session.disconnect()
        if self.automatic and self.automatic.state != "Fault":
            self.automatic = None
        self.trend.clear_live_data()
        try:
            if self.recorder.monitor_channels is None:
                self.recorder.capture(self.session)
                self.recorder.stop()
        except OSError as exc:
            self.report_recording_failure(exc)

    def persist_user_mark(self, note: str) -> None:
        """Attach a manual trend marker to the running archive run when possible."""
        try:
            if self.engine:
                saved = self.engine.invoke("mark_event", note)
            else:
                saved = self.recorder.add_mark(note)
            if not saved:
                self.trend.message.setText(self.tr_key("trend_mark_not_recording"))
                self.trend.message.show()
        except (OSError, ValueError):
            logging.getLogger(__name__).exception("Manual event could not be archived")

    def start_home_recording(self) -> None:
        if self.bench is not None:
            return
        if not self.experiment.can_start() or self.recorder.state != "idle":
            return
        field = self.experiment.fields["name"]
        if not field.text().strip():
            name, accepted = QInputDialog.getText(self, self.tr_key("record_start"), self.tr_key("name"))
            if not accepted:
                return
            field.setText(name.strip())
        if self.experiment.can_start() and self.recorder.state == "idle":
            self.run_record_action(self.experiment.start)

    def stop_home_recording(self) -> None:
        if self.recorder.state != "idle":
            self.run_record_action(self.experiment.stop)

    def run_record_action(self, action) -> None:
        self.experiment.perform(action)
        self.render()
        if detail := self.experiment.message.text():
            QMessageBox.warning(self, self.tr_key("record_tab"), detail)

    def perform(self, operation) -> None:
        if self.protection_test is not None:
            return
        try:
            operation()
            self.message.clear()
        except (OSError, ValueError) as exc:
            self.message.setText(self.tr_key(str(exc)))
        self.refresh()

    def request_render(self):
        if not self.render_timer.isActive():
            self.render_timer.start(0)

    def refresh(self) -> None:
        self.sample()
        self.render_timer.stop()
        self.diagnostics.measure("render", self.render)

    def update_clock(self):
        clock_text = datetime.now().strftime("%H:%M:%S")
        if self.clock.text() != clock_text:
            self.clock.setText(clock_text)
        elapsed = self.session.elapsed
        duration = "—" if elapsed is None else str(timedelta(seconds=int(elapsed)))
        self.home.icon_values["elapsed"].update_value(duration, "neutral")
        if self.stack.currentWidget() is self.home:
            self.update_record_tooltip()
        footer = f"{self.tr_key('elapsed')}  {duration}"
        if self.footer_elapsed.text() != footer:
            self.footer_elapsed.setText(footer)

    def update_record_tooltip(self):
        started = self.recorder.started_at
        total = self.recorder.duration_since_start
        self.home.update_record_tooltip(
            started.astimezone().strftime("%Y-%m-%d %H:%M:%S") if started else "—",
            str(timedelta(seconds=int(total))) if total is not None else "—",
        )

    def logger_busy(self):
        return self.circuit_logger.worker is not None or self.logger_debug is not None

    def device_diagnostics(self):
        manager = self.circuit_logger.manager
        now = datetime.now(UTC)
        devices = {}
        for key, device in manager.all().items():
            name = {"logger": "LR8450", "meter": "WT1806R", "simulation": "Simulation"}.get(key, key)
            updated = dict(device.update_ms)
            devices[name] = {
                "state": str(device.state), "timeouts": device.timeouts, "reconnects": device.reconnects,
                "response_ms": device.response_ms, "sweep_ms": device.sweep_ms,
                "channels": {channel: {"age_ms": max(0, (now - sample.received_at).total_seconds() * 1000),
                                       "update_ms": updated.get(channel),
                                       "valid": sample.reason is None and (now - sample.received_at).total_seconds() < sample.expires_in,
                                       "timestamp_source": "device" if sample.measured_at else "pc_receive"}
                             for channel, sample in device.values},
            }
        return {"queue": self.engine.queue_length if self.engine else 0,
                "view_drops": self.engine.dropped_view_frames if self.engine else 0,
                "record": "record_error" if self.recording_error else
                          "diagnostics_finalizing" if getattr(self.recorder, "finalizing", None) else self.recorder.state,
                "devices": devices}

    def diagnostic_status(self):
        service = self.property_service
        task = f"{service.status} · {service.pending[0]}" if service.pending else service.status
        return task, self.recorder.files.queue_length if self.recorder.files else 0

    def sample(self) -> None:
        if self.engine:
            self.consume_runtime()
        else:
            self.sample_inline()
        self.check_render_revision()

    def sample_inline(self):
        self.diagnostics.sample_started()
        try:
            self.diagnostics.measure("sample", self.sample_cycle)
            self.update_measurement_display()
        except Exception:
            logger.exception("Monitoring/control cycle failed")
            if (self.run_modes.mode == RunMode.SIMULATION
                    and self.session.state in {SystemState.RUNNING, SystemState.STOPPING}):
                self.session.protection_stop("control_exception")

    def check_render_revision(self):
        revision = (
            self.run_modes.mode, self.session.state, self.session.connected, self.session.alarm,
            self.recorder.state, self.recording_error, bool(getattr(self.recorder, "finalizing", None)),
            self.circuit_logger.manager.snapshot("logger").state, self.circuit_data.generation,
            self.session.measurements_fresh, tuple(self.session.latest.items()),
            self.circuit_data.frame, self.circuit_data.model.cycle, self.circuit_data.points,
            self.property_service.status, self.property_service.test_status, id(self.property_service.diagram),
            self.property_service.version, self.circuit_alarms, tuple(self.monitor_alarms.items()),
            self.trend.buffer.revision, self.control_status, self.trend.history, self.secondary_trend.history,
        )
        if revision != getattr(self, "_render_revision", None):
            self._render_revision = revision
            self.request_render()

    def sample_cycle(self) -> None:
        self.diagnostics.measure("acquisition", poll_inputs, self.session, self.circuit_logger,
                                 self.run_modes.mode, self.previous_mode,
                    logger_debug=self.logger_debug is not None, testing=self.protection_test is not None)
        was_connected = self.last_connected
        self.last_connected = self.session.connected
        if (was_connected and not self.session.connected and self.recorder.state != "idle"
                and self.recorder.monitor_channels is None):
            try:
                self.recorder.capture(self.session)
                self.recorder.stop()
            except OSError as exc:
                self.report_recording_failure(exc)
            self.experiment.message.setText(self.tr_key("recording_stopped_connection"))
        if not self.session.measurements_fresh:
            self.result_cutoff = datetime.now(UTC)
        elif self.session.state != self.last_system_state:
            self.result_cutoff = max(point.timestamp for point in self.session.measurements.values())
        self.last_system_state = self.session.state
        diagram = self.measurements.view()
        now = datetime.now(UTC)
        test = self.protection_test
        self.circuit_data.update(
            session=self.session, property_service=self.property_service,
            want_diagram=(self.stack.currentWidget() is self.thermo or
                          (self.stack.currentWidget() is self.home and not self.home.sections["ph"].isHidden())), now=now,
            overrides=test.inputs if test else None,
            test_generation=(self.test_id, test.generation) if test else None,
            simulation=self.run_modes.mode == RunMode.SIMULATION,
            simulated=simulation_frame(self.session, self.run_modes.mode),
            airflow_formulas=self.home.airflow_formulas,
            airflow_ranges=self.home.airflow_ranges(),
        )
        if self.run_modes.mode == RunMode.SIMULATION:
            self.circuit_data.model.cycle = self.current_calculation()
        self.monitor_frame = monitor_values(diagram, self.circuit_data.model, self.circuit_readings)
        self.diagnostics.measure("protection", self.evaluate_monitor_limits, diagram, now, test)
        stability = self.stability.update(self.monitor_frame.get(self.stability.settings.key), now.timestamp())
        self._stability_result = stability
        frame = self.circuit_data.frame
        roles = self.circuit_data.model.roles
        if self.diagnostics.enabled:
            stale = {key for key, point in frame.items() if point.invalid_reason == "stale"}
            if self.session.connected and not self.session.measurements_fresh:
                stale.add("simulation frame")
            self.diagnostics.increment("stale", len(stale - getattr(self, "_diagnostic_stale", set())))
            self._diagnostic_stale = stale
        if test is not None:
            test.sample(roles, frame, now)
            self.diagnostics.measure("control", self.update_automatic, roles, self.circuit_data.model.cycle, now, test=True)
            self.test_dialog.update_snapshot(self.circuit_data.model.actual)
            self.trend.capture_live(frame, roles, self.monitor_frame, now)
            return
        configured = diagram and any(node.sensor and node.sensor.display_channel in REQUIRED_UNITS
                                     for node in diagram.layout.nodes)
        self.circuit_alarms = tuple(
            key for key, active in circuit_protection(self.session.config, roles, frame, now).items() if active
        ) if configured and self.run_modes.mode == RunMode.HARDWARE else ()
        if self.run_modes.mode == RunMode.SIMULATION:
            self.session.safety.mapped_inputs = roles
            self.diagnostics.measure("control", self.update_automatic, roles, self.current_calculation(), now)
            self.diagnostics.measure("dispatch", self.session.dispatch_commands)
        self.secondary_trend.poll_history()
        self.trend.poll_history()
        self.trend.capture_live(frame, roles, self.monitor_frame, now)
        try:
            self.recorder.capture_frame(
                self.session, frame, self.monitor_frame, self.control_status, now,
                stability=stability if self.stability.settings.key else None, cycle=self.current_calculation())
        except OSError as exc:
            self.report_recording_failure(exc)

    def update_measurement_display(self):
        if self.circuit_data.diagram is None:
            return
        present = (self.stack.currentIndex() in (self.pages["home"], self.pages["dashboard"])
                   or self.home.measurement_details.isVisible())
        display = (self.circuit_data.frame, self.circuit_data.formulas, self.circuit_data.points,
                   self.current_calculation(), tuple(self.home.precision.items()), self.circuit_data.generation, present)
        if display != getattr(self, "_measurement_display", None):
            self._measurement_display = display
            self.diagnostics.measure("measurements_gui", self.home.update_circuit_metrics,
                                     *display[:4], self.circuit_readings, present=present)

    def update_protection_panel(self, statuses, level, connected):
        grid = self.home.protection_grid
        limits = self.session.safety.thresholds
        stops = limits["stop"]

        def current(role, scale, offset, digits):
            sample = self.home.indicator_data.get(role)
            value = sample.value if sample is not None else None
            return f"{value * scale + offset:.{digits}f}" if isinstance(value, (int, float)) else "—"

        grid.set("high", f"{current('role:high', 1e-6, 0, 2)} / {stops['high'] / 1e6:.2f} MPa(a)")
        grid.set("low", f"{current('role:low', 1e-6, 0, 2)} / {stops['low'] / 1e6:.2f} MPa(a)")
        grid.set("discharge", f"{current('role:discharge', 1, -273.15, 1)} / "
                               f"{stops['discharge'] - 273.15:.1f} °C")
        grid.set("level", self.tr_key(f"monitor_protection_{level}"),
                 {"stop": "danger", "limit": "warning", "warning": "warning"}.get(level, "success"))
        reason = self.control_status.get("reason") or self.session.alarm
        grid.set("reason", self.tr_key(str(reason)) if reason else "—", "danger" if reason else "neutral")
        fresh = self.session.measurements_fresh
        grid.set("valid", "OK" if fresh else "NG", "success" if fresh else "warning")
        grid.set("comm", "OK" if connected else "NG", "success" if connected else "warning")
        simulation = self.run_modes.mode == RunMode.SIMULATION
        allowed = simulation and level != "stop"
        grid.set("permission", "OK" if allowed else self.tr_key("monitor_no_hardware_stop")
                 if not simulation else "NG", "success" if allowed else "warning")
        grid.set("latch", self.session.alarm or "—", "danger" if self.session.alarm else "neutral")

    def show_stability(self, result):
        tr = self.tr_key
        if self._event_state.get("stable_since") != result.stable_since:
            self._event_state["stable_since"] = result.stable_since
            if result.stable_since is not None:
                start = datetime.fromtimestamp(result.stable_since, UTC).astimezone().strftime("%H:%M:%S")
                self.trend.record_event("stability", tr("event_stability"),
                                        f"{tr('stability_valid_since')} {start}")
        grid = self.home.stability_grid
        settings = self.stability.settings
        if not settings.key:
            for key in ("status", "item", "window", "range", "stddev", "slope", "ratio", "stable"):
                grid.set(key, "—")
            return
        tone = {"stability_stable": "success", "stability_unstable": "warning"}.get(result.status, "neutral")
        grid.set("status", tr(result.status), tone)
        grid.set("item", self.tr_key(settings.key))
        grid.set("window", f"{settings.window_s:g} s")
        grid.set("range", f"{result.span:.4g}" if result.span is not None else "—")
        grid.set("stddev", f"{result.stddev:.4g}" if result.stddev is not None else "—")
        grid.set("slope", f"{result.slope:.4g}/s" if result.slope is not None else "—")
        grid.set("ratio", "—")
        if result.stable_since is not None:
            start = datetime.fromtimestamp(result.stable_since, UTC).astimezone().strftime("%H:%M:%S")
            seconds = max(0, int(datetime.now(UTC).timestamp() - result.stable_since))
            grid.set("stable", f"{start} · {timedelta(seconds=seconds)}")
        elif result.valid_since is not None:
            start = datetime.fromtimestamp(result.valid_since, UTC).astimezone().strftime("%H:%M:%S")
            grid.set("stable", f"{tr('stability_valid_since')} {start}")
        else:
            grid.set("stable", "—")

    def report_recording_failure(self, error: OSError) -> None:
        logger = logging.getLogger(__name__)
        logger.error("Recording stopped after write failure: %s", error)
        try:
            self.recorder.stop()
        except OSError as drain_error:
            logger.error("Could not drain experiment writes: %s", drain_error)
        self.recording_error = True
        self.experiment.message.setText(str(error))
        self.experiment.update_controls()

    def render(self, *, force=True) -> None:
        available = bool(self.property_service.version)
        if getattr(self, "_ph_available", None) != available:
            self._ph_available = available
            self.home.set_ph_available(available)
        self.update_measurement_display()
        result = self.current_calculation()
        if self.settings_page.isVisible():
            self.settings_page.update_status()
        self.startup_checks.update_refprop(self.property_service)
        if self.engine:
            self.startup_checks.update_runtime(self.circuit_logger.manager.all())
        if self.stack.currentWidget() is self.thermo:
            if self.measurements.analysis.points:
                self.thermo.update_results(self.custom_cycle(), tuple(point.key for point in self.measurements.analysis.points),
                                           self.tr_key("test_mode") if self.protection_test else self.run_modes.mode.name)
            else:
                self.thermo.update_results(result)
        state = self.session.state
        connected = self.session.connected
        snapshot = self.status_data.snapshot(
            session=self.session, recorder=self.recorder, recording_error=self.recording_error,
            circuit_readings=self.circuit_readings,
        )
        statuses = dict(snapshot.statuses)
        if not connected and self.protection_test is None and self.circuit_alarms:
            statuses["alarm"] = (" / ".join(self.tr_key("protection_" + key) for key in self.circuit_alarms), "danger")
        if self.monitor_alarms:
            statuses["alarm"] = (" / ".join((*self.monitor_alarms.values(),
                                             *([statuses["alarm"][0]] if statuses["alarm"][1] == "danger" else []))),
                                 "danger")
        devices = snapshot.devices
        if connected:
            statuses["connection"] = (self.tr_key("monitor_virtual_connected"), "simulation")
        elif self.engine and self.run_modes.mode == RunMode.HARDWARE:
            logger_state = self.circuit_logger.manager.snapshot("logger").state
            tones = {"receiving": "success", "connected": "primary", "connecting": "pending",
                     "reconnecting": "warning", "timeout": "danger", "error": "danger"}
            statuses["connection"] = (self.tr_key("link_" + logger_state), tones.get(logger_state, "neutral"))
            statuses["status"] = (self.tr_key("hardware_monitor_only"), "primary")
        self.record_status_events(statuses, state, connected)
        if self.stack.currentWidget() is self.home:
            self.home.update_indicators(self.monitor_frame, self.monitor_catalog(), self.measurements.control_inputs)
            self.show_stability(self._stability_result)
            hardware = self.run_modes.mode == RunMode.HARDWARE
            self.home.hardware_notice.setVisible(hardware)
            self.home.update_data(statuses)
            self.update_record_tooltip()
            self.home.update_quick_status(
                devices=devices,
                enabled={"home_start": connected and state == SystemState.IDLE
                                                and self.session.measurements_fresh
                                                and (self.control_modes.currentData() == "manual" or self.auto_settings is not None),
                         "stop": connected and state == SystemState.RUNNING,
                         "record_start": self.experiment.can_start() and self.recorder.state == "idle",
                         "record_stop": self.recorder.state != "idle"},
            )
            if self.trend.isVisible():
                self.diagnostics.measure("trend", self.trend.draw)
            if self.secondary_trend.isVisible():
                self.diagnostics.measure("trend", self.secondary_trend.draw)
            summary = self.control_status
            mode = self.tr_key(self.control_modes.currentData()) if not hardware else self.tr_key("hardware_monitor_only")
            phase = self.tr_key(str(summary.get("state", "Standby")))
            reason = summary.get("reason") or self.session.alarm
            if hardware and self.circuit_alarms:
                reason = statuses["alarm"][0]
            level = summary.get("protection") or ("stop" if self.session.alarm else "clear")
            grid = self.home.control_grid
            grid.set("mode", mode)
            grid.set("phase", phase)
            grid.set("protection", self.tr_key(f"monitor_protection_{level}"),
                     {"stop": "danger", "limit": "warning", "warning": "warning"}.get(level, "success"))
            for label, key, unit, offset in (("sa", "compressor", "°C", -273.15), ("sh", "eev", "K", 0)):
                target = summary.get(f"auto_{key}_target")
                actual = summary.get(f"auto_{key}_actual")
                error = summary.get(f"auto_{key}_error")
                measured = self.home.indicator_data.get("role:sa_temperature" if key == "compressor" else "role:sh")
                if actual is None and measured is not None:
                    actual = measured.value
                display = (lambda value, shift=offset: f"{value + shift:.1f}" if isinstance(value, (int, float)) else "—")
                error_text = f"{error:.1f}" if isinstance(error, (int, float)) else "—"
                grid.set(label, f"{display(target)} / {display(actual)} / {error_text}")
                grid.set_label_unit(label, unit if unit == "K" else f"{unit}/K")
            grid.set("ff", "—")
            outputs = [summary.get(f"auto_{key}_final") for key in ("compressor", "eev")]
            grid.set("output", " / ".join(f"{value:g}" if isinstance(value, (int, float)) else "—" for value in outputs))
            grid.set("reason", self.tr_key(str(reason)) if reason else "—", "danger" if reason else "neutral")
            fresh = self.session.measurements_fresh
            grid.set("valid", "OK" if fresh else "NG", "success" if fresh else "warning")
            self.update_protection_panel(statuses, level, connected)
            limits = self.session.safety.thresholds
            references = [(key, value, self.tr_key(f"safety_{severity}"), theme.DANGER if severity == "stop" else theme.WARNING)
                          for severity, row in limits.items() for key, value in row.items()]
            if self.auto_settings:
                references.extend((key, self.auto_settings.loops[actuator].target, self.tr_key("setpoint"), theme.SUCCESS)
                                  for key, actuator in (("sa_temperature", "compressor"), ("sh", "eev")))
            for trend in (self.trend, self.secondary_trend):
                if not trend.isVisible():
                    continue
                trend.set_references(references)
                stability_result = self.stability.result if trend.history_path is None else StabilityResult("stability_waiting")
                trend.graph.show_stability_intervals(stability_result, trend.buffer.latest)
            if self.measurements.analysis.points:
                self.home.circuit_ph.update_points(
                    self.measurements.analysis.points, self.circuit_data.points,
                    self.property_service.diagram, self.property_service.version,
                )
            else:
                self.home.circuit_ph.update_cycle(result, self.property_service.diagram, self.property_service.version)
        testing = self.protection_test is not None
        self.mode.update_value(self.tr_key("test_mode") if testing else self.run_modes.mode.name,
                               "danger" if testing else snapshot.mode_tone)
        blocked = self.mode_selector.blockSignals(True)
        self.mode_selector.setCurrentIndex(0 if self.run_modes.mode == RunMode.SIMULATION
                                           or (testing and self.previous_mode == RunMode.SIMULATION) else 1)
        self.mode_selector.blockSignals(blocked)
        self.mode_selector.setEnabled(not testing)
        self.mode_selector.setVisible(not testing)
        self.mode.setVisible(testing)
        self.simulation_button.setDisabled(self.run_modes.mode != RunMode.SIMULATION)
        for key, badge in self.header_badges.items():
            badge.update_value(*statuses[key])
        self.update_alarm_banner(statuses.get("alarm", ("—", "neutral")), connected)
        self.status.update_value(self.tr_key("test_mode_notice") if testing else snapshot.footer_text,
                                 "danger" if testing else snapshot.data_tone)
        self.simulation_button.setText(self.tr_key("monitor_disconnect_virtual" if connected else "monitor_connect_virtual"))
        if self.circuit.isVisible() and self.active_circuit:
            frame = self.circuit_data.frame
            references = {node.id: frame.get(node.sensor.measurement_id or node.id)
                          for node in self.active_circuit.layout.nodes if node.sensor}
            self.circuit.update_readings({key: value for key, value in references.items() if value}, by_sensor=True)
        manual_control = self.control_modes.currentData() == "manual"
        mode_controls = (self.run_modes.mode == RunMode.SIMULATION
                         and state in (SystemState.DISCONNECTED, SystemState.IDLE))
        self.control_modes.setEnabled(mode_controls)
        self.home.control_modes.setEnabled(mode_controls)
        if force or self.stack.currentWidget() is self.home:
            self.render_actuators(frame=self.circuit_data.frame, connected=connected, testing=testing,
                                  manual_control=manual_control, state=state)
        if force or self.experiment.isVisible():
            self.experiment.update_controls()
        if force or self.stack.currentIndex() == self.pages["manual"]:
            self.render_manual(manual_control, connected, testing, state)

    def record_status_events(self, statuses, state, connected):
        """Publish run, control, protection and communication transitions to the trend."""
        tr = self.tr_key
        summary = self.control_status
        protection = summary.get("protection") or ("stop" if self.session.alarm else "clear")
        pairs = (
            ("record", self.recorder.state, "run", tr("event_run"),
             f"{tr('record_state')} · {self.recorder.state}"),
            ("session", str(state), "run", tr("event_run"), tr(str(state))),
            ("mode", self.run_modes.mode.name, "control", tr("event_control"), self.run_modes.mode.name),
            ("control", summary.get("state"), "control", tr("event_control"),
             f"{tr(str(summary.get('state', 'Standby')))} · {self.tr_key(self.control_modes.currentData())}"),
            ("protection", protection, "protection", tr("event_protection"),
             statuses.get("alarm", ("", ""))[0]),
            ("comm", connected, "comm", tr("event_comm"),
             tr("monitor_virtual_connected") if connected else tr("disconnected")),
        )
        seeding = not self._event_state
        for key, value, category, label, detail in pairs:
            if self._event_state.get(key) == value:
                continue
            self._event_state[key] = value
            if not seeding:
                self.trend.record_event(category, label, detail)

    def update_alarm_banner(self, alarm, connected):
        """Keep the software emergency stop and the active alarm in the fixed top bar."""
        simulation = self.run_modes.mode == RunMode.SIMULATION
        self.estop_button.setEnabled(simulation and connected)
        self.estop_button.setToolTip(self.tr_key("emergency") if simulation and connected
                                     else self.tr_key("monitor_no_hardware_stop"))
        text, tone = alarm
        if tone in ("danger", "warning") and text and text != "—":
            banner = f"{self.tr_key('alarm')}  {text}"
            if self.alarm_banner.text() != banner:
                self.alarm_banner.setText(banner)
            if self.alarm_banner.property("tone") != tone:
                self.alarm_banner.setProperty("tone", tone)
                self.alarm_banner.style().unpolish(self.alarm_banner)
                self.alarm_banner.style().polish(self.alarm_banner)
            self.alarm_banner.show()
        else:
            self.alarm_banner.hide()

    def render_actuators(self, *, frame, connected, testing, manual_control, state):
        hardware = self.run_modes.mode == RunMode.HARDWARE
        targets = {key: sample.value_si for key in self.session.config.actuators
                   if (sample := frame.get(f"set_{key}")) and sample.valid}
        feedback = {key: sample.value_si for key in self.session.config.actuators
                    if (sample := frame.get(f"fb_{key}")) and sample.valid}
        sent = {key: sample.value_si for key in self.session.config.actuators
                if (sample := frame.get(f"sent_{key}")) and sample.valid}
        for key, value in sent.items():
            previous = self._event_state.get(f"sent_{key}")
            self._event_state[f"sent_{key}"] = value
            step = self.session.config.actuators[key].step or 1e-9
            if previous is not None and value is not None and abs(value - previous) >= step:
                self.trend.record_event("actuator", self.tr_key(key),
                                        f"{self.tr_key('command')} {value:g}")
        statuses = {key: ("SIMULATED" if connected and not testing else
                          frame[f"fb_{key}"].invalid_reason or "logger_received" if f"fb_{key}" in frame else "data_offline")
                    for key in self.session.config.actuators}
        self.home.update_actuators(self.session.feedback if connected and not testing else feedback,
                                   manual=manual_control and not hardware, targets=targets, sent=sent, statuses=statuses,
                                   airflow={fan: sample.value_si * 3600 for fan, channel in AIRFLOW_CHANNELS.items()
                                            if (sample := frame.get(channel)) and sample.valid},
                                   source="MEASURED" if hardware else "TEST_INPUT" if testing else "SIMULATED",
                                   enabled=manual_control and connected and state == SystemState.RUNNING and not testing,
                                   events={key: (str(update.status), update.reason, update.timestamp.astimezone().strftime("%H:%M:%S"))
                                           for key, (_, update) in self.session.latest.items()} if connected else {})
    def render_manual(self, manual_control, connected, testing, state):
        controls = self.control_data.snapshot(session=self.session, manual_control=manual_control)
        self.automatic_notice.setVisible(not manual_control)
        status = self.control_status if not manual_control else {}
        if status != getattr(self, "_shown_control_status", None):
            self._shown_control_status = dict(status)
            self.automatic_live.setText(json.dumps(dict(status), indent=2) if status else "")
        if self.auto_settings:
            self.automatic_notice.setText("シミュレーション専用")
        for key, enabled in controls.buttons.items():
            if key == "start" and not manual_control:
                enabled = bool(self.auto_settings and connected and state == SystemState.IDLE
                               and self.session.measurements_fresh
                               and (self.session.automatic in (None, "Standby") if self.engine
                                    else not self.automatic or self.automatic.state == "Standby"))
            self.buttons[key].setEnabled(enabled and not testing)
        self.faults.setEnabled(connected)
        for spin in self.control_inputs:
            spin.setEnabled(manual_control)
        for key, (labels, button) in self.control.items():
            values = controls.values[key]
            for label, value in zip(labels, values, strict=True):
                label.setText(value)
            button.setEnabled(manual_control and connected and state == SystemState.RUNNING)
        if controls.history_rows is not None:
            self.history.setRowCount(len(controls.history_rows))
            for row, values in enumerate(controls.history_rows):
                for col, value in enumerate(values):
                    self.history.setItem(row, col, QTableWidgetItem(value))

    def custom_cycle(self) -> CycleResult | None:
        return self.circuit_data.custom_cycle(self.property_service)

    def current_calculation(self) -> CycleResult | None:
        if self.engine:
            return self.circuit_data.model.cycle
        if self.run_modes.mode != RunMode.SIMULATION:
            return self.circuit_data.model.cycle
        result = self.property_service.result
        if not self.session.measurements_fresh or result is None:
            return None
        stamp = result.timestamp
        age_limit = timedelta(seconds=max(3.0, self.property_service.config.period_s * 2))
        return result if stamp and stamp >= self.result_cutoff and datetime.now(UTC) - stamp <= age_limit else None

    def closeEvent(self, event) -> None:
        self.timer.stop()
        self.render_timer.stop()
        self.clock_timer.stop()
        self.diagnostic_panel.close_sampling()
        self.circuit_watch.stop()
        self.startup_checks.close()
        if not self.engine:
            self.circuit_logger.cancel()
        if self.test_dialog is not None:
            self.test_dialog.finished.disconnect(self.end_protection_test)
            self.protection_test.restore()
            self.test_dialog.close()
            self.test_dialog = self.protection_test = None
        if self.logger_debug is not None:
            self.logger_debug.finished.disconnect(self.close_logger_debug)
            self.logger_debug.close()
        if self.engine:
            self.engine.close()
        else:
            if self.session.connected:
                self.session.disconnect()
            try:
                self.recorder.capture(self.session)
                self.recorder.stop()
            except OSError as exc:
                self.report_recording_failure(exc)
        if self.archive_page:
            self.archive_page.close_worker()
        self.experiment.close_worker()
        self.trend.close_worker()
        self.secondary_trend.close_worker()
        if not self.engine:
            self.property_service.close()
        super().closeEvent(event)
