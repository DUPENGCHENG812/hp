"""Capture annotated Phase 3 GUI screenshots from the production Qt shell.

Run headless with ``QT_QPA_PLATFORM=offscreen`` and a scale factor::

    QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=1.25 python scripts/phase3-screenshots.py \
        --width 1366 --height 768 --dpi 125 --output docs/screenshots/phase3
"""

import argparse
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from hp_atp.acquisition.airflow import airflow_formula
from hp_atp.acquisition.stability import StabilityConfig, StabilityMonitor
from hp_atp.communication.mock_client import MockClient
from hp_atp.core.build_info import build_identity
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.gui.home_cards import AirflowDialog
from hp_atp.gui.main_window import MainWindow
from hp_atp.simulation.config import SimulationConfig

VIEWS = ("home", "trend", "airflow", "manual", "protection", "stability", "history", "diagnostics")


def pump(app, seconds=0.2):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        app.processEvents()
        sleep(0.02)


def wait(app, condition, timeout=30):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        sleep(0.05)
    return False


def annotate(pixmap, *, version, commit, width, height, dpi, view):
    font = QFont()
    font.setPointSize(9)
    font.setBold(True)
    metric_painter = QPainter()
    metric_painter.begin(pixmap)
    metric_painter.setFont(font)
    metrics = metric_painter.fontMetrics()
    metric_painter.end()
    bar_height = metrics.height() + 10
    output = QPixmap(pixmap.width(), pixmap.height() + bar_height)
    output.fill(QColor(15, 23, 42))
    painter = QPainter(output)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.drawPixmap(0, 0, pixmap)
    painter.setFont(font)
    painter.setPen(QColor("#FFFFFF"))
    bar = f"ThermoLab {version} · {commit[:8]} · {width}x{height} · DPI {dpi}% · SIMULATION · {view}"
    painter.drawText(6, pixmap.height() + metrics.ascent() + 5, bar)
    painter.end()
    return output


def capture(window, directory, name, *, meta, args, widget=None):
    if args.views and name not in args.views:
        return
    target = widget or window
    pixmap = target.grab()
    pixmap = annotate(pixmap, version=meta["version"], commit=meta["commit"], width=args.width,
                      height=args.height, dpi=args.dpi, view=name)
    directory.mkdir(parents=True, exist_ok=True)
    suffix = f"{args.width}x{args.height}-dpi{args.dpi}"
    assert pixmap.save(str(directory / f"phase3-{name}-{suffix}.png"))


