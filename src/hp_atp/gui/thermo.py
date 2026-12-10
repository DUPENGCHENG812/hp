from collections import deque
from collections.abc import Callable
import json
from math import isfinite
from pathlib import Path

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from PySide6.QtCore import QSize
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from hp_atp.gui import theme
from hp_atp.gui.components import SectionHeader, configure_table, line_icon
from hp_atp.thermodynamics.config import FLUID_FILES, PropertyConfig
from hp_atp.thermodynamics.cycle import CycleResult, METRICS

CYCLE_ORDER = ("compressor_in", "compressor_out", "hx_out", "eev_in", "eev_out",
               "evap_out", "accumulator_out", "compressor_in")


class PlotToolbar(NavigationToolbar2QT):
    tools = {
        "home": "home", "back": "back", "forward": "forward", "move": "pan",
        "zoom_to_rect": "zoom", "subplots": "subplots", "qt4_editor_options": "settings",
        "filesave": "save",
    }

    def __init__(self, canvas, parent):
        super().__init__(canvas, parent)
        self.setObjectName("plotToolbar")
        self.setIconSize(QSize(20, 20))

    def _icon(self, name):
        glyph = self.tools.get(Path(name).stem)
        return line_icon(glyph, theme.TEXT, disabled=True) if glyph else super()._icon(name)


def metric_display_units(key):
    unit = METRICS[key]
    if unit == "W":
        unit, scale, offset = "kW", 0.001, 0
    elif key in {"te", "tc"}:
        unit, scale, offset = "°C", 1, -273.15
    elif key == "efficiency":
        unit, scale, offset = "%", 100, 0
    else:
        scale, offset = 1, 0
        unit = "" if unit == "1" else unit
    return unit, scale, offset


def display_metric(key, metric):
    unit, scale, offset = metric_display_units(key)
    return ("N/A" if metric.value is None else f"{metric.value * scale + offset:.3g} {unit}".strip())


