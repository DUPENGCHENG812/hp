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
from hp_atp.communication.profiles import AnalogProfile, ConnectionProfiles, ConnectionProfileStore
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
    annotate(pixmap, f"ThermoLab Phase 3J · {COMMIT} · {args.width}x{args.height} DPI {args.dpi} · {note}")
    target = Path(directory) / f"phase3j-{name}-{args.width}x{args.height}-dpi{args.dpi}.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    pixmap.save(str(target), "PNG")
    print(target.name)


COMMIT = ''

def run(args):
    app = QApplication([])
    global COMMIT
    try:
        head = (Path("../../.git/HEAD") if Path("../../.git/HEAD").is_file() else Path(".git/HEAD")).read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            ref = Path("../../.git") / head[5:] if Path("../../.git").is_dir() else Path(".git") / head[5:]
            COMMIT = ref.read_text(encoding="utf-8").strip()[:7]
        else:
            COMMIT = head[:7]
    except Exception:
        COMMIT = "unknown"
    args.output = (Path.cwd() / args.output).resolve()
    import json
    from importlib.resources import files

    from hp_atp.gui import theme

    labels = json.loads(files("hp_atp").joinpath("locales", f"{args.language}.json").read_text(encoding="utf-8"))
    tr = lambda key: labels.get(key, key)
    app.setStyle("Fusion")
    app.setPalette(theme.light_palette())
    app.setStyleSheet(theme.stylesheet(args.language))
    with TemporaryDirectory(prefix="thermolab-3j-shots-") as folder:
        root = Path(folder)
        os.chdir(root)
        profiles = ConnectionProfiles(flow=AnalogProfile(channel="CH1", low_v=1.0, high_v=5.0,
                                                          low_flow=0.0, high_flow=500.0, unit="kg/h"))
        sa_formula = airflow_formula("sa_fan", "rpm * 2")
        ea_formula = airflow_formula("ea_fan", "rpm * 1.5")
        service = BenchService(root, profiles=profiles,
                               logger_status=lambda: {"connected": False, "channels": 10,
                                                      "last_valid": "—", "error": "既存デバッグで確認"},
                               airflow_provider=lambda kind: (
                                   sa_formula if kind == DeviceKind.SA_FAN else ea_formula if kind == DeviceKind.EA_FAN
                                   else None, (0, 2000)))
        dialog = DeviceBenchDialog(tr, service, profiles)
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
        service.inject(DeviceKind.SA_FAN, SimFault.TIMEOUT)
        pump(app, 0.6)
        capture(dialog, args.output, "comm-fault-latched", args, "timeout latched / no feedback")

        service.inject(DeviceKind.SA_FAN, SimFault.NONE)
        pump(app, 0.5)
        capture(dialog, args.output, "recovered-waiting-restart", args, "recovered but waits for explicit start")

        service.inject(DeviceKind.SA_FAN, SimFault.FREEZE)
        pump(app, 0.4)
        capture(dialog, args.output, "simulated-fault", args, "feedback freeze / invalid data")
        service.inject(DeviceKind.SA_FAN, SimFault.NONE)
        service.fan_start(DeviceKind.SA_FAN)
        pump(app, 2.4)
        capture(dialog, args.output, "target-feedback-trend", args, "target/feedback/airflow trend")

        for row in range(dialog.devices.count()):
            if dialog._kind_of(dialog.devices.item(row)) == DeviceKind.PBOARD:
                dialog.devices.setCurrentRow(row)
        service.connect(DeviceKind.PBOARD)
        pump(app, 0.3)
        service.pboard_request("SIM:READ")
        pump(app, 0.4)
        capture(dialog, args.output, "pboard-diagnostics", args, "simulated P-board frames")

        for row in range(dialog.devices.count()):
            if dialog._kind_of(dialog.devices.item(row)) == DeviceKind.FLOW:
                dialog.devices.setCurrentRow(row)
        pump(app, 0.8)
        capture(dialog, args.output, "flow-analog", args, "Micro Motion analog simulation")

        for row in range(dialog.devices.count()):
            if dialog._kind_of(dialog.devices.item(row)) == DeviceKind.LOGGER:
                dialog.devices.setCurrentRow(row)
        pump(app, 0.4)
        capture(dialog, args.output, "logger-integration", args, "existing logger diagnostic entry")

        service.start_record(DeviceKind.SA_FAN, note="screenshot session")
        pump(app, 0.8)
        service.stop_record("screenshot")
        pump(app, 0.4)
        dialog.devices.setCurrentRow(0)
        dialog.refresh_sessions(DeviceKind.SA_FAN, dialog.fan_pages[DeviceKind.SA_FAN])
        pump(app, 0.3)
        capture(dialog, args.output, "history-export", args, "per-device session selection")

        service.set_blocked_reason("実験・記録の実行中は機器単体テストを開始できません。")
        service.connect(DeviceKind.SA_FAN)
        pump(app, 0.5)
        capture(dialog, args.output, "mutex-disabled", args, "bench blocked while experiment runs")

        store = ConnectionProfileStore(root / "connections.json")
        circuits = CircuitStore(root / "circuits.json")
        logger = LoggerDebug(tr, store, circuits)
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
    parser.add_argument("--language", default="ja", choices=("ja", "zh", "en"))
    run(parser.parse_args())
