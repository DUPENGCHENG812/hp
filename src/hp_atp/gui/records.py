import csv
import json
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from hp_atp.acquisition.airflow import AIRFLOW_CHANNELS, RETIRED_AIRFLOW_CHANNELS
from hp_atp.storage.experiment_excel import export_experiment_excel
from hp_atp.storage.experiment_files import export_experiment
from hp_atp.simulation.config import load_channels
from hp_atp.thermodynamics.cycle import METRICS
from hp_atp.gui import theme
from hp_atp.gui.components import SectionHeader


class ExperimentPage(QWidget):
    def __init__(self, tr, recorder, session, trend, calculation_context, *, current_fluid=None, monitor_catalog=None, test_active=None, run_mode=None):
        super().__init__()
        self.tr, self.recorder, self.session, self.trend = tr, recorder, session, trend
        self.calculation_context = calculation_context
        self.monitor_catalog = monitor_catalog or dict
        self.run_mode = run_mode
        self.test_active = test_active or (lambda: False)
        self.selected_monitor = None
        self.current_fluid = current_fluid if current_fluid is not None else lambda: "R744"
        self.export_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="experiment-export")
        self.export_future = None
        self.export_label = "export_csv"
        self.export_timer = QTimer(self)
        self.export_timer.setInterval(100)
        self.export_timer.timeout.connect(self.check_export)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.PADDING, theme.PADDING, theme.PADDING, theme.PADDING)
        layout.addWidget(SectionHeader(tr("record_tab")))
        form = QFormLayout()
        layout.addLayout(form)
        self.fields = {}
        for key in ("name", "number", "operator", "date", "conditions", "fluid", "charge_kg", "notes"):
            field = QLineEdit()
            self.fields[key] = field
            form.addRow(tr("model_fluid" if key == "fluid" else key), field)
        self.fields["date"].setText(date.today().isoformat())
        self.sync_fluid()
        self.fields["fluid"].setReadOnly(True)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.controls = {}
        for key, action in (("record_start", self.start), ("pause", self.pause), ("record_stop", self.stop)):
            button = QPushButton(tr(key))
            button.clicked.connect(lambda _, fn=action: self.perform(fn))
            bar.addWidget(button)
            self.controls[key] = button
        self.select_channels = QPushButton(tr("monitor_record_select"))
        self.select_channels.clicked.connect(self.choose_monitor_channels)
        form.addRow(self.select_channels)
        self.message = QLabel()
        layout.addWidget(self.message)
        self.history = QComboBox()
        self.history.currentIndexChanged.connect(self.show_metadata)
        layout.addWidget(self.history)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        for key, action in (("refresh", self.reload), ("view_trend", self.open_trend),
                            ("plan_export", self.export_excel), ("export_csv", self.export)):
            button = QPushButton(tr(key))
            button.clicked.connect(lambda _, fn=action: self.perform(fn))
            bar.addWidget(button)
        self.metadata = QPlainTextEdit()
        self.metadata.setReadOnly(True)
        layout.addWidget(self.metadata, 1)
        self.reload()
        self.update_controls()

    def perform(self, fn):
        try:
            fn()
            self.message.clear()
        except (OSError, ValueError) as exc:
            self.message.setText(self.tr(str(exc)))
        self.update_controls()

    def update_controls(self):
        self.sync_fluid()
        state = self.recorder.state
        self.controls["record_start"].setEnabled(state == "idle" and self.can_start())
        self.select_channels.setEnabled(state == "idle" and not self.test_active() and bool(self.monitor_catalog()))
        self.controls["pause"].setEnabled(state != "idle")
        self.controls["pause"].setText(self.tr("resume" if state == "paused" else "pause"))
        self.controls["record_stop"].setEnabled(state != "idle")

    def can_start(self):
        if self.test_active() or getattr(self.recorder, "finalizing", None):
            return False
        if self.run_mode is not None and self.run_mode() == "Simulation" and not self.session.connected:
            return False
        if self.selected_monitor is None:
            return self.session.connected or (self.run_mode is not None and self.run_mode() == "Hardware"
                                              and bool(self.monitor_catalog()))
        return bool(set(self.selected_monitor).intersection(self.monitor_catalog()))

    def choose_monitor_channels(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("monitor_record_select"))
        dialog.resize(540, 440)
        layout = QVBoxLayout(dialog)
        catalog = self.monitor_catalog()
        channels = QListWidget()
        layout.addWidget(channels)
        for key, label in catalog.items():
            kind = "measurement" if key.startswith("measurement:") else "metric"
            item = QListWidgetItem(f"{self.tr(kind)} · {label}", channels)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setCheckState(Qt.CheckState.Checked if key in (self.selected_monitor or ())
                               else Qt.CheckState.Unchecked)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        legacy = buttons.addButton(self.tr("monitor_record_legacy"), QDialogButtonBox.ButtonRole.ResetRole)
        legacy.clicked.connect(lambda: dialog.done(2))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        result = dialog.exec()
        if result == 2:
            self.selected_monitor = None
        elif result == QDialog.DialogCode.Accepted:
            self.selected_monitor = tuple(channels.item(row).data(Qt.ItemDataRole.UserRole)
                                          for row in range(channels.count())
                                          if channels.item(row).checkState() == Qt.CheckState.Checked)
        self.select_channels.setText(self.tr("monitor_record_select") + (
            f" ({len(self.selected_monitor)})" if self.selected_monitor is not None else ""))
        self.update_controls()

    def sync_fluid(self):
        """Keep metadata aligned with the active REFPROP refrigerant."""
        fluid = self.current_fluid()
        if fluid and self.fields["fluid"].text() != fluid:
            self.fields["fluid"].setText(fluid)

    def start(self):
        if not self.can_start():
            raise ValueError("monitor_record_empty")
        self.sync_fluid()
        catalog = self.monitor_catalog()
        selected = ({key: catalog[key] for key in self.selected_monitor if key in catalog}
                    if self.selected_monitor is not None else None)
        if selected is None and self.run_mode is not None and self.run_mode() == "Hardware":
            selected = catalog
        self.recorder.start(
            {key: field.text() for key, field in self.fields.items()},
            self.session,
            calculation_settings=self.calculation_context(), monitor_channels=selected,
            origin=self.run_mode().value.upper() if self.run_mode is not None else None,
        )
        self.reload()

    def pause(self):
        self.recorder.pause(self.session)

    def stop(self):
        self.recorder.stop()

    def reload(self):
        self.history.clear()
        for folder in self.recorder.history():
            self.history.addItem(folder.name, folder)
        self.show_metadata()

    def show_metadata(self):
        folder = self.history.currentData()
        self.metadata_field(folder)

    def metadata_field(self, folder):
        try:
            content = (folder / "metadata.json").read_text(encoding="utf-8") if folder else ""
            self.metadata.setPlainText(json.dumps(json.loads(content), indent=2, ensure_ascii=False) if content else "")
        except (ValueError, OSError) as exc:
            self.metadata.setPlainText(str(exc))

    def open_trend(self):
        folder = self.completed_selection()
        if folder:
            monitor = folder / "monitor_data.csv"
            self.trend(monitor if monitor.is_file() else folder / "measurements.csv")

    def export(self):
        folder = self.completed_selection()
        if folder is None or self.export_future is not None:
            return
        directory = QFileDialog.getExistingDirectory(self, self.tr("export_csv"))
        if directory:
            self.export_label = "export_csv"
            self.export_future = self.export_worker.submit(export_experiment, folder, Path(directory))
            self.export_timer.start()

    def export_excel(self):
        folder = self.completed_selection()
        if folder is None or self.export_future is not None:
            return
        destination, _ = QFileDialog.getSaveFileName(
            self, self.tr("plan_export"), folder.name + ".xlsx", "Excel (*.xlsx)",
        )
        if not destination:
            return
        target = Path(destination)
        if target.suffix.lower() != ".xlsx":
            target = target.with_suffix(".xlsx")
        labels = {key: self.tr(key) for key in (*load_channels(), *METRICS, *AIRFLOW_CHANNELS.values(), *RETIRED_AIRFLOW_CHANNELS)}
        self.export_label = "plan_export"
        self.export_future = self.export_worker.submit(
            export_experiment_excel, folder, target, self.tr("experiment_excel_time"), labels,
        )
        self.export_timer.start()

    def completed_selection(self):
        folder = self.history.currentData()
        if self.recorder.files and folder == self.recorder.files.directory:
            raise ValueError("experiment_active")
        if folder and not (folder / "measurements.csv").is_file() and not (folder / "monitor_data.csv").is_file():
            raise ValueError("長期データからこの実験を表示・出力してください。")
        return folder

    def check_export(self):
        if self.export_future is None or not self.export_future.done():
            return
        self.export_timer.stop()
        future = self.export_future
        self.export_future = None
        try:
            self.message.setText(f"{self.tr(self.export_label)} · {future.result()}")
        except (OSError, ValueError, KeyError, csv.Error) as exc:
            self.message.setText(self.tr(str(exc)))

    def close_worker(self):
        self.export_timer.stop()
        self.export_worker.shutdown(wait=True)


