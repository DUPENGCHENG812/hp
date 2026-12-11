from dataclasses import replace
from threading import Timer
from time import monotonic, sleep

import pytest
from PySide6.QtWidgets import QApplication

from hp_atp.communication.mock_client import MockClient
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.core.state_machine import SystemState
from hp_atp.gui.main_window import MainWindow
from hp_atp.simulation.config import SimulationConfig


@pytest.mark.parametrize(("blocked", "fault", "reason"), [(1, "high", "high"), (3, "hot", "hot"), (5, "sensor", "sensor")])
def test_production_runtime_samples_and_stops_while_gui_is_blocked(tmp_path, blocked, fault, reason):
    app = QApplication.instance() or QApplication([])
    config = replace(SimulationConfig.load(), sample_ms=100)
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "records"))
    window = MainWindow(settings, SimulationSession(MockClient(config)), tmp_path / "refprop.json", background=True)
    window.timer.stop()
    engine = window.engine
    try:
        window.toggle_simulation()
        engine.invoke("control_action", "start", "manual")
        engine.invoke("recorder_start", {"name": "GUI block"}, origin="SIMULATION",
                      monitor_channels={"measurement:high": "High pressure"})
        engine.invoke("setpoint", "compressor", 30.)
        baseline = engine.snapshot["sequence"]
        stops = []

        def inject_and_observe():
            fault_at = monotonic()
            engine.invoke("inject", fault)
            deadline = fault_at + 2
            while monotonic() < deadline:
                if engine.snapshot["session"]["alarm"] == reason:
                    stops.append((monotonic() - fault_at) * 1000)
                    return
                sleep(.002)

        timer = Timer(.05, inject_and_observe)
        timer.start()
        sleep(blocked)  # The GUI thread cannot process any Qt timer or event.
        timer.join()
        snapshot = engine.snapshot
        assert snapshot["sequence"] >= baseline + int(blocked / .1) - 2
        assert snapshot["session"]["state"] == SystemState.FAULT
        assert snapshot["session"]["alarm"] == reason
        assert engine.take_events() and snapshot["session"]["history"]
        assert snapshot["session"]["queued"] == 0
        assert not snapshot["session"]["active_request"]
        assert stops and stops[0] < 500
        print(f"GUI block {blocked}s, {reason} stopped in {stops[0]:.2f}ms; queue cleared")
        assert snapshot["record"]["state"] == "recording"
    finally:
        window.close()
        app.processEvents()
    assert not engine._thread.is_alive()


def test_real_window_mode_isolation_and_test_input_commands(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json", background=True)
    try:
        window.show()
        window.toggle_simulation()
        window.refresh()
        window.open_protection_test()
        assert window.run_modes.mode == "Test"
        window.protection_test.set_input("high", 11e6)
        with pytest.raises(ValueError, match="start_unavailable"):
            window.submit_setpoint("compressor", 40.)
        window.test_dialog.accept()
        window.refresh()
        assert window.run_modes.mode == "Simulation"
        assert not window.session.connected
        assert window.engine.snapshot["test"] is None
    finally:
        window.close()
        app.processEvents()


def test_stop_bypasses_full_runtime_mailbox_and_cancels_unstarted_operations():
    from threading import Event

    from hp_atp.core.runtime_thread import RuntimeThread

    entered, release, stopped = Event(), Event(), Event()
    commands = []

    class Model:
        def snapshot(self):
            return {"observed_at": None}

        def step(self):
            pass

        def block(self):
            entered.set()
            assert release.wait(3)

        def normal(self):
            commands.append("normal")

        def emergency_stop(self):
            commands.append("emergency")
            stopped.set()

        def close(self):
            pass

    engine = RuntimeThread(Model(), .05, capacity=2)
    try:
        engine.submit("block")
        assert entered.wait(2)
        a, b = engine.submit("normal"), engine.submit("normal")
        with pytest.raises(ValueError, match="runtime_busy"):
            engine.submit("normal")
        engine.stop_now("emergency_stop", emergency=True)
        assert a.cancelled() and b.cancelled()
        release.set()
        assert stopped.wait(2)
        assert commands == ["emergency"]
    finally:
        release.set()
        engine.close()


def test_slow_csv_drain_and_write_failure_do_not_block_runtime_protection(tmp_path, monkeypatch):
    from threading import Event

    from hp_atp.storage.experiment_files import ExperimentFiles

    entered, release = Event(), Event()

    def fail_after_slow_disk(self, _name, _rows):
        entered.set()
        assert release.wait(4)
        raise OSError("synthetic slow disk failure")

    monkeypatch.setattr(ExperimentFiles, "_write", fail_after_slow_disk)
    _app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "records"))
    config = replace(SimulationConfig.load(), sample_ms=100)
    window = MainWindow(settings, SimulationSession(MockClient(config)), tmp_path / "refprop.json", background=True)
    engine = window.engine
    try:
        window.toggle_simulation()
        engine.invoke("control_action", "start", "manual")
        engine.invoke("recorder_start", {"name": "slow disk"}, origin="SIMULATION",
                      monitor_channels={"measurement:high": "High pressure"})
        assert entered.wait(3)
        started = monotonic()
        engine.invoke("recorder_stop")
        assert monotonic() - started < .5
        assert engine.snapshot["record"]["finalizing"]
        engine.invoke("inject", "high")
        deadline = monotonic() + 1
        while engine.snapshot["session"]["alarm"] != "high" and monotonic() < deadline:
            sleep(.01)
        assert engine.snapshot["session"]["alarm"] == "high"
        assert engine.snapshot["record"]["finalizing"]
        release.set()
        deadline = monotonic() + 1
        while not engine.snapshot["record"]["error"] and monotonic() < deadline:
            sleep(.01)
        assert "synthetic slow disk failure" in engine.snapshot["record"]["error"]
    finally:
        release.set()
        window.close()


