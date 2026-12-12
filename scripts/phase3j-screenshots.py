"""Capture Phase 3J bench screenshots at 1920x1080 and 1366x768."""

import argparse
import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from hp_atp.acquisition.airflow import airflow_formula
from hp_atp.bench import BenchService, DeviceKind, SimFault
from hp_atp.communication.profiles import ConnectionProfiles, ConnectionProfileStore
from hp_atp.gui.device_bench import DeviceBenchDialog
from hp_atp.gui.logger_debug import LoggerDebug
from hp_atp.storage.circuit_layout import CircuitStore


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def annotate(pixmap, text):
    painter = QPainter(pixmap)
    font = QFont()
    font.setPointSize(9)
    font.setBold(True)
    painter.setFont(font)
    height = painter.fontMetrics().height() + 8
    painter.fillRect(0, pixmap.height() - height, pixmap.width(), height, Qt.GlobalColor.black)
    painter.setPen(Qt.GlobalColor.white)
    painter.drawText(8, pixmap.height() - 6, text)
    painter.end()


def capture(widget, directory, name, args, note):
    dpr = widget.devicePixelRatioF() or 1.0
    pixmap = QPixmap(int(widget.width() * dpr), int(widget.height() * dpr))
    pixmap.setDevicePixelRatio(dpr)
    QWidget.render(widget, pixmap)
    try:
        commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True).strip()
    except Exception:
        commit = "unknown"
    annotate(pixmap, f"ThermoLab Phase 3J · {commit} · {args.width}x{args.height} DPI {args.dpi} · {note}")
    target = Path(directory) / f"phase3j-{name}-{args.width}x{args.height}-dpi{args.dpi}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    pixmap.save(str(target), "PNG")
    print(target.name)


def run(args):
    app = QApplication([])
    args.output = (Path.cwd() / args.output).resolve()
    with TemporaryDirectory(prefix="thermolab-3j-shots-") as folder:
        root = Path(folder)
        os.chdir(root)
        profiles = ConnectionProfiles()
        sa_formula = airflow_formula("sa_fan", "rpm * 2")
        ea_formula = airflow_formula("ea_fan", "rpm * 1.5")
        service = BenchService(root, airflow_provider=lambda kind: (
            sa_formula if kind == DeviceKind.SA_FAN else ea_formula if kind == DeviceKind.EA_FAN else None,
            (0, 2000)))
        dialog = DeviceBenchDialog(lambda key: key, service, profiles)
        dialog.resize(args.width, args.height)
        dialog.show()
        pump(app, 0.5)
        capture(dialog, args.output, "bench-main", args, "device bench overview")

        service.connect(DeviceKind.SA_FAN)
        service.fan_target(DeviceKind.SA_FAN, 600)
        service.fan_start(DeviceKind.SA_FAN)
        pump(app, 3.2)
        capture(dialog, args.output, "sa-fan-running", args, "SA fan simulated run")

        dialog.devices.setCurrentRow(1)
        service.connect(DeviceKind.EA_FAN)
        service.fan_target(DeviceKind.EA_FAN, 300)
        service.fan_start(DeviceKind.EA_FAN)
        pump(app, 2.4)
        capture(dialog, args.output, "ea-fan-running", args, "EA fan simulated run")

        dialog.devices.setCurrentRow(0)
        pump(app, 0.6)
        capture(dialog, args.output, "target-feedback-trend", args, "target/feedback/airflow trend")

        service.inject(DeviceKind.SA_FAN, SimFault.FREEZE)
        pump(app, 0.6)
        capture(dialog, args.output, "simulated-fault", args, "feedback freeze / invalid data")

        service.inject(DeviceKind.SA_FAN, SimFault.NONE)
        service.connect(DeviceKind.PBOARD)
        pump(app, 0.3)
        service.pboard_request("SIM:READ")
        pump(app, 0.4)
        for row in range(dialog.devices.count()):
            if dialog._kind_of(dialog.devices.item(row)) == DeviceKind.PBOARD:
                dialog.devices.setCurrentRow(row)
        pump(app, 0.3)
        capture(dialog, args.output, "pboard-diagnostics", args, "simulated P-board frames")

        for row in range(dialog.devices.count()):
            if dialog._kind_of(dialog.devices.item(row)) == DeviceKind.LOGGER:
                dialog.devices.setCurrentRow(row)
        pump(app, 0.3)
        capture(dialog, args.output, "logger-integration", args, "existing logger diagnostic entry")

        dialog.devices.setCurrentRow(0)
        service.start_record(DeviceKind.SA_FAN, note="screenshot")
        pump(app, 1.0)
        service.stop_record("screenshot")
        pump(app, 0.5)
        capture(dialog, args.output, "record-and-export", args, "isolated bench session records")

        service.set_blocked_reason("実験・記録の実行中は機器単体テストを開始できません。")
        service.connect(DeviceKind.EA_FAN)
        pump(app, 0.5)
        capture(dialog, args.output, "mutex-disabled", args, "bench blocked while experiment runs")

        store = ConnectionProfileStore(root / "connections.json")
        circuits = CircuitStore(root / "circuits.json")
        logger = LoggerDebug(lambda key: key, store, circuits)
        logger.resize(1000, 760)
        logger.show()
        pump(app, 0.6)
        capture(logger, args.output, "logger-debug", args, "existing HIOKI logger debug")
        logger.close()
        dialog.close()
        pump(app, 0.3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--dpi", type=int, default=100)
    parser.add_argument("--output", type=Path, default=Path("docs/screenshots/phase3j"))
    run(parser.parse_args())
