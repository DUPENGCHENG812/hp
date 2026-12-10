from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from hp_atp.communication.mock_client import MockClient
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.core.state_machine import SystemState
from hp_atp.models.command import CommandStatus
from hp_atp.models.measurement import DataSource, RunOrigin
from hp_atp.simulation.config import SimulationConfig


@pytest.fixture
def run():
    time = [0.0]
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    session = SimulationSession(MockClient(
        SimulationConfig.load(), lambda: time[0], utcnow=lambda: now[0],
    ))
    session.connect()
    session.tick()
    session.start()

    def advance(seconds):
        time[0] += seconds
        now[0] += timedelta(seconds=seconds)
        session.tick()

    return session, advance


def test_dispatch_ack_spacing_and_feedback(run):
    session, advance = run
    submitted = session.submit("compressor", 60)
    assert session.submit("compressor", 60) == submitted
    session.submit("sa_fan", 1100)
    advance(0)
    assert session.dispatched == {"compressor": 60}
    advance(1)
    assert session.latest["compressor"][1].status == CommandStatus.ACKNOWLEDGED
    assert session.feedback["compressor"] < 60
    assert "sa_fan" not in session.dispatched
    advance(4)
    assert session.dispatched["sa_fan"] == 1100
    point = session.measurements["high"]
    assert (point.origin, point.source) == (RunOrigin.SIMULATION, DataSource.SIMULATED)


def test_timeout_and_disconnect_cancel(run):
    session, advance = run
    session.inject("ack")
    with pytest.raises(ValueError, match="out_of_range"):
        session.submit("compressor", 200)
    session.submit("compressor", 55)
    session.submit("sa_fan", 500)
    advance(0)
    advance(3)
    assert session.latest["compressor"][1].status == CommandStatus.TIMED_OUT
    assert session.state == SystemState.FAULT
    assert session.alarm == "command_timeout"
    session.disconnect()
    assert session.history[-1][1].status == CommandStatus.CANCELLED
    session.connect()
    advance(10)
    assert session.state == SystemState.FAULT
    session.reset()
    assert session.state == SystemState.IDLE
    assert not session.dispatched
    assert not any(session.feedback.values())


def test_sensor_fault_emergency_and_reset(run):
    session, advance = run
    session.inject("sensor")
    advance(0.5)
    assert session.state == SystemState.FAULT
    assert not session.measurements["high"].valid
    session.emergency_stop()
    session.inject(None)
    advance(0.5)
    session.reset()
    assert session.state == SystemState.IDLE


def test_seed_reproducibility():
    config = replace(SimulationConfig.load(), seed=42)
    clients = [MockClient(config), MockClient(config)]
    for client in clients:
        client.connect()
    assert clients[0].get_measurements()["high"].value_si == clients[1].get_measurements()["high"].value_si


def test_ack_cannot_apply_after_timeout(run):
    session, advance = run
    session.submit("compressor", 65)
    advance(0)
    advance(4)
    assert session.latest["compressor"][1].status == CommandStatus.TIMED_OUT
    assert session.client.model.targets["compressor"] == 40


@pytest.mark.parametrize("fault", ["high", "hot"])
def test_simulated_alarm_cuts_actuator_feedback(run, fault):
    session, advance = run
    advance(2)
    assert session.feedback["compressor"] > 0
    session.inject(fault)
    advance(0.5)
    assert session.state == SystemState.FAULT
    assert session.alarm == fault
    assert not any(session.feedback.values())


def test_queued_cancellation_does_not_inherit_another_request_command(run):
    session, advance = run
    sent_id = session.submit("compressor", 55)
    advance(0)
    advance(1)
    queued_id = session.submit("compressor", 70)
    session.disconnect()
    sent = [event for request, event in session.history if request.request_id == sent_id]
    queued = [event for request, event in session.history if request.request_id == queued_id]
    assert [event.command for event in sent] == [None, 55, 55]
    assert [event.status for event in queued] == [CommandStatus.QUEUED, CommandStatus.CANCELLED]
    assert all(event.command is None for event in queued)


@pytest.mark.parametrize("missing", [True, False])
def test_missing_and_old_samples_cancel_commands_without_automatic_restart(run, monkeypatch, missing):
    from datetime import timedelta

    session, advance = run
    original = session.client.get_measurements
    request_id = session.submit("compressor", 60)
    advance(0)
    frame = original()
    if missing:
        frame.pop("discharge")
    else:
        frame = {key: replace(sample, timestamp=sample.timestamp - timedelta(hours=1))
                 for key, sample in frame.items()}
    monkeypatch.setattr(session.client, "get_measurements", lambda: frame)
    advance(0.5)
    assert not session.measurements_fresh
    assert session.state == SystemState.FAULT
    assert session.alarm == "stale"
    assert all(not sample.valid for sample in session.measurements.values())
    assert session.history[-1][1].request_id == request_id
    assert session.history[-1][1].status == CommandStatus.CANCELLED
    with pytest.raises(ValueError):
        session.reset()

    monkeypatch.setattr(session.client, "get_measurements", original)
    advance(2)
    assert session.measurements_fresh
    assert session.state == SystemState.FAULT
    session.reset()
    advance(5)
    assert session.state == SystemState.IDLE
    assert not session.dispatched and not any(session.feedback.values())