class ThermoPage(QWidget):
    def __init__(self, tr, service):
        super().__init__()
        self.tr, self.service = tr, service
        self.current = self.background = None
        self.fluid = service.config.fluid
        self.comparisons = deque(maxlen=5)
        self.origin = "SIMULATION"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.PAGE_MARGIN, 14, theme.PAGE_MARGIN, 14)
        layout.addWidget(SectionHeader(tr("thermo"), page=True))
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        fig = Figure(layout="tight", facecolor=theme.SURFACE)
        self.canvas = FigureCanvasQTAgg(fig)
        self.axes = fig.add_subplot()
        self.axes.set_facecolor(theme.SURFACE)
        ink = theme.MUTED
        self.axes.tick_params(colors=ink)
        for spine in self.axes.spines.values():
            spine.set_color(theme.BORDER)
        self.axes.set_xlabel("h [kJ/kg]", color=ink)
        self.axes.set_ylabel("p [MPa(a)]", color=ink)
        self.axes.grid(color=theme.BORDER, linewidth=0.8)
        self.cycle_line, = self.axes.plot([], [], color=theme.SIMULATION, marker="o", lw=2, label="SIMULATION")
        self.background_artists = []
        self.scale = QCheckBox(tr("log_pressure"))
        self.scale.setChecked(True)
        self.scale.toggled.connect(self.set_scale)
        bar.addWidget(self.scale)
        for key, callback in (("compare", self.compare), ("save_cycle", self.save_cycle), ("load_cycle", self.load_cycle), ("clear", self.clear)):
            button = QPushButton(tr(key))
            button.clicked.connect(callback)
            bar.addWidget(button)
        layout.addWidget(PlotToolbar(self.canvas, self))
        layout.addWidget(self.canvas, 3)
        self.table = QTableWidget(0, 8)
        configure_table(self.table)
        self.table.setHorizontalHeaderLabels([tr("state_point"), "MPa(a)", "°C", "kJ/kg", "J/(kg·K)",
                                              "kg/m³", "x", tr("source")])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 2)
        self.set_scale(True)

    def set_scale(self, enabled):
        self.axes.set_yscale("log" if enabled else "linear")
        self.redraw()

    def redraw(self, autoscale=True):
        if autoscale:
            self.axes.relim()
            self.axes.autoscale_view()
        self.canvas.draw_idle()

    def compare(self):
        x, y = self.cycle_line.get_data()
        if not any(value == value for value in y):
            return
        self.add_comparison(x, y)

    def add_comparison(self, x, y):
        if len(self.comparisons) == self.comparisons.maxlen:
            self.comparisons.popleft().remove()
        line, = self.axes.plot(x, y, "--", color=theme.CURVES[1], alpha=0.8, lw=1)
        self.comparisons.append(line)
        self.redraw()

    def save_cycle(self):
        x, y = self.cycle_line.get_data()
        if self.current is None or not any(isfinite(value) for value in y):
            return
        filename, _ = QFileDialog.getSaveFileName(self, self.tr("save_cycle"), f"{self.origin}_cycle.json", "JSON (*.json)")
        if filename:
            try:
                data = {"schema_version": 1, "origin": self.origin, "fluid": self.service.config.fluid,
                        "source": str(self.current.source), "timestamp": self.current.timestamp.isoformat(),
                        "h_kj_kg": [value if isfinite(value) else None for value in x],
                        "p_mpa_abs": [value if isfinite(value) else None for value in y]}
                Path(filename).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as exc:
                self.status.setText(str(exc))

    def load_cycle(self):
        filename, _ = QFileDialog.getOpenFileName(self, self.tr("load_cycle"), "", "JSON (*.json)")
        if not filename:
            return
        try:
            path = Path(filename)
            if path.stat().st_size > 65536:
                raise ValueError("Cycle comparison file is too large")
            data = json.loads(path.read_text(encoding="utf-8"))
            x, y = data["h_kj_kg"], data["p_mpa_abs"]
            if (data["schema_version"] != 1 or data["origin"] not in ("SIMULATION", "HARDWARE")
                    or data["fluid"] != self.service.config.fluid
                    or not 1 <= len(x) == len(y) <= 100):
                raise ValueError("Incompatible simulation cycle")
            if any(value is not None and not isfinite(value) for value in (*x, *y)):
                raise ValueError("Invalid cycle point")
            self.add_comparison([float("nan") if v is None else v for v in x],
                                [float("nan") if v is None else v for v in y])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.status.setText(str(exc))

    def clear(self):
        while self.comparisons:
            self.comparisons.popleft().remove()
        self.redraw()

    def update_results(self, result: CycleResult | None, order=None, origin="SIMULATION") -> None:
        service = self.service
        self.origin = origin
        self.cycle_line.set_label(origin)
        self.status.setText(service.diagram_error or service.status)
        if service.config.fluid != self.fluid:
            self.fluid = service.config.fluid
            self.clear()
        if service.diagram is not self.background:
            self.background = service.diagram
            for artist in self.background_artists:
                artist.remove()
            self.background_artists = []
            if self.background:
                for label, points in self.background.lines.items():
                    boundary = label in {"x = 0", "x = 1"}
                    color = theme.PRIMARY if boundary else theme.DISABLED
                    artist, = self.axes.plot([h / 1000 for h, _ in points], [p / 1e6 for _, p in points],
                                             "-" if boundary else "--", color=color, linewidth=1)
                    artist.set_label(label)
                    self.background_artists.append(artist)
                    tail = next(((h, p) for h, p in reversed(points) if h == h and p > 0), None)
                    if tail and not boundary:
                        tag = self.axes.annotate(label, (tail[0] / 1000, tail[1] / 1e6),
                                                 color=color, fontsize=7, clip_on=True)
                        self.background_artists.append(tag)
                if self.background.critical:
                    h, p = self.background.critical
                    mark, = self.axes.plot(h / 1000, p / 1e6, "o", color=theme.CURVES[3])
                    self.background_artists.append(mark)
                self.redraw()
        if result is self.current:
            return
        self.current = result
        if self.current is None:
            self.table.setRowCount(0)
            self.cycle_line.set_data([], [])
            self.redraw()
            return
        points = self.current.points
        self.table.setRowCount(len(points))
        for row, state in enumerate(points.values()):
            props = state.properties
            pressure, temp = state.pressure_pa, state.temperature_k
            data = (self.tr(state.name), f"{pressure / 1e6:.3f}" if pressure is not None else "N/A",
                    f"{temp - 273.15:.2f}" if temp is not None else "N/A",
                    f"{props.enthalpy_j_kg / 1000:.3f}" if props else "N/A",
                    f"{props.entropy_j_kg_k:.2f}" if props else "N/A",
                    f"{props.density_kg_m3:.2f}" if props else "N/A",
                    f"{props.quality:.3f}" if props and props.quality is not None else "N/A",
                    str(state.source) if props else "N/A")
            note = " · ".join(filter(None, (origin, state.timestamp.isoformat() if state.timestamp else None,
                                            props.phase if props else None, state.reason,
                                            f"T(P,H)={props.temperature_k-273.15:.2f} °C" if props and state.name == "eev_out" else None)))
            for column, text in enumerate(data):
                item = QTableWidgetItem(text)
                item.setToolTip(note)
                self.table.setItem(row, column, item)
        cycle = [points[key].properties for key in (CYCLE_ORDER if order is None else order)]
        self.cycle_line.set_data(
            [point.enthalpy_j_kg / 1000 if point else float("nan") for point in cycle],
            [point.pressure_pa / 1e6 if point else float("nan") for point in cycle],
        )
        self.redraw(self.background is None)


