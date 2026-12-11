"""Create a short simulated archive, then capture real history list and trend views."""

import argparse
import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QTabWidget, QWidget

from hp_atp.communication.mock_client import MockClient
from hp_atp.core.build_info import build_identity
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.gui.main_window import MainWindow
from hp_atp.gui.trend import TrendPage
from hp_atp.simulation.config import SimulationConfig
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, Rotation


def pump(app, seconds):
    end = monotonic() + seconds
    while monotonic() < end:
        app.processEvents()
        sleep(0.02)


def wait(app, condition, timeout=60):
    end = monotonic() + timeout
    while monotonic() < end:
        app.processEvents()
        if condition():
            return True
        sleep(0.05)
    return False


def capture(window, output, name, meta, size):
    width, height = size
    dpr = window.devicePixelRatioF() or 1.0
    pixmap = QPixmap(int(window.width() * dpr), int(window.height() * dpr))
    pixmap.setDevicePixelRatio(dpr)
    QWidget.render(window, pixmap)
    font = QFont()
    font.setPointSize(9)
    font.setBold(True)
    metric = QPainter(pixmap)
    metric.setFont(font)
    metrics = metric.fontMetrics()
    metric.end()
    bar = metrics.height() + 10
    out = QPixmap(pixmap.width(), pixmap.height() + int(bar * dpr))
    out.setDevicePixelRatio(dpr)
    out.fill(QColor(15, 23, 42))
    painter = QPainter(out)
    painter.drawPixmap(0, 0, pixmap)
    painter.setFont(font)
    painter.setPen(QColor("#FFFFFF"))
    painter.drawText(6, pixmap.height() / dpr + metrics.ascent() + 5,
                     f"ThermoLab {meta['version']} · {meta['commit'][:8]} · {width}x{height} · "
                     f"DPI 100% · SIMULATION · {name}")
    painter.end()
    output.mkdir(parents=True, exist_ok=True)
    assert out.save(str(output / f"phase3-{name}-{width}x{height}-dpi100.png"))