def test_frozen_frame_expires_on_monotonic_clock(run, monkeypatch):
    session, advance = run
    frame = session.client.get_measurements()
    monkeypatch.setattr(session.client, "get_measurements", lambda: frame)
    advance(0)
    advance(1)
    assert session.measurements_fresh
    advance(session.config.stale_after_s)
    assert session.alarm == "stale"
    assert session.state == SystemState.FAULT


def test_session_uses_only_device_operations():
    from types import SimpleNamespace

    mock = MockClient(SimulationConfig.load())
    device = SimpleNamespace(**{
        attribute: getattr(mock, attribute) for attribute in (
            "config", "clock", "utcnow", "connect", "disconnect", "advance", "get_measurements",
            "get_status", "set_running", "send_command", "cancel_pending", "poll_updates",
        )
    })
    session = SimulationSession(device)
    session.connect()
    session.tick()
    assert session.measurements_fresh
    session.start()
    assert session.setpoints["compressor"] == session.config.actuators["compressor"].initial
    session.submit("compressor", 60)
    session.tick()
    assert session.dispatched["compressor"] == 60
    assert session.setpoints["compressor"] == 40
    session.emergency_stop()
    assert not session.setpoints


def test_default_mock_evaporator_outlet_is_superheated(run):
    session, advance = run
    for _ in range(60):
        advance(0.5)
    assert session.state == SystemState.RUNNING
    readings = session.measurements
    # R744 saturates at 0 °C near 3.485 MPa. Default low-side pressure
    # is below that reference and the outlet exceeds 0 °C.
    assert readings["low"].value_si < 3.485e6
    assert 273.15 < readings["evap_out"].value_si < readings["air_in"].value_si
    assert readings["suction"].value_si > readings["evap_out"].value_si


def test_adapter_link_loss_does_not_restart_mock_on_reconnect(run):
    session, advance = run
    advance(2)
    assert session.feedback["compressor"] > 0
    session.submit("sa_fan", 500)
    session.client.connected = False
    advance(1)
    assert session.state == SystemState.FAULT
    assert not session.connected
    assert session.alarm == "communication"
    assert not any(session.feedback.values())
    session.connect()
    advance(10)
    assert session.state == SystemState.FAULT
    session.reset()
    assert session.state == SystemState.IDLE
    assert not any(session.feedback.values())


def test_protection_supersedes_queued_dispatch_in_same_cycle(run):
    session, advance = run
    session.submit("compressor", 55)
    session.tick(dispatch=False)
    session.safety.monitor_stop = True
    session.dispatch_commands()
    assert session.state == SystemState.FAULT
    assert session.history[-1][1].status == CommandStatus.CANCELLED
    assert not session.client.running and not session.client.pending


def test_reject_invalid_command_and_bad_feedback(run):
    session, advance = run
    for key, value in (("unknown", 2), ("compressor", float("nan")), ("compressor", "60")):
        with pytest.raises(ValueError, match="out_of_range"):
            session.submit(key, value)
    session.client.model.feedback["compressor"] = float("nan")
    advance(0)
    assert session.alarm == "feedback"
    assert not session.client.running


def test_control_worker_exception_stops_session(run, monkeypatch):
    session, advance = run

    def fail():
        raise RuntimeError("test failure")

    monkeypatch.setattr(session.client, "advance", fail)
    session.submit("compressor", 65)
    advance(0.1)
    assert session.alarm == "control_exception"
    assert not session.client.running
    assert not session.queue


def test_sampling_runtime_preserves_test_and_hardware_io_isolation():
    from types import SimpleNamespace

    from hp_atp.acquisition.runtime import poll_inputs, simulation_frame
    from hp_atp.core.run_mode import RunMode

    calls = []
    session = SimpleNamespace(tick=lambda **kwargs: calls.append(("tick", kwargs["dispatch"])))
    logger = SimpleNamespace(poll=lambda: calls.append(("poll",)))
    poll_inputs(session, logger, RunMode.TEST, RunMode.HARDWARE, logger_debug=False, testing=True)
    assert calls == [("poll",)]
    calls.clear()
    poll_inputs(session, logger, RunMode.SIMULATION, RunMode.SIMULATION, logger_debug=False, testing=False)
    assert calls == [("tick", False)]
    assert simulation_frame(session, RunMode.HARDWARE) == {}
