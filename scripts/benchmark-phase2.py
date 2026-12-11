"""Real Qt plus a local synthetic LR8450 server. No field device is contacted."""

import argparse
from collections import Counter
import csv
from dataclasses import replace
import json
import os
from pathlib import Path
from socket import IPPROTO_TCP, TCP_NODELAY
from socketserver import StreamRequestHandler, ThreadingTCPServer
from statistics import mean
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, process_time, sleep

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QLabel

from hp_atp.acquisition.registry import MeasurementItem
from hp_atp.communication.mock_client import MockClient
from hp_atp.communication.profiles import ConnectionProfiles
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.diagnostics import resident_bytes
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.gui.main_window import MainWindow
from hp_atp.gui.trend_axes import AxisSpec
from hp_atp.simulation.config import SimulationConfig
from hp_atp.storage.archive import Archive, analytics
from hp_atp.storage.circuit_layout import SensorBinding


VALUES = {1: (6.5e6, "Pa"), 2: (3.2e6, "Pa"), 3: (332., "K"), 4: (296., "K"), 5: (1300., "W")}


class SyntheticLogger(StreamRequestHandler):
    def handle(self):
        self.request.setsockopt(IPPROTO_TCP, TCP_NODELAY, 1)
        while True:
            try:
                request = self.rfile.readline()
            except OSError:
                return
            if not request:
                return
            parts = request.strip().split()
            if len(parts) != 2 or parts[0] != b":MEMORY:VREAL?":
                return
            index = int(parts[1].split(b"_")[1])
            self.server.queries[index] += 1
            base, _ = VALUES.get(index, (290. + index / 20, "K"))
            sleep(.002)
            try:
                self.wfile.write(f":MEMORY:VREAL {base + self.server.queries[index] % 20 / 100:.8g}\r\n".encode())
            except OSError:
                return


def wait_gui(app, predicate, limit=5):
    deadline = monotonic() + limit
    while monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        sleep(.01)
    raise RuntimeError("Synthetic fixture did not warm up")


def summarize(values):
    ordered = sorted(values)
    return [round(mean(ordered), 3), round(ordered[int((len(ordered) - 1) * .95)], 3), round(ordered[-1], 3)]


