"""Edit monitor interval, formulas and P-h definitions for one saved circuit."""

from dataclasses import replace
from uuid import uuid4

from PySide6.QtCore import Qt

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from hp_atp.acquisition.circuit_readings import ordered_formulas
from hp_atp.core.config_manager import ConfigError
from hp_atp.models.circuit_analysis import Formula, PointDefinition, SENSOR_UNITS, formula_variable, sensor_variable

from hp_atp.thermodynamics.cycle import METRICS


class AnalysisSettings(QDialog):
    def __init__(self, tr, diagram, channels, node_name, save, parent=None, *, focus=None):
        super().__init__(parent)
        self.tr, self.save = tr, save
        self.analysis = diagram.analysis
        self.setWindowTitle(tr("analysis_settings"))
        self.resize(830, 570)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.seconds = QSpinBox()
        self.seconds.setRange(1, 3600)
        self.seconds.setValue(diagram.analysis.comparison_seconds)
        self.seconds.setSuffix(" s")
        form.addRow(tr("analysis_compare_step"), self.seconds)
        sensors = [node for node in diagram.layout.nodes if node.sensor]
        self.sensor_names = {sensor_variable(node.id): node_name(node) for node in sensors}
        self.options = {"Pa": [], "K": []}
        for node in sensors:
            channel = channels.get(node.sensor.display_channel)
            unit = getattr(node, "unit", "") or SENSOR_UNITS.get(node.kind) or (channel.unit_si if channel else "")
            if unit in self.options and node.kind not in ("air_temperature",):
                self.options[unit].append((node_name(node), node.id))
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        self.formulas, formulas_layout = self.table(
            tabs, "analysis_formulas", ("circuit_label", "analysis_expression", "unit", "show_in_measurements"), self.add_formula,
        )
        for formula in diagram.analysis.formulas:
            self.add_formula(formula)
        variables = QPlainTextEdit()
        variables.setReadOnly(True)
        variables.setMaximumHeight(135)
        variables.setPlainText(tr("analysis_formula_help") + "\n" + "\n".join(
            f"{sensor_variable(node.id)}  {node_name(node)}" for node in sensors
        ))
        formulas_layout.addWidget(variables)
        insert_row = QHBoxLayout()
        self.variables = QComboBox()
        self.variables.setMinimumContentsLength(20)
        insert = QPushButton(tr("monitor_insert"))
        insert.clicked.connect(self.insert_variable)
        insert_row.addWidget(self.variables, 1)
        insert_row.addWidget(insert)
        formulas_layout.addLayout(insert_row)
        self.points, _ = self.table(
            tabs, "analysis_ph", ("analysis_variable", "circuit_label", "circuit_pressure_sensor",
                                  "circuit_temperature_sensor", "show_enthalpy"), self.add_point,
        )
        for point in diagram.analysis.points:
            self.add_point(point)
        sensors_page = QWidget()
        sensors_layout = QVBoxLayout(sensors_page)
        self.sensor_checks = QListWidget()
        for node in sensors:
            item = QListWidgetItem(node_name(node), self.sensor_checks)
            item.setData(Qt.ItemDataRole.UserRole, node.id)
            item.setCheckState(Qt.CheckState.Unchecked if node.id in diagram.analysis.hidden_sensors
                               else Qt.CheckState.Checked)
        sensors_layout.addWidget(self.sensor_checks)
        tabs.addTab(sensors_page, tr("measurement"))
        metrics_page = QWidget()
        metrics_layout = QFormLayout(metrics_page)
        self.metric_checks = {}
        for key in METRICS:
            check = QCheckBox(tr("show_in_measurements"))
            check.setChecked(key in diagram.analysis.displayed_metrics)
            metrics_layout.addRow(tr(key), check)
            self.metric_checks[key] = check
        tabs.addTab(metrics_page, tr("metric"))
        self.formulas.model().dataChanged.connect(self.update_variables)
        self.formulas.model().rowsInserted.connect(self.update_variables)
        self.formulas.model().rowsRemoved.connect(self.update_variables)
        self.points.model().dataChanged.connect(self.update_variables)
        self.points.model().rowsRemoved.connect(self.update_variables)
        self.update_variables()
        if focus:
            category, key = focus.split(":", 1)
            tabs.setCurrentWidget(self.formulas.parentWidget())
            if category == "formula":
                for row in range(self.formulas.rowCount()):
                    if self.formulas.item(row, 0).data(256) == key:
                        self.formulas.setCurrentCell(row, 1)
                        break
            else:
                self.add_formula()
                variable = {"measurement": sensor_variable(key), "metric": "m_" + key,
                            "enthalpy": "h_" + key}.get(category, "")
                self.formulas.item(self.formulas.rowCount() - 1, 1).setText(variable)
                self.formulas.setCurrentCell(self.formulas.rowCount() - 1, 0)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.commit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def update_variables(self, *_):
        choices = dict(self.sensor_names)
        choices.update(("m_" + key, self.tr(key)) for key in METRICS)
        for row in range(self.points.rowCount()):
            key, name = self.points.item(row, 0), self.points.item(row, 1)
            if key and name and key.text().strip():
                choices["h_" + key.text().strip()] = name.text()
        for row in range(self.formulas.rowCount()):
            name = self.formulas.item(row, 0)
            if name and name.data(256):
                choices[formula_variable(name.data(256))] = name.text()
        selection = self.variables.currentData()
        self.variables.clear()
        for alias, name in choices.items():
            self.variables.addItem(f"{name}  ·  {alias}", alias)
        self.variables.setCurrentIndex(max(0, self.variables.findData(selection)))

    def insert_variable(self):
        row = self.formulas.currentRow()
        if row < 0:
            self.add_formula()
            row = self.formulas.rowCount() - 1
        expression = self.formulas.item(row, 1)
        alias = self.variables.currentData()
        if alias:
            expression.setText(f"{expression.text()} {alias}".strip())
            self.formulas.setCurrentCell(row, 1)

    def table(self, tabs, title, columns, add):
        page = QWidget()
        layout = QVBoxLayout(page)
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels([self.tr(name) for name in columns])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table, 1)
        row = QHBoxLayout()
        layout.addLayout(row)
        insert, remove = QPushButton(self.tr("add_module")), QPushButton(self.tr("remove_module"))
        insert.clicked.connect(lambda: add())
        remove.clicked.connect(lambda: table.removeRow(table.currentRow()) if table.currentRow() >= 0 else None)
        row.addWidget(insert)
        row.addWidget(remove)
        row.addStretch()
        tabs.addTab(page, self.tr(title))
        return table, layout

    def add_formula(self, formula=None):
        row = self.formulas.rowCount()
        self.formulas.insertRow(row)
        for column, text in enumerate((formula.name, formula.expression, formula.unit) if formula else ("", "", "")):
            self.formulas.setItem(row, column, QTableWidgetItem(text))
        self.formulas.item(row, 0).setData(256, formula.key if formula else uuid4().hex)
        visible = QTableWidgetItem()
        visible.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        visible.setCheckState(Qt.CheckState.Checked if formula and formula.show_in_measurements
                              else Qt.CheckState.Unchecked)
        self.formulas.setItem(row, 3, visible)

    def add_point(self, point=None):
        row = self.points.rowCount()
        self.points.insertRow(row)
        for column, text in enumerate((point.key, point.name) if point else ("", "")):
            self.points.setItem(row, column, QTableWidgetItem(text))
        for column, unit, selected in ((2, "Pa", point.pressure if point else ""),
                                       (3, "K", point.temperature if point else "")):
            field = QComboBox()
            field.addItem("—", "")
            for label, sensor in self.options[unit]:
                field.addItem(label, sensor)
            if selected and field.findData(selected) < 0:
                field.addItem(self.tr("analysis_sensor_missing"), selected)
            field.setCurrentIndex(max(0, field.findData(selected)))
            self.points.setCellWidget(row, column, field)
        enthalpy = QTableWidgetItem()
        enthalpy.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        enthalpy.setCheckState(Qt.CheckState.Checked if point and point.show_enthalpy else Qt.CheckState.Unchecked)
        self.points.setItem(row, 4, enthalpy)

    def all_sensor_ids(self):
        return [self.sensor_checks.item(row).data(Qt.ItemDataRole.UserRole)
                for row in range(self.sensor_checks.count())]

    def commit(self):
        try:
            points = tuple(PointDefinition(
                self.points.item(row, 0).text().strip(), self.points.item(row, 1).text().strip(),
                self.points.cellWidget(row, 2).currentData(), self.points.cellWidget(row, 3).currentData(),
                self.points.item(row, 4).checkState() == Qt.CheckState.Checked,
            ) for row in range(self.points.rowCount()))
            formulas = tuple(Formula(
                *(self.formulas.item(row, col).text().strip() for col in range(3)),
                key=self.formulas.item(row, 0).data(256),
                show_in_measurements=self.formulas.item(row, 3).checkState() == Qt.CheckState.Checked,
            ) for row in range(self.formulas.rowCount()))
            allowed = (set(self.sensor_names) | {"h_" + point.key for point in points}
                       | {"m_" + key for key in METRICS} | {formula_variable(item.key) for item in formulas})
            if any(formula.names - allowed for formula in formulas):
                raise ConfigError("analysis_unknown_variable")
            displayed = tuple(key for key, check in self.metric_checks.items() if check.isChecked())
            if len(tuple(ordered_formulas(formulas))) != len(formulas):
                raise ConfigError("monitor_formula_cycle")
            hidden = tuple(self.sensor_checks.item(row).data(Qt.ItemDataRole.UserRole)
                           for row in range(self.sensor_checks.count())
                           if self.sensor_checks.item(row).checkState() == Qt.CheckState.Unchecked)
            allowed_rules = ({f"measurement:{key}" for key in self.all_sensor_ids()}
                             | {f"formula:{item.key}" for item in formulas}
                             | {f"enthalpy:{point.key}" for point in points}
                             | {f"metric:{key}" for key in METRICS})
            self.save(replace(self.analysis, comparison_seconds=self.seconds.value(), formulas=formulas,
                              points=points, displayed_metrics=displayed, hidden_sensors=hidden,
                              monitor_limits=tuple(rule for rule in self.analysis.monitor_limits
                                                   if rule.key in allowed_rules)))
        except (ConfigError, OSError) as exc:
            self.message.setText(self.tr(str(exc)))
        else:
            self.accept()
