"""Settings view for optional runtime measurements."""

from datetime import timedelta
from time import monotonic

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QCheckBox, QLabel, QVBoxLayout, QWidget


class DiagnosticsPanel(QWidget):
    def __init__(self, tr, diagnostics, status):
        super().__init__()
        self.tr, self.diagnostics, self.status = tr, diagnostics, status
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.enable = QCheckBox(tr("diagnostics_enable"))
        layout.addWidget(self.enable)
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
        self.output.setText("\n".join(rows))

    def close_sampling(self):
        self.enable.setChecked(False)