def run(args):
    started = monotonic()
    app = QApplication([])
    with TemporaryDirectory(prefix="thermolab-phase2-") as folder, ThreadingTCPServer(("127.0.0.1", 0), SyntheticLogger) as server:
        server.queries = Counter()
        source = Thread(target=server.serve_forever, daemon=True)
        source.start()
        os.chdir(folder)
        settings = replace(ConfigManager.defaults(), data_directory=str(Path(folder) / "records"))
        session = SimulationSession(MockClient(SimulationConfig.load()))
        window = MainWindow(settings, session, Path(folder) / "runtime/refprop.json", background=True)
        if args.screenshot:
            title = next((label for label in window.findChildren(QLabel) if label.text() == "ThermoLab"), None)
            if title is not None:
                title.setText("ThermoLab · Simulated LR8450 TCP")
        record = None
        try:
            profiles = ConnectionProfiles()
            window.connection_store.save(replace(profiles, logger=replace(
                profiles.logger, host="127.0.0.1", port=server.server_address[1], timeout_ms=250)))
            fixtures = tuple(MeasurementItem(
                f"p2_{i:02d}", f"CH{i:02d}", unit,
                SensorBinding(source="logger", input_channel=f"CH1_{i}", input_unit=unit),
                period=.25, display_unit="MPa(a)" if unit == "Pa" else unit,
            ) for i in range(1, args.channels + 1)
              for _, unit in (VALUES.get(i, (0., "K")),))
            mapping = {"high": "p2_01", "low": "p2_02", "discharge": "p2_03",
                       "sa_temperature": "p2_04", "sh": "metric:sh"}
            window.measurements.replace_items(fixtures, mapping)
            window.apply_registry()
            window.showMaximized()
            app.processEvents()
            startup = (monotonic() - started) * 1000
            window.mode_selector.setCurrentIndex(1)
            wait_gui(app, lambda: len(window.engine.snapshot["frame"]) == args.channels and
                     all(value.valid for value in window.engine.snapshot["frame"].values()))
            keys = tuple(f"measurement:p2_{i:02d}" for i in range(1, 7))
            axes = tuple(AxisSpec(f"p2_axis_{i}", unit=window.trend.variables[key][1],
                                  name=f"CH{i + 1:02d}", side="left" if i % 2 == 0 else "right")
                         for i, key in enumerate(keys))
            window.trend.set_axis_configuration(axes, {key: axis.key for key, axis in zip(keys, axes, strict=True)})
            window.trend.set_channels(keys)
            window.secondary_trend.set_channels(keys[:4])
            window.diagnostic_panel.enable.setChecked(True)
            record = window.recorder.start({"name": "Synthetic LR8450 fixture"}, window.session,
                                            monitor_channels={f"measurement:{item.id}": item.name for item in fixtures},
                                            origin="HARDWARE")
            start_seq = window.engine.snapshot["sequence"]
            cpu_start, run_start = process_time(), monotonic()
            rss = []
            heartbeats = []
            last = run_start
            peak_queue = archive_peak = 0

            def heartbeat():
                nonlocal last, peak_queue, archive_peak
                now = monotonic()
                heartbeats.append(max(0., (now - last) * 1000 - 50))
                last = now
                record_snapshot = window.engine.snapshot["record"]
                peak_queue = max(peak_queue, record_snapshot["queue"])
                archive_peak = max(archive_peak, record_snapshot.get("archive_peak", 0))

            def sample_rss():
                rss.append(round(resident_bytes() / 1048576, 2))
                if len(rss) % 300 == 0:
                    print(f"{monotonic() - run_start:.0f} s · {rss[-1]} MiB", flush=True)

            pulse = QTimer(interval=50, timerType=Qt.TimerType.PreciseTimer)
            pulse.timeout.connect(heartbeat)
            pulse.start()
            probe = QTimer(interval=1000)
            probe.timeout.connect(sample_rss)
            sample_rss()
            probe.start()

            if args.diagnostic_view:
                window.nav.setCurrentRow(window.pages["settings"])
                window.settings_hub.show_section("system_diagnostics")
            if args.device_view:
                window.nav.setCurrentRow(window.pages["settings"])
                window.settings_hub.show_section("startup_checks")
            finish = QTimer(timerType=Qt.TimerType.PreciseTimer, interval=args.seconds * 1000, singleShot=True)
            finish.timeout.connect(lambda: app.exit(0))
            finish.start()
            app.exec()
            pulse.stop()
            probe.stop()
            duration = monotonic() - run_start
            sample_rss()
            if args.screenshot:
                assert window.grab().save(str(args.screenshot))
            report = {
                "elapsed_s": duration, "startup_ms": startup, "channels": args.channels,
                "cpu_percent": (process_time() - cpu_start) * 100 / duration,
                "rss_mib": rss, "csv_queue_peak_sampled": peak_queue, "archive_queue_peak_sampled": archive_peak,
                "gui_delay_ms_mean_p95_max": summarize(heartbeats),
                "runtime_sequence_delta": window.engine.snapshot["sequence"] - start_seq,
                "diagnostics": window.diagnostics.snapshot(),
                "communications": window.device_diagnostics(),
                "protection": window.circuit_alarms, "csv_error": window.recorder.error,
            }
        finally:
            window.close()
            app.processEvents()
            server.shutdown()
            source.join()
        if args.archive:
            archive = Archive(Path(folder) / "records/ThermoLab_Data")
            segments = archive.list("segments")
            with analytics() as db:
                files = [str(archive.path(item["parquet"])) for item in segments if item["kind"] == "raw"]
                rows, unique, missing = db.execute(
                    "SELECT count(*), count(DISTINCT sample_id), count(*) FILTER (WHERE received_at IS NULL) "
                    "FROM read_parquet(?)", [files],
                ).fetchone()
            report["archive"] = {"rows": rows, "distinct_sample_ids": unique, "missing_received_at": missing,
                                 "phases": {item["kind"]: item["status"] for item in segments},
                                 "verified_segments": sum(item["status"] == "verified" for item in segments),
                                 "staging_bytes": sum(item.get("csv_bytes", 0) for item in segments),
                                 "parquet_bytes": sum(item.get("bytes", 0) for item in segments)}
        report["requests"] = sum(server.queries.values())
        groups = Counter()
        seen = set()
        invalid = 0
        with (record / "monitor_data.csv").open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                groups[row["timestamp"]] += 1
                key = row["timestamp"], row["key"]
                seen.add(key)
                invalid += int(row["valid"] != "1" or row["source"] != "MEASURED" or not row["sample_time"])
        report.update(csv_rows=len(seen), csv_frames=len(groups), csv_invalid=invalid,
                      csv_duplicate_keys=sum(groups.values()) - len(seen),
                      csv_frames_by_row_count=dict(Counter(groups.values())))
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        if args.archive:
            assert rows and rows == unique and not missing, "Archived sample identity failed"
            assert all(item["status"] == "verified" for item in segments), "An archive segment was not verified"
        assert not report["csv_duplicate_keys"], "Duplicate CSV measurement and frame keys"
        assert all(count == args.channels for count in groups.values()), "Incomplete CSV frames"
        assert not report["csv_error"], "CSV writing failed"
        if not args.allow_communication_faults:
            assert not invalid and not report["protection"], "Invalid measurement or protection alarm"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--allow-communication-faults", action="store_true")
    parser.add_argument("--seconds", default=15, type=int)
    parser.add_argument("--channels", default=64, type=int, choices=(16, 32, 64, 128))
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--screenshot", type=Path)
    parser.add_argument("--diagnostic-view", action="store_true")
    parser.add_argument("--device-view", action="store_true")
    options = parser.parse_args()
    options.output = options.output.absolute()
    if options.screenshot:
        options.screenshot = options.screenshot.absolute()
    run(options)
