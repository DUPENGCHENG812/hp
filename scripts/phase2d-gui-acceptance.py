"""Exercise and capture the production Qt application with synthetic data."""

import argparse
import json
import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import monotonic, process_time, sleep

from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtWidgets import QApplication, QTabWidget

from hp_atp.communication.mock_client import MockClient
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.diagnostics import resident_bytes
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.gui.main_window import MainWindow
from hp_atp.simulation.config import SimulationConfig
from hp_atp.storage.archive import Archive, analytics
from hp_atp.storage.archive_query import HistoryFilter, raw_query
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, Rotation


def wait_until(app, condition, timeout=30):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        sleep(.02)
    raise RuntimeError("GUI did not reach the expected state")


def run(args):
    app = QApplication([])
    started = monotonic()
    with TemporaryDirectory(prefix="thermolab-phase2d-gui-") as folder:
        cwd, root = Path.cwd(), Path(folder)
        os.chdir(root)
        settings = replace(ConfigManager.defaults(), data_directory=str(root / "records"))
        window = MainWindow(settings, SimulationSession(MockClient(SimulationConfig.load())),
                            root / "runtime/refprop.json", background=True)
        try:
            window.resize(args.width, args.height)
            window.show()
            app.processEvents()
            archive_page, engine = window.archive_page, window.engine
            wait_until(app, lambda: not archive_page.work)
            window.diagnostic_panel.enable.setChecked(True)
            engine.invoke("toggle")
            engine.invoke("control_action", "start", "manual")
            engine.invoke("archive_options", DEFAULT_PROJECT, Rotation(seconds=3600 if args.seconds >= 3600 else 2))
            archive = Archive(archive_page.root)
            engine.invoke("recorder_start", {"name": "熱ポンプ合成データ · SIMULATION", "conditions": "昇温試験"},
                          origin="SIMULATION")
            wait_until(app, lambda: bool(engine.snapshot["record"]["archive_run"]))
            identifier = engine.snapshot["record"]["archive_run"]
            run_start, cpu_start = monotonic(), process_time()
            baseline = engine.snapshot["sequence"]
            rss, gui_delay = [], []
            last, queue_peak = run_start, 0

            def changed():
                engine.submit("archive_condition", {"name": "定常運転", "target_sa_temperature_c": 25.0,
                                                   "notes": "合成データで記録を継続"})

            def heartbeat():
                nonlocal last, queue_peak
                stamp = monotonic()
                gui_delay.append(max(0., (stamp - last) * 1000 - 50))
                last = stamp
                queue_peak = max(queue_peak, engine.snapshot["record"]["archive_peak"])

            def measure():
                rss.append(resident_bytes() / 2**20)
                if len(rss) % 300 == 0:
                    print(f"{monotonic() - run_start:.1f} s · {rss[-1]:.2f} MiB", flush=True)

            pulse = QTimer(interval=50, timerType=Qt.TimerType.PreciseTimer)
            pulse.timeout.connect(heartbeat)
            pulse.start()
            probe = QTimer(interval=1000)
            probe.timeout.connect(measure)
            probe.start()
            measure()
            QTimer.singleShot(args.seconds * 500, changed)
            finish = QTimer(timerType=Qt.TimerType.PreciseTimer, interval=args.seconds * 1000, singleShot=True)
            finish.timeout.connect(lambda: app.exit(0))
            finish.start()
            app.exec()
            pulse.stop()
            probe.stop()
            elapsed = monotonic() - run_start
            cpu = process_time() - cpu_start
            ticks = engine.snapshot["sequence"] - baseline
            diagnostics = window.diagnostics.snapshot()
            engine.invoke("recorder_stop")
            wait_until(app, lambda: not engine.snapshot["record"]["finalizing"], timeout=120)
            run_document = archive.get("runs", identifier)
            assert run_document["status"] == "closed"
            assert not engine.snapshot["record"]["error"]
            assert len(archive.list("conditions", run_id=identifier)) == 2
            if args.screenshots:
                window.nav.setCurrentRow(window.pages["experiment"])
                outer_tabs = next(tab for tab in window.findChildren(QTabWidget) if tab.indexOf(archive_page) >= 0)
                outer_tabs.setCurrentWidget(archive_page)
                wait_until(app, lambda: not archive_page.work and archive_page.runs.rowCount() == 1)
                archive_page.runs.selectRow(0)
                wait_until(app, lambda: not archive_page.work and archive_page.conditions.rowCount() == 2)
                interval = datetime.fromisoformat(run_document["start"]) + timedelta(seconds=1)
                archive.interval(run_document, interval, interval + timedelta(seconds=2), "manual",
                                 {"notes": "合成データの安定窓"})
                archive_page.read_run()
                wait_until(app, lambda: not archive_page.work)
                archive_page.context.setCurrentWidget(archive_page.intervals)
                archive_page.message.setText("SIMULATION · 合成データ")
                app.processEvents()
                capture(window, args.screenshots, "history", args)
                archive_page.tabs.setCurrentIndex(1)
                archive_page.filters["測定 ID"].setText("high,low")
                archive_page.search()
                wait_until(app, lambda: not archive_page.work)
                assert archive_page.preview.rowCount() > 0
                capture(window, args.screenshots, "search", args)
                archive_page.time_limited.setChecked(True)
                archive_page.start.setDateTime(QDateTime.currentDateTime().addSecs(-args.seconds - 5))
                archive_page.end.setDateTime(QDateTime.currentDateTime().addSecs(2))
                archive_page.history_plot()
                wait_until(app, lambda: not archive_page.work)
                assert archive_page.plot.listDataItems()
                capture(window, args.screenshots, "trend", args)
                archive_page.tabs.setCurrentIndex(2)
                wait_until(app, lambda: not archive_page.work)
                capture(window, args.screenshots, "backup", args)
            segments = archive.list("segments", run_id=identifier)
            with analytics() as connection:
                view = HistoryFilter(run_ids=(identifier,), kinds=("raw",))
                rows = raw_query(connection, archive, view, ("sample_id",), ordered=False).fetchall()
                assert len(rows) == len(set(rows)) > 0
            assert all(item["status"] == "verified" for item in segments)
            screen = window.screen()
            report = {
                "gui_screen": {"resolution": [screen.geometry().width(), screen.geometry().height()],
                               "logical_dpi": screen.logicalDotsPerInch(), "dpr": screen.devicePixelRatio()},
                "mode": "SIMULATION", "elapsed_s": elapsed, "startup_s": run_start - started,
                "runtime_ticks": ticks, "cpu_percent": cpu * 100 / elapsed,
                "rss_mib_start_max_end": [rss[0], max(rss), rss[-1]], "archive_peak": queue_peak,
                "gui_extra_delay_mean_p95_max_ms": [mean(gui_delay), sorted(gui_delay)[int(len(gui_delay) * .95)],
                                                   max(gui_delay)],
                "archive_rows": len(rows), "staging_bytes": sum(item["csv_bytes"] for item in segments),
                "parquet_bytes": sum(item["bytes"] for item in segments), "diagnostics": diagnostics,
            }
            if args.report:
                args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
            return report
        finally:
            window.close()
            app.processEvents()
            os.chdir(cwd)


def capture(window, directory, view, args):
    pixmap = window.grab()
    directory.mkdir(parents=True, exist_ok=True)
    assert pixmap.width() == args.width and pixmap.height() == args.height
    assert pixmap.save(str(directory / f"phase2d-{view}-{args.width}x{args.height}.png"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=8)
    parser.add_argument("--width", type=int, default=1366)
    parser.add_argument("--height", type=int, default=768)
    parser.add_argument("--screenshots", type=lambda value: Path(value).resolve())
    parser.add_argument("--report", type=lambda value: Path(value).resolve())
    run(parser.parse_args())
