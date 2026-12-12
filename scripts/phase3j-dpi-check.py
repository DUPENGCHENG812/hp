"""Check Phase 3J bench dialog operability at 1366x768 and 911x512 logical."""

import json
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QLabel, QPushButton

from hp_atp.bench import BenchService, DeviceKind
from hp_atp.communication.profiles import ConnectionProfiles
from hp_atp.gui.device_bench import DeviceBenchDialog


def pump(app, seconds=0.4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def main():
    app = QApplication([])
    report = {"checks": [], "failures": []}
    for width, height, dpi in ((1366, 768, 100), (911, 512, 150)):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            os.chdir(root)
            service = BenchService(root)
            dialog = DeviceBenchDialog(lambda key: key, service, ConnectionProfiles())
            dialog.resize(width, height)
            dialog.show()
            pump(app)
            page = dialog.fan_pages[DeviceKind.SA_FAN]
            result = {"width": width, "height": height, "dpi": dpi,
                      "window": [dialog.width(), dialog.height()], "buttons": {}}
            def within(widget):
                top_left = widget.mapTo(dialog, QPoint(0, 0))
                bottom_right = widget.mapTo(dialog, QPoint(widget.width() - 1, widget.height() - 1))
                return widget.isVisibleTo(dialog) and top_left.x() >= 0 and top_left.y() >= 0 \
                    and bottom_right.x() < dialog.width() and bottom_right.y() < dialog.height()

            def scroll_to(widget):
                parent = widget.parentWidget()
                while parent is not None:
                    if isinstance(parent, QAbstractScrollArea):
                        parent.ensureWidgetVisible(widget)
                        app.processEvents()
                        return within(widget)
                    parent = parent.parentWidget()
                return False

            for key, button in page.w.items():
                if not isinstance(button, QPushButton):
                    continue
                visible = within(button) or scroll_to(button)
                fits = button.width() >= button.fontMetrics().horizontalAdvance(button.text()) + 4
                result["buttons"][key] = {"visible": visible, "text_fits": fits}
                if not visible or not fits:
                    report["failures"].append(f"{width}x{height}:{key}")
            labels = [label for label in page.findChildren(QLabel) if label.isVisibleTo(dialog)]
            result["labels_checked"] = len(labels)
            for label in labels:
                if not label.text():
                    continue
                minimum = max(label.sizeHint().height(), label.fontMetrics().height())
                if label.height() + 1 < minimum:
                    report["failures"].append(f"{width}x{height}:label_height:{label.text()[:20]}")
            result["log_height"] = dialog.log.height()
            result["trend_height"] = dialog.trend.height()
            if dialog.log.height() < 80 or dialog.trend.height() < 120:
                report["failures"].append(f"{width}x{height}:panel_height")
            report["checks"].append(result)
            dialog.close()
            pump(app, 0.2)
    output = Path(os.environ["PHASE3J_DPI_OUTPUT"])
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"failures": report["failures"], "count": len(report["checks"])}, ensure_ascii=True))


if __name__ == "__main__":
    main()