class PropertySettings(QWidget):
    def __init__(self, tr, config, path: Path, service, channels, *,
                 change_allowed: Callable[[], bool] | None = None):
        super().__init__()
        self.tr, self.path, self.service = tr, path, service
        self.change_allowed = change_allowed
        self.temperature_channels = {key for key, channel in channels.items() if channel.unit_si == "K"}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(SectionHeader("REFPROP"))
        form = QFormLayout()
        form.setSpacing(9)
        layout.addLayout(form)
        self.directory, self.library = QLineEdit(config.directory), QLineEdit(config.library)
        self.fluid = QComboBox()
        self.fluid.addItems(list(FLUID_FILES))
        self.fluid.setCurrentText(config.fluid)
        self.period = QDoubleSpinBox()
        self.period.setRange(0.1, 3600)
        self.period.setValue(config.period_s)
        self.left, self.right = QComboBox(), QComboBox()
        for index, control in enumerate((self.left, self.right)):
            control.addItem("—", None)
            for key, definition in channels.items():
                if definition.unit_si == "K":
                    control.addItem(tr(key), key)
            if config.approach:
                control.setCurrentIndex(max(0, control.findData(config.approach[index])))
        for key, widget in (("refprop_dir", self.directory), ("refprop_dll", self.library), ("fluid", self.fluid),
                            ("calculation_period", self.period), ("approach_hot", self.left), ("approach_cold", self.right)):
            form.addRow(tr(key), widget)
        self.directory.setPlaceholderText("RPPREFIX")
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.test_status = QLabel()
        self.test_status.setWordWrap(True)
        layout.addWidget(self.test_status)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        for key, save in (("test_refprop", False), ("save_refprop", True)):
            button = QPushButton(tr(key))
            button.clicked.connect(lambda _, persist=save: self.apply(persist))
            bar.addWidget(button)
        layout.addStretch()

    def update_status(self) -> None:
        self.status.setText(self.service.status)
        self.test_status.setText(self.service.test_status)

    def apply(self, persist):
        if self.change_allowed is not None and not self.change_allowed():
            self.message.setText(self.tr("property_locked"))
            return
        if self.service.settings_pending:
            self.message.setText(self.tr("busy"))
            return
        a, b = self.left.currentData(), self.right.currentData()
        if bool(a) != bool(b):
            self.message.setText(self.tr("approach_pair"))
            return
        try:
            config = PropertyConfig(self.directory.text(), self.library.text(), self.fluid.currentText(),
                                    self.period.value(), (a, b) if a and b else None)
            config.validate_approach(self.temperature_channels)
            if persist:
                config.save(self.path)
                self.service.configure(config)
            else:
                self.service.test_connection(config)
            self.message.clear()
            self.update_status()
        except (OSError, ValueError) as exc:
            self.message.setText(str(exc))
