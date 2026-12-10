"""Compact P-h view for the same circuit points used on the full plot."""

import pyqtgraph as pg
from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout, QWidget

from hp_atp.gui import theme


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
        self.chart.setMinimumHeight(130)
        self.chart.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.chart.setLabel("bottom", "h", units="kJ/kg")
        self.chart.setLabel("left", "p", units="MPa(a)")
        self.chart.showGrid(x=True, y=True, alpha=.25)
        for axis in ("left", "bottom"):
            self.chart.getAxis(axis).setPen(pg.mkPen(theme.MUTED))
            self.chart.getAxis(axis).setTextPen(pg.mkPen(theme.MUTED))
        self.background = [self.chart.plot(pen=pg.mkPen(theme.BORDER, width=2)) for _ in range(2)]
        self.cycle = self.chart.plot(pen=pg.mkPen(theme.PRIMARY, width=2), symbol="o",
                                     symbolSize=6, symbolBrush=theme.PRIMARY)
        layout.addWidget(self.chart, 1)
        self.message = QLabel(tr("analysis_no_points"))
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

    def update_points(self, definition, states, diagram, version):
        if self.diagram is not diagram:
            self.diagram = diagram
            for curve, name in zip(self.background, ("x = 0", "x = 1"), strict=True):
                data = diagram.lines.get(name, []) if diagram else []
                curve.setData([h / 1000 for h, _ in data], [p / 1e6 for _, p in data], connect="finite")
        if self.state == (definition, states, version):
            return
        self.state = definition, states, version
        for label in self.labels:
            self.chart.removeItem(label)
        self.labels.clear()
        series = [states.get(point.key) for point in definition]
        x = [item[0].enthalpy_j_kg / 1000 if item else float("nan") for item in series]
        y = [item[0].pressure_pa / 1e6 if item else float("nan") for item in series]
        self.cycle.setData(x, y, connect="finite")
        for index, point in enumerate(definition):
            if series[index] is not None:
                tag = pg.TextItem(point.name, color=theme.TEXT, anchor=(0, 1))
                tag.setPos(x[index], y[index])
                self.chart.addItem(tag)
                self.labels.append(tag)
        self.message.setText(self.tr("analysis_no_points") if not definition else (
            self.tr("startup_refprop_missing") if not version else f"{len(states)} / {len(definition)} · REFPROP {version}"
        ))
