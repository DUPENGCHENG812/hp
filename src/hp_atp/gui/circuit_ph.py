"""Compact P-h view for configured state points or the built-in cycle."""

import pyqtgraph as pg
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from hp_atp.gui import theme
from hp_atp.thermodynamics.cycle import POINTS


class CircuitPH(QWidget):
    def __init__(self, tr):
        super().__init__()
        self.tr = tr
        self.state = None
        self.diagram = None
        self.labels = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        self.chart = pg.PlotWidget(background=theme.SURFACE)
        self.chart.setMinimumHeight(75)
        self.chart.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.chart.setLabel("bottom", "h", units="kJ/kg")
        self.chart.setLabel("left", "p", units="MPa(a)")
        self.chart.showGrid(x=True, y=True, alpha=.25)
        for axis in ("left", "bottom"):
            self.chart.getAxis(axis).setPen(pg.mkPen(theme.MUTED))
            self.chart.getAxis(axis).setTextPen(pg.mkPen(theme.MUTED))
        self.background = [self.chart.plot(pen=pg.mkPen(theme.BORDER, width=2)) for _ in range(2)]
        self.cycle = self.chart.plot(pen=pg.mkPen(theme.PRIMARY, width=2))
        self.markers = self.chart.plot(pen=None, symbol="o", symbolSize=6, symbolBrush=theme.PRIMARY)
        layout.addWidget(self.chart, 1)
        self.message = QLabel(tr("analysis_no_points"))
        self.message.setWordWrap(True)
        self.expanded = False
        self.available = False
        self.toggle = QPushButton(tr("analysis_expand"))
        self.toggle.setObjectName("monitorButton")
        self.toggle.clicked.connect(self.toggle_collapsed)
        footer = QHBoxLayout()
        footer.addWidget(self.message, 1)
        footer.addWidget(self.toggle)
        layout.addLayout(footer)
        self.set_collapsed(True)

    def set_collapsed(self, collapsed):
        self.chart.setVisible(not collapsed)
        self.message.setVisible(True)
        self.toggle.setVisible(not self.available)
        self.toggle.setText(self.tr("analysis_collapse" if self.expanded else "analysis_expand"))

    def toggle_collapsed(self):
        self.expanded = not self.expanded
        self.set_collapsed(not self.available and not self.expanded)

    def update_cycle(self, result, diagram, version):
        points = result.points if result else {}
        series = [(self.tr(key), points[key].properties if key in points else None) for key in POINTS]
        self.update_series(series, diagram, version)

    def update_points(self, definition, states, diagram, version):
        self.update_series([(point.name, states[point.key][0] if point.key in states else None)
                            for point in definition], diagram, version)

    def update_series(self, series, diagram, version):
        if self.diagram is not diagram:
            self.diagram = diagram
            for curve, name in zip(self.background, ("x = 0", "x = 1"), strict=True):
                data = diagram.lines.get(name, []) if diagram else []
                curve.setData([h / 1000 for h, _ in data], [p / 1e6 for _, p in data], connect="finite")
        if self.state == (series, version):
            return
        self.state = series, version
        for label in self.labels:
            self.chart.removeItem(label)
        self.labels.clear()
        x = [item.enthalpy_j_kg / 1000 if item else float("nan") for _, item in series]
        y = [item.pressure_pa / 1e6 if item else float("nan") for _, item in series]
        self.cycle.setData(x, y, connect="finite")
        indices = [index for index, (_, point) in enumerate(series) if point is not None]
        self.markers.setData([x[index] for index in indices], [y[index] for index in indices])
        for index, (label, state) in enumerate(series):
            if state is not None:
                tag = pg.TextItem(label, color=theme.TEXT, anchor=(0, 1))
                tag.setPos(x[index], y[index])
                self.chart.addItem(tag)
                self.labels.append(tag)
        self.message.setText(self.tr("analysis_no_points") if not series else (
            self.tr("startup_refprop_missing") if not version else f"{sum(item is not None for _, item in series)} / {len(series)} · REFPROP {version}"
        ))
        self.available = bool(version)
        self.set_collapsed(not self.available and not self.expanded)
