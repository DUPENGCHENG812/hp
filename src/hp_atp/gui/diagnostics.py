"""Settings view for optional runtime measurements."""

from datetime import timedelta
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QCheckBox, QFileDialog, QLabel, QPushButton, QVBoxLayout, QWidget

from hp_atp.core.config_manager import write_json


class DiagnosticsPanel(QWidget):
    def __init__(self, tr, diagnostics, status, devices=lambda: {}):
        super().__init__()
        self.tr, self.diagnostics, self.status, self.devices = tr, diagnostics, status, devices
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.enable = QCheckBox(tr("diagnostics_enable"))
        layout.addWidget(self.enable)
        export = QPushButton(tr("diagnostics_export"))
        export.clicked.connect(self.export)
        layout.addWidget(export, alignment=Qt.AlignmentFlag.AlignLeft)
        self.output = QLabel("—")
        self.output.setTextFormat(Qt.TextFormat.PlainText)
        self.output.setWordWrap(True)
        self.output.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.output)
        self.heartbeat = QTimer(self, interval=100, timerType=Qt.TimerType.PreciseTimer)
        self.heartbeat.timeout.connect(self.ping)
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.update_report)
        self.enable.toggled.connect(self.toggle)

    def toggle(self, enabled):
        self.diagnostics.set_enabled(enabled)
        if enabled:
            self.previous_ping = monotonic()
            self.previous = self.diagnostics.process_snapshot()
            self.last_render_count = 0
            self.heartbeat.start()
            self.timer.start()
        else:
            self.heartbeat.stop()
            self.timer.stop()
            self.output.setText("—")

    def ping(self):
        now = monotonic()
        self.diagnostics.add("event_delay", max(0., (now - self.previous_ping) * 1000 - 100))
        self.previous_ping = now

    def update_report(self):
        if not self.isVisible():
            return
        wall, cpu, memory = self.diagnostics.process_snapshot()
        elapsed = max(.001, wall - self.previous[0])
        cpu_pct = 100 * (cpu - self.previous[1]) / elapsed
        self.previous = wall, cpu, memory
        summary, counts = self.diagnostics.snapshot()
        renders = counts.get("render", 0)
        render_rate = (renders - self.last_render_count) / elapsed
        self.last_render_count = renders
        rss = f"{memory / 1048576:.1f} MiB" if memory is not None else "—"
        task, queue = self.status()
        tr = self.tr
        rows = [f"CPU {cpu_pct:.1f}% · RSS {rss}", f"{tr('elapsed')} · {timedelta(seconds=int(wall - self.diagnostics.started))}",
                f"{tr('diagnostics_render_rate')}  {render_rate:.2f} Hz", f"REFPROP  {task}",
                f"CSV  {tr('diagnostics_queue')} {queue}",
                f"{tr('stale')}  {counts.get('stale', 0)} · {tr('diagnostics_overruns')} {counts.get('overruns', 0)}",
                "", tr("diagnostics_columns")]
        for key, values in summary.items():
            rows.append(f"{tr('diagnostics_' + key)}   " + " / ".join(f"{value:.3f}" for value in values))
        diagnostics = self.devices()
        if diagnostics:
            rows.extend(("", f"{tr('diagnostics_runtime_queue')}  {diagnostics['queue']}",
                         f"{tr('diagnostics_view_drops')}  {diagnostics['view_drops']}",
                         f"CSV  {tr(diagnostics['record'])}"))
            for key, device in diagnostics["devices"].items():
                rows.append(f"{key}  ·  {tr('link_' + device['state'])}")
                rows.append(f"  {tr('diagnostics_response')} {self.duration(device['response_ms'])}"
                            f" / {tr('diagnostics_sweep')} {self.duration(device['sweep_ms'])}"
                            f" · {tr('device_timeout')} {device['timeouts']}"
                            f" · {tr('link_reconnecting')} {device['reconnects']}")
                for channel, age in device["channels"].items():
                    rows.append(f"  {channel} · {tr('diagnostics_age')} {self.duration(age['age_ms'])}"
                                f" / {tr('diagnostics_sample_period')} {self.duration(age['update_ms'])}")
        self.output.setText("\n".join(rows))

    @staticmethod
    def duration(value):
        return "—" if value is None else f"{value:.1f} ms"

    def export(self):
        target, _ = QFileDialog.getSaveFileName(self, self.tr("diagnostics_export"), "thermolab-diagnostics.json",
                                               "JSON (*.json)")
        if not target:
            return
        summary, counters = self.diagnostics.snapshot()
        task, queue = self.status()
        try:
            write_json(Path(target), {"schema_version": 1, "timings_ms": summary, "count": counters,
                                     "refprop": task, "csv_queue": queue, "runtime": self.devices()})
        except OSError as exc:
            self.output.setText(str(exc))

    def close_sampling(self):
        self.enable.setChecked(False)