def run(args):
    app = QApplication([])
    cwd = Path.cwd()
    args.output = (cwd / args.output).resolve() if not args.output.is_absolute() else args.output
    screen = app.primaryScreen().geometry()
    dpr = app.primaryScreen().devicePixelRatio()
    physical = (args.width * dpr, args.height * dpr)
    fits = physical[0] <= screen.width() and physical[1] <= screen.height()
    if not fits and dpr > 1:
        print(f"skip {args.width}x{args.height} dpi {args.dpi}: window exceeds the physical screen")
        return
    meta = build_identity()
    meta["version"] = meta.get("software_version", "0.0.0")
    meta["commit"] = meta.get("git_commit") or "unknown"
    with TemporaryDirectory(prefix="thermolab-phase3-shots-") as folder:
        root = Path(folder)
        os.chdir(root)
        settings = replace(ConfigManager.defaults(), data_directory=str(root / "records"))
        window = MainWindow(settings, SimulationSession(MockClient(SimulationConfig.load())),
                            root / "runtime/refprop.json", background=True)
        try:
            if not fits:
                window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.resize(args.width, args.height)
            window.show()
            pump(app, 0.5)
            window.nav.setCurrentRow(window.pages["home"])
            window.home.airflow_formulas["sa_fan"] = airflow_formula("sa_fan", "rpm / 4")
            window.home.airflow_calibrations["sa_fan"] = {"min": 300.0, "max": 1200.0,
                                                          "version": datetime.now(UTC).isoformat(timespec="seconds")}
            window.engine.invoke("toggle")
            wait(app, lambda: window.engine.snapshot["session"]["connected"], 20)
            window.engine.invoke("control_action", "start", "manual")
            pump(app, 8.0)
            window.refresh()
            window.refresh()
            window.trend.record_event("user", "試験開始", "Phase 3 screenshot mark")
            window.refresh()
            capture(window, args.output, "home", meta=meta, args=args)

            window.home.maximize_region("trend")
            pump(app, 1.5)
            window.refresh()
            capture(window, args.output, "trend", meta=meta, args=args)
            window.home.maximize_region("trend")

            dialog = AirflowDialog(window.tr_key, window.home.airflow_formulas, window,
                                   window.home.actuator_feedback, window.home.airflow_calibrations)
            dialog.show()
            pump(app, 0.3)
            dialog.rpm["sa_fan"].setValue(800)
            pump(app, 0.2)
            capture(window, args.output, "airflow", meta=meta, args=args, widget=dialog)
            dialog.close()

            window.nav.setCurrentRow(window.pages["manual"])
            pump(app, 0.5)
            capture(window, args.output, "manual", meta=meta, args=args)
            window.nav.setCurrentRow(window.pages["home"])
            try:
                from hp_atp.core.control_settings import ControlSettings
                from hp_atp.gui.automatic_settings import default_document
                window.engine.invoke("control_action", "stop", "manual")
                wait(app, lambda: window.engine.snapshot["session"]["state"].name == "IDLE", 8)
                document = default_document(window.session.config.actuators)
                settings = ControlSettings.from_document(document, window.session.config.actuators)
                window.engine.invoke("configure_controls", settings)
                window.auto_settings = settings
                window.control_modes.setCurrentIndex(1)
                window.home.control_modes.setCurrentIndex(1)
                pump(app, 0.5)
                window.engine.invoke("control_action", "start", "automatic")
                pump(app, 6)
                window.refresh()
                if window.engine.snapshot["session"]["state"].name == "RUNNING":
                    capture(window, args.output, "auto", meta=meta, args=args)
                window.engine.invoke("control_action", "stop", "automatic")
                pump(app, 1)
                window.control_modes.setCurrentIndex(0)
                window.home.control_modes.setCurrentIndex(0)
                window.engine.invoke("control_action", "start", "manual")
                pump(app, 1)
            except Exception:
                pass
            window.home.monitor_tabs.setCurrentIndex(0)
            pump(app, 0.3)
            capture(window, args.output, "control", meta=meta, args=args)

            window.stability = StabilityMonitor(StabilityConfig(
                key="high", window_s=10, maximum_range=2e6, maximum_stddev=2e5, maximum_slope=2e5,
                hold_s=2, maximum_gap_s=5))
            pump(app, 6)
            window.home.monitor_tabs.setCurrentIndex(2)
            window.refresh()
            capture(window, args.output, "stability", meta=meta, args=args)

            window.engine.invoke("inject", "high")
            pump(app, 1.5)
            window.home.monitor_tabs.setCurrentIndex(1)
            window.refresh()
            capture(window, args.output, "protection", meta=meta, args=args)
            window.engine.invoke("inject", "none")
            pump(app, 0.5)

            window.nav.setCurrentRow(window.pages["settings"])
            window.settings_hub.show_section("system_diagnostics")
            window.diagnostic_panel.enable.setChecked(True)
            pump(app, 0.5)
            capture(window, args.output, "diagnostics", meta=meta, args=args)

            window.nav.setCurrentRow(window.pages["experiment"])
            window.engine.invoke("recorder_start", {"name": "Phase 3 screenshot", "conditions": "steady"}, origin="SIMULATION")
            pump(app, 3)
            window.engine.invoke("recorder_stop")
            wait(app, lambda: not window.engine.snapshot["record"]["finalizing"], 30)
            window.archive_page.refresh()
            wait(app, lambda: not window.archive_page.work, 20)
            pump(app, 0.5)
            capture(window, args.output, "history", meta=meta, args=args)
        finally:
            window.close()
            pump(app, 0.3)
            os.chdir(cwd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, default=1366)
    parser.add_argument("--height", type=int, default=768)
    parser.add_argument("--dpi", type=int, default=100)
    parser.add_argument("--output", type=Path, default=Path("docs/screenshots/phase3"))
    parser.add_argument("--views", type=lambda value: {part.strip() for part in value.split(",") if part.strip()})
    run(parser.parse_args())
