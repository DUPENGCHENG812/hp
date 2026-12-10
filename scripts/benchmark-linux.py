"""Measure the dashboard on a fresh, synthetic simulation profile."""
import argparse
from array import array
from collections import defaultdict
from dataclasses import replace
from functools import wraps
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import monotonic, process_time
import csv
import json
import os

startup = monotonic()
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication

from hp_atp.communication.mock_client import MockClient
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.gui.main_window import MainWindow
from hp_atp.core.safety import SafetySupervisor
from hp_atp.simulation.config import SimulationConfig
from hp_atp.storage.experiment_files import ExperimentFiles

parser = argparse.ArgumentParser()
parser.add_argument('scenario', choices=['idle', 'simulation', 'recording', 'multiaxis'])
parser.add_argument('--seconds', type=int, default=10)
parser.add_argument('--output', type=Path, required=True)
parser.add_argument('--screenshot', type=Path)
parser.add_argument('--diagnostics', action='store_true')
parser.add_argument('--runtime', action='store_true', help='Benchmark the Phase 2 threaded runtime')
parser.add_argument('--diagnostic-view', action='store_true')
args = parser.parse_args()
metrics = defaultdict(lambda: array("d"))
sample_times, rss, queues = array("d"), [], []

def profile(cls, attribute, label):
    original = getattr(cls, attribute)
    @wraps(original)
    def timed(self, *parameters, **kwargs):
        start = monotonic()
        try:
            return original(self, *parameters, **kwargs)
        finally:
            metrics[label].append((monotonic() - start) * 1000)
            if label == ('runtime_cycle' if args.runtime else 'sample'):
                sample_times.append(start)
    setattr(cls, attribute, timed)

from hp_atp.gui.home import HomePage
from hp_atp.gui.trend import TrendPage
from hp_atp.thermodynamics.service import PropertyService
for cls, attr, name in [(MainWindow, 'sample', 'sample'), (MainWindow, 'sample_cycle', 'sample_cycle'),
                        (HomePage, 'update_circuit_metrics', 'measurements_gui'), (MainWindow, 'render', 'render'),
                        (SafetySupervisor, 'evaluate', 'safety'), (MainWindow, 'update_automatic', 'automatic'), (MainWindow, 'evaluate_monitor_limits', 'monitor_protection'),
                        (SimulationSession, 'tick', 'session_tick'), (TrendPage, 'draw', 'trend'),
                        (PropertyService, '_analyze_all', 'property_jobs'),
                        (ExperimentFiles, '_write', 'csv_write')]:
    profile(cls, attr, name)

if args.runtime:
    from hp_atp.core.experiment_runtime import ExperimentRuntime
    from hp_atp.gui.runtime_views import RecorderView
    profile(ExperimentRuntime, "step", "runtime_cycle")
    profile(RecorderView, "stop", "record_stop_request")


def summary(points):
    if not points:
        return {'n': 0}
    values = sorted(points)
    return dict(n=len(values), mean=round(mean(values), 3),
                p95=round(values[int((len(values) - 1) * .95)], 3), max=round(values[-1], 3))