class LogsPage(QWidget):
    def __init__(self, tr, path: Path):
        super().__init__()
        self.tr, self.path = tr, path
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.PAGE_MARGIN, 14, theme.PAGE_MARGIN, 14)
        layout.addWidget(SectionHeader(tr("logs"), page=True))
        form = QFormLayout()
        layout.addLayout(form)
        self.level = QComboBox()
        self.level.addItems(["*","DEBUG","INFO","WARNING","ERROR","CRITICAL"])
        self.search, self.since, self.until = (QLineEdit() for _ in range(3))
        for key, widget in (("status", self.level), ("search", self.search), ("since", self.since), ("until", self.until)):
            form.addRow(tr(key), widget)
        self.since.setPlaceholderText("2026-01-01T00:00")
        self.until.setPlaceholderText("2026-12-31T23:59")
        bar = QHBoxLayout()
        layout.addLayout(bar)
        for key, fn in (("refresh", self.refresh), ("export_csv", self.export)):
            button = QPushButton(tr(key))
            button.clicked.connect(fn)
            bar.addWidget(button)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(theme.number_font())
        layout.addWidget(self.output)
        self.rows = []

    def refresh(self):
        query = self.search.text().casefold()
        since, until = self.since.text().strip(), self.until.text().strip()
        paths = sorted(self.path.parent.glob(self.path.name + ".*"),
                       key=lambda path: int(path.suffix[1:]) if path.suffix[1:].isdigit() else 0,
                       reverse=True)
        rows = deque(maxlen=1000)
        try:
            for path in (*paths, self.path):
                if not path.is_file():
                    continue
                with path.open(encoding="utf-8", errors="replace") as stream:
                    for line in stream:
                        parts = line.rstrip().split(maxsplit=3)
                        if len(parts) != 4 or not parts[0].endswith("Z"):
                            continue
                        when, level, _, _ = parts
                        if (self.level.currentText() not in ("*", level) or query not in line.casefold()
                                or (since and when[:len(since)] < since) or (until and when[:len(until)] > until)):
                            continue
                        rows.append(parts)
        except OSError as exc:
            self.output.setPlainText(str(exc))
            return
        self.rows = list(rows)
        self.output.setPlainText("\n".join(" ".join(row) for row in rows))

    def export(self):
        self.refresh()
        name, _ = QFileDialog.getSaveFileName(self, self.tr("export_csv"), "logs.csv", "CSV (*.csv)")
        if name:
            try:
                with open(name, "w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(("timestamp_utc", "level", "logger", "message"))
                    writer.writerows(self.rows)
            except OSError as exc:
                self.output.setPlainText(str(exc))