def test_queued_pre_fault_setpoints_are_discarded_before_the_next_action():
    from threading import Event

    from hp_atp.core.runtime_thread import RuntimeThread

    entered, release = Event(), Event()

    class Model:
        state = SystemState.RUNNING

        def snapshot(self):
            return {"session": {"state": self.state}, "observed_at": None}

        def step(self):
            pass

        def trip(self):
            entered.set()
            assert release.wait(2)
            self.state = SystemState.FAULT

        def setpoint(self):
            pytest.fail("Pre-fault setpoint must never run")

        def close(self):
            pass

    engine = RuntimeThread(Model(), .05)
    try:
        trip = engine.submit("trip")
        assert entered.wait(1)
        stale = engine.submit("setpoint")
        release.set()
        trip.result(timeout=2)
        assert stale.cancelled()
    finally:
        release.set()
        engine.close()


def test_ack_timeout_clears_pending_commands_without_restarting_after_reset(tmp_path):
    _app = QApplication.instance() or QApplication([])
    config = replace(SimulationConfig.load(), sample_ms=100, execution_delay_s=.05, timeout_s=.35)
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(config)),
                        tmp_path / "refprop.json", background=True)
    engine = window.engine
    try:
        window.toggle_simulation()
        engine.invoke("control_action", "start", "manual")
        engine.invoke("inject", "ack")
        engine.invoke("setpoint", "compressor", 30.)
        deadline = monotonic() + 2
        while not engine.snapshot["session"]["alarm"] and monotonic() < deadline:
            sleep(.01)
        state = engine.snapshot["session"]
        assert state["alarm"] == "command_timeout"
        assert state["queued"] == 0 and not state["active_request"]
        engine.invoke("inject", None)
        engine.invoke("control_action", "reset", "manual")
        sleep(.2)
        assert engine.snapshot["session"]["state"] == SystemState.IDLE
        assert not engine.snapshot["session"]["dispatched"]
    finally:
        window.close()


def test_diagnostic_export_includes_devices_and_runtime_queues(tmp_path, monkeypatch):
    import json

    from PySide6.QtWidgets import QFileDialog

    _app = QApplication.instance() or QApplication([])
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json", background=True)
    try:
        output = tmp_path / "diagnostics.json"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(output), "JSON"))
        window.diagnostic_panel.export()
        report = json.loads(output.read_text(encoding="utf-8"))
        assert report["runtime"]["queue"] >= 0
        assert report["runtime"]["devices"]["Simulation"]["state"] == "disconnected"
        assert report["runtime"]["devices"]["LR8450"]["state"] == "unconfigured"
    finally:
        window.close()


def test_control_requests_bypass_full_ordinary_queue():
    from threading import Event

    from hp_atp.core.runtime_thread import RuntimeThread

    entered, release = Event(), Event()
    order = []

    class Model:
        def snapshot(self):
            return {"observed_at": None}

        def step(self):
            pass

        def block(self):
            entered.set()
            assert release.wait(2)

        def normal(self):
            order.append("normal")

        def setpoint(self):
            order.append("setpoint")

        def close(self):
            pass

    engine = RuntimeThread(Model(), .05, capacity=1)
    try:
        engine.submit("block")
        assert entered.wait(1)
        normal = engine.submit("normal")
        control = engine.submit("setpoint")
        assert engine.queue_length == 2
        release.set()
        control.result(timeout=2)
        normal.result(timeout=2)
        assert order == ["setpoint", "normal"]
    finally:
        release.set()
        engine.close()


def test_slow_parquet_seal_does_not_delay_background_protection(tmp_path, monkeypatch):
    from threading import Event

    from hp_atp.storage.archive import Archive

    entered, release = Event(), Event()
    seal = Archive.seal

    def stalled(self, *args, **kwargs):
        entered.set()
        assert release.wait(4)
        return seal(self, *args, **kwargs)

    monkeypatch.setattr(Archive, "seal", stalled)
    app = QApplication.instance() or QApplication([])
    config = replace(SimulationConfig.load(), sample_ms=100)
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "records"))
    window = MainWindow(settings, SimulationSession(MockClient(config)), tmp_path / "refprop.json", background=True)
    engine = window.engine
    try:
        if window.archive_page.work:
            window.archive_page.work[0].result(timeout=10)
        window.toggle_simulation()
        engine.invoke("control_action", "start", "manual")
        engine.invoke("recorder_start", {"name": "slow synthetic storage"}, origin="SIMULATION")
        engine.invoke("setpoint", "compressor", 30.)
        initial = engine.snapshot["sequence"]
        deadline = monotonic() + 2
        while engine.snapshot["sequence"] <= initial and monotonic() < deadline:
            sleep(.01)
        engine.invoke("recorder_stop")
        assert entered.wait(8)
        assert engine.snapshot["record"]["finalizing"]
        at = monotonic()
        engine.invoke("inject", "high")
        while engine.snapshot["session"]["alarm"] != "high" and monotonic() - at < .5:
            sleep(.002)
        delay = (monotonic() - at) * 1000
        assert engine.snapshot["session"]["alarm"] == "high"
        assert delay < 500
        assert not engine.snapshot["session"]["queued"]
        assert engine.snapshot["record"]["finalizing"]
        print(f"Blocked Parquet seal, high pressure stopped in {delay:.2f} ms")
    finally:
        release.set()
        window.close()
        app.processEvents()
    assert not engine._thread.is_alive()