app = QApplication([])
with TemporaryDirectory(prefix='thermolab-bench-') as temp:
    os.chdir(temp)
    session = SimulationSession(MockClient(SimulationConfig.load()))
    config = replace(ConfigManager.defaults(), data_directory=str(Path(temp) / 'records'))
    runtime_options = {"background": True} if args.runtime else {}
    window = MainWindow(config, session, Path(temp) / 'runtime/refprop.json', **runtime_options)
    window.showMaximized()
    app.processEvents()
    ready_ms = (monotonic() - startup) * 1000
    if args.scenario != 'idle':
        window.toggle_simulation()
        window.refresh()
        if args.runtime:
            window.engine.invoke("control_action", "start", "manual")
        else:
            session.start()
    if args.scenario == 'multiaxis':
        from hp_atp.gui.trend_axes import AxisSpec
        keys = ('high', 'low', 'sa_temperature', 'ambient', 'power', 'fb_sa_fan')
        axes = tuple(AxisSpec(f'axis-{index}', name=label, side='left' if index % 2 == 0 else 'right',
                              unit=window.trend.variables[key][1])
                     for index, (key, label) in enumerate(zip(keys, ('HP', 'LP', 'SA', 'OA', 'Power', 'SA fan'))))
        window.trend.set_axis_configuration(axes, {key: axis.key for key, axis in zip(keys, axes)})
        window.trend.set_channels(keys)
        window.secondary_trend.set_channels(('high', 'low', 'power', 'fb_sa_fan'))
    if args.diagnostics or args.diagnostic_view:
        window.diagnostic_panel.enable.setChecked(True)
    if args.diagnostic_view:
        window.nav.setCurrentRow(window.pages["settings"])
        window.settings_hub.show_section("system_diagnostics")
        app.processEvents()
    record = None
    if args.scenario in ('recording', 'multiaxis'):
        record = window.recorder.start({'name': 'Synthetic benchmark'}, session, monitor_channels={
            'measurement:high': 'HP', 'measurement:low': 'LP', 'measurement:power': 'Power',
        }, origin='SIMULATION')
    metrics.clear()
    del sample_times[:]
    started = last_ping = monotonic()
    cpu_started = process_time()
    ping = QTimer(timerType=Qt.TimerType.PreciseTimer, interval=50)
    def heartbeat():
        global last_ping
        now = monotonic()
        metrics['event_delay'].append(max(0., (now - last_ping) * 1000 - 50))
        last_ping = now
    ping.timeout.connect(heartbeat)
    ping.start()
    monitor = QTimer(interval=1000)
    def collect():
        with open('/proc/self/status') as status:
            rss.append(next(int(line.split()[1]) / 1024 for line in status if line.startswith('VmRSS:')))
        if args.seconds >= 600 and len(rss) % 300 == 0:
            print(f"{monotonic() - started:.0f} s · {rss[-1]:.1f} MiB", flush=True)
        if files := window.recorder.files:
            queues.append(files.queue_length if args.runtime else files.queue_peak
                          if hasattr(files, "queue_peak") else len(files._pending))
    monitor.timeout.connect(collect)
    monitor.start()
    collect()
    finish = QTimer(timerType=Qt.TimerType.PreciseTimer, singleShot=True)
    finish.timeout.connect(lambda: app.exit(0))
    finish.start(args.seconds * 1000)
    app.exec()
    collect()
    elapsed = monotonic() - started
    cpu = 100 * (process_time() - cpu_started) / elapsed
    ping.stop()
    monitor.stop()
    final_state = str(window.session.state)
    alarm = window.session.alarm
    if args.screenshot:
        window.grab().save(str(args.screenshot))
    stop_ms = None
    if record:
        stopping_at = monotonic()
        window.recorder.stop()
        stop_ms = (monotonic() - stopping_at) * 1000
    window.close()
    result = dict(scenario=args.scenario, seconds=round(elapsed, 3), startup_ms=round(ready_ms, 2),
                  cpu_percent=round(cpu, 2), rss_start_mib=round(rss[0], 2),
                  rss_end_mib=round(rss[-1], 2), rss_peak_mib=round(max(rss), 2),
                  rss_samples_mib=[round(x, 2) for x in rss],
                  max_queue_observed=max(queues, default=0), csv_stop_ms=stop_ms,
                  sample_period_ms=summary([(b-a)*1000 for a,b in zip(sample_times, sample_times[1:])]),
                  timings_ms={name:summary(values) for name, values in metrics.items()},
                  refprop=window.property_service.status, final_state=final_state, alarm=alarm)
    if record:
        with (record / 'monitor_data.csv').open(encoding='utf-8', newline='') as stream:
            rows = list(csv.DictReader(stream))
        from collections import Counter
        groups = Counter(row['timestamp'] for row in rows)
        result.update(csv_rows=len(rows), csv_frames=len(groups),
                      csv_complete=all(n == 3 for n in groups.values()),
                      csv_unique=len({(row['timestamp'], row['key']) for row in rows}) == len(rows),
                      csv_valid=sum(row['valid'] == '1' for row in rows))
    args.output.write_text(json.dumps(result, indent=2))