def run(args):
    app = QApplication([])
    cwd = Path.cwd()
    meta = build_identity()
    meta["version"], meta["commit"] = meta["software_version"], meta.get("git_commit") or "unknown"
    args.output = (cwd / args.output).resolve()
    with TemporaryDirectory(prefix="thermolab-history-") as folder:
        root = Path(folder)
        os.chdir(root)
        settings = replace(ConfigManager.defaults(), data_directory=str(root / "records"))
        window = MainWindow(settings, SimulationSession(MockClient(SimulationConfig.load())),
                            root / "runtime/refprop.json", background=True)
        try:
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.resize(1920, 1080)
            window.show()
            pump(app, 0.5)
            engine = window.engine
            engine.invoke("toggle")
            wait(app, lambda: engine.snapshot["session"]["connected"], 20)
            engine.invoke("control_action", "start", "manual")
            engine.invoke("archive_options", DEFAULT_PROJECT, Rotation(seconds=3600))
            engine.invoke("recorder_start", {"name": "Phase 3 履歴検証", "conditions": "昇温試験"}, origin="SIMULATION")
            wait(app, lambda: bool(engine.snapshot["record"]["archive_run"]), 30)
            pump(app, 3)
            assert engine.invoke("mark_event", "手動マーク検証")
            pump(app, 2)
            engine.invoke("recorder_stop")
            wait(app, lambda: not engine.snapshot["record"]["finalizing"], 60)
            window.nav.setCurrentRow(window.pages["experiment"])
            page = window.archive_page
            outer = next(tab for tab in window.findChildren(QTabWidget) if tab.indexOf(page) >= 0)
            outer.setCurrentWidget(page)
            page.refresh()
            wait(app, lambda: not page.work and page.runs.rowCount() >= 1, 30)
            page.runs.selectRow(0)
            page.read_run()
            wait(app, lambda: not page.work, 20)
            from hp_atp.storage.archive import Archive
            archive = Archive(page.root)
            run = archive.list("runs")[0]
            configs = archive.list("configs", run_id=run["id"])
            assert configs and configs[-1]["values"]["registry"]["items"], "archived configuration lacks registry"
            start = datetime.fromisoformat(run["start"]) + timedelta(seconds=1)
            archive.interval(run, start, start + timedelta(seconds=2), "manual", {"notes": "acceptance"})
            capture(window, args.output, "history-list", meta, (1920, 1080))
            page.time_limited.setChecked(True)
            page.start.setDateTime(QDateTime.currentDateTime().addSecs(-30))
            page.end.setDateTime(QDateTime.currentDateTime().addSecs(5))
            page.filters["測定 ID"].setText("high,low,sa_temperature,sh")
            page.tabs.setCurrentIndex(1)
            page.history_plot()
            wait(app, lambda: not page.work, 60)
            if page.history_trend is None or not getattr(page.history_trend, "curves", None):
                print("history message:", page.message.text())
                if page.history_trend is not None:
                    print("variables", list(page.history_trend.variables)[:3])
                    print("buffer", list(page.history_trend.buffer.series)[:3])
                    print("selected", list(page.history_trend.selected())[:3])
                    print("axes", list(page.history_trend.active_axes)[:5])
            assert isinstance(page.history_trend, TrendPage), "history trend did not reuse TrendPage"
            assert page.history_trend.curves, "history trend has no curves"
            channels = {key.rsplit(":", 2)[-1] for key in page.history_trend.curves}
            assert {"high", "low", "sa_temperature"}.issubset(channels), channels
            labels = {page.history_trend.variables[key][0] for key in page.history_trend.curves}
            units = {label.rsplit("[", 1)[1].split("]")[0] for label in labels}
            assert "MPa(a)" in units and "°C" in units, units
            for key in page.history_trend.curves:
                values = page.history_trend.buffer.series[key].values[:len(page.history_trend.buffer.series[key])]
                assert len(values) > 0
            high_key = next(key for key in page.history_trend.curves if key.endswith(":high"))
            high_values = page.history_trend.buffer.series[high_key].values[:len(page.history_trend.buffer.series[high_key])]
            assert 1e6 < float(high_values[-1]) < 1e7, high_values[-1]
            events = page.history_trend.events.events()
            labels = {event.label for event in events}
            assert {"start", "stop", "manual"}.issubset(labels), labels
            manual = next(event for event in events if event.label == "manual")
            assert manual.detail == "手動マーク検証", manual.detail
            assert sum(event.category == "stability" for event in events) >= 2
            page.history_trend.draw()
            pump(app, 0.5)
            capture(window, args.output, "history-trend", meta, (1920, 1080))
            page.output.setCurrentIndex(0)
            page.filters["測定 ID"].setText("high")
            page.tabs.setCurrentIndex(1)
            page.search()
            wait(app, lambda: not page.work, 30)
            capture(window, args.output, "history-search", meta, (1920, 1080))
            page.tabs.setCurrentIndex(2)
            page.refresh_storage_stats()
            wait(app, lambda: not page.work, 30)
            pump(app, 0.3)
            capture(window, args.output, "storage-summary", meta, (1920, 1080))
            from PySide6.QtWidgets import QFileDialog
            page.tabs.setCurrentIndex(1)
            page.output.setCurrentIndex(0)
            page.filters["測定 ID"].setText("high")
            exported = root / "export.csv"
            original = QFileDialog.getSaveFileName
            QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (str(exported), "CSV (*.csv)"))
            try:
                page.save_export()
                wait(app, lambda: not page.work, 30)
            finally:
                QFileDialog.getSaveFileName = original
            assert exported.exists() and exported.stat().st_size > 0, "export did not produce a file"
            assert "行" in page.message.text(), page.message.text()
            print("history rows:", len(page.history_trend.curves), "curves; screenshot output:", args.output)
        finally:
            window.close()
            pump(app, 0.3)
            os.chdir(cwd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/screenshots/phase3"))
    run(parser.parse_args())
