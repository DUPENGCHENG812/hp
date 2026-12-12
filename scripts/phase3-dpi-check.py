"""Check button reachability, text fit and window geometry under a DPI scale factor."""

import argparse
import json
import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QPushButton, QTableWidgetItem, QTabWidget

from hp_atp.communication.mock_client import MockClient
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.gui.main_window import MainWindow
from hp_atp.simulation.config import SimulationConfig


def run(args):
    app = QApplication([])
    cwd = Path.cwd()
    output = (cwd / args.output).resolve() if not args.output.is_absolute() else args.output
    with TemporaryDirectory(prefix="thermolab-dpi-") as folder:
        root = Path(folder)
        os.chdir(root)
        window = MainWindow(replace(ConfigManager.defaults(), data_directory=str(root / "records")),
                            SimulationSession(MockClient(SimulationConfig.load())), root / "refprop.json",
                            background=True)
        try:
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.resize(args.width, args.height)
            window.show()
            for _ in range(30):
                app.processEvents()
            window.refresh()
            for _ in range(10):
                app.processEvents()
            failures = []
            checks = {}

            def within_window(widget):
                top_left = widget.mapTo(window, QPoint(0, 0))
                bottom_right = widget.mapTo(window, QPoint(widget.width() - 1, widget.height() - 1))
                return widget.isVisibleTo(window) and top_left.x() >= 0 and top_left.y() >= 0 \
                    and bottom_right.x() < window.width() and bottom_right.y() < window.height()

            def reach_by_scrolling(widget):
                parent = widget.parentWidget()
                while parent is not None:
                    if isinstance(parent, QAbstractScrollArea):
                        if hasattr(parent, "ensureWidgetVisible"):
                            parent.ensureWidgetVisible(widget)
                        horizontal, vertical = parent.horizontalScrollBar(), parent.verticalScrollBar()
                        saved = horizontal.value(), vertical.value()
                        for value, bar in ((bar.maximum(), bar) for bar in (horizontal, vertical)):
                            bar.setValue(value)
                        app.processEvents()
                        reached = within_window(widget)
                        for bar, value in zip((horizontal, vertical), saved):
                            bar.setValue(value)
                        if reached:
                            return True
                    parent = parent.parentWidget()
                return False

            def inside(name, widget):
                top_left = widget.mapTo(window, QPoint(0, 0))
                bottom_right = widget.mapTo(window, QPoint(widget.width() - 1, widget.height() - 1))
                within = within_window(widget)
                text = widget.text() if hasattr(widget, "text") else ""
                fits = widget.width() >= widget.fontMetrics().horizontalAdvance(text) + 4 if text else True
                scrolled = (not within) and reach_by_scrolling(widget)
                reachable = within or scrolled
                checks[name] = {"visible": within, "text_fits": fits, "scrolled_into_view": scrolled,
                                "reachable": reachable, "width": widget.width()}
                if not reachable or not fits:
                    failures.append(name)

            for name in ("simulation_button", "mode_selector", "estop_button", "test_button"):
                inside(name, getattr(window, name))
            for key in ("measurement_summary", "trend"):
                widget = window.home.measurement_summary if key == "measurement_summary" else window.home.trend
                inside(key, widget)
            if window.home.measurement_summary.viewport().height() < 60:
                failures.append("measurement_height")
            if args.archive_page:
                window.nav.setCurrentRow(window.pages["experiment"])
                page = window.archive_page
                outer = next(tab for tab in window.findChildren(QTabWidget) if tab.indexOf(page) >= 0)
                outer.setCurrentWidget(page)
                labels = {
                    1: ("検索", "トレンド", "測点選択", "CSV・Excel・Parquet 出力"),
                    2: ("容量統計を更新", "今すぐ封存ブロックをバックアップ"),
                }
                for tab_index, button_labels in labels.items():
                    page.tabs.setCurrentIndex(tab_index)
                    for _ in range(10):
                        app.processEvents()
                    buttons = {button.text(): button for button in page.findChildren(QPushButton)}
                    for label in button_labels:
                        widget = buttons.get(label)
                        if widget is None:
                            failures.append(f"archive_button:{label}")
                            continue
                        inside(f"archive:{label}", widget)
                if page.runs.height() < 40:
                    failures.append("archive_runs_height")
                page.tabs.setCurrentIndex(0)
                for _ in range(10):
                    app.processEvents()
                page.runs.setRowCount(40)
                for row in range(40):
                    page.runs.setItem(row, 0, QTableWidgetItem(f"row-{row}"))
                app.processEvents()
                page.runs.verticalScrollBar().setValue(page.runs.verticalScrollBar().maximum())
                app.processEvents()
                position = page.runs.rowViewportPosition(39)
                checks["archive_runs_scroll_bottom"] = {
                    "row": 39, "viewport_y": position, "viewport_height": page.runs.viewport().height()}
                if not 0 <= position < page.runs.viewport().height():
                    failures.append("archive_runs_scroll_bottom")
            report = {"width": args.width, "height": args.height, "dpi": args.dpi,
                      "window": [window.width(), window.height()],
                      "device_pixel_ratio": window.devicePixelRatioF(),
                      "checks": checks, "failures": failures}
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            print(json.dumps(report, ensure_ascii=True))
            return 0 if not failures else 1
        finally:
            window.close()
            app.processEvents()
            os.chdir(cwd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, default=1366)
    parser.add_argument("--height", type=int, default=768)
    parser.add_argument("--dpi", type=int, default=100)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--archive-page", action="store_true",
                        help="Also check archive history/storage buttons and scrolling")
    raise SystemExit(run(parser.parse_args()))
