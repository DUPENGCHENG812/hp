from collections import Counter
from contextlib import contextmanager
from socket import IPPROTO_TCP, TCP_NODELAY
from socketserver import StreamRequestHandler, ThreadingTCPServer
from threading import Thread
from time import monotonic, sleep

import pytest

from hp_atp.communication.devices import DeviceManager, LinkState
from hp_atp.communication.logger_acquisition import Channel, LoggerAcquisition, Schedule
from hp_atp.communication.profiles import InstrumentProfile


@contextmanager
def fixture_logger(response):
    calls = Counter()

    class Handler(StreamRequestHandler):
        def handle(self):
            calls["connect"] += 1
            self.request.setsockopt(IPPROTO_TCP, TCP_NODELAY, 1)
            for line in self.rfile:
                channel = line.decode().split()[1]
                calls[channel] += 1
                try:
                    payload = response(channel, calls[channel])
                    if payload is None:
                        return
                    for chunk in payload:
                        self.wfile.write(chunk)
                except OSError:
                    return

    with ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield InstrumentProfile("tcp", "hioki", *server.server_address, timeout_ms=180), calls
        finally:
            server.shutdown()
            thread.join()


def wait_for(function, timeout=4):
    end = monotonic() + timeout
    while monotonic() < end:
        value = function()
        if value:
            return value
        sleep(.01)
    pytest.fail("Fixture did not reach expected state")


@pytest.mark.parametrize("count", (16, 32, 64))
def test_persistent_logger_poll_is_independent_of_qt(count):
    channels = tuple(Channel(f"CH1_{i}", "K", .1, 2., i < 3) for i in range(1, count + 1))
    manager = DeviceManager()
    with fixture_logger(lambda ch, n: (b":MEMORY:VREAL ", b"287.0\r\n")) as (profile, calls):
        worker = LoggerAcquisition(profile, channels, lambda value: manager.publish("logger", value))
        worker.start()
        try:
            wait_for(lambda: len(manager.snapshot("logger").update_ms) == count)
            state = manager.snapshot("logger")
            assert state.state == LinkState.RECEIVING
            assert state.sweep_ms is not None and state.sweep_ms >= 0
            assert state.response_ms is not None and state.response_ms >= 0
            assert all(value.measured_at is None for _, value in state.values)
            assert calls["connect"] == 1
        finally:
            worker.close()
        assert manager.snapshot("logger").state == LinkState.DISCONNECTED


def test_partial_late_reply_and_disconnect_cannot_be_attributed_to_next_channel():
    channels = (Channel("CH1_1", "K", .1, .3, True), Channel("CH1_2", "K", .1, 3.))
    states = []
    manager = DeviceManager()

    def publish(value):
        states.append(value)
        manager.publish("logger", value)

    def response(channel, n):
        if channel == "CH1_1" and n == 1:
            def partial():
                yield b":MEMORY:VREAL "
                sleep(.27)
                yield b"99999\r\n"
            return partial()
        if channel == "CH1_2" and n == 1:
            return None
        return (b"280\r\n",) if channel == "CH1_1" else (b"290\r\n",)

    with fixture_logger(response) as (profile, calls):
        worker = LoggerAcquisition(profile, channels, publish)
        worker.start()
        try:
            wait_for(lambda: len(manager.snapshot("logger").update_ms) == 2)
            state = manager.snapshot("logger")
            assert [sample.value for _, sample in sorted(state.values)] == [280., 290.]
            assert state.timeouts >= 1 and state.reconnects >= 2 and calls["connect"] >= 3
            failures = [event for event in states if event.state in (LinkState.TIMEOUT, LinkState.ERROR)]
            assert all(all(sample.value is None for _, sample in event.values) for event in failures)
        finally:
            worker.close()


def test_critical_channels_cannot_starve_normal_channels():
    schedule = Schedule(tuple(Channel(str(n), "K", .1, 1, n < 4) for n in range(8)))
    selected = [schedule.next(n).address for n in range(8)]
    assert all(int(key) < 4 for key in selected[:3])
    assert int(selected[3]) >= 4 and int(selected[-1]) >= 4


def test_two_tcp_devices_and_readonly_meter_have_independent_latest_values():
    from datetime import UTC, datetime

    from hp_atp.communication.devices import DeviceSnapshot
    from hp_atp.communication.instrument_adapters import SimulatedMeter
    from hp_atp.communication.profiles import ConnectionProfiles

    manager = DeviceManager()
    channels = (Channel("CH1_1", "K", .1, 1.),)
    with fixture_logger(lambda *_: (b"280\r\n",)) as (first, _), fixture_logger(
            lambda *_: (b"300\r\n",)) as (second, _):
        a = LoggerAcquisition(first, channels, lambda state: manager.publish("a", state))
        b = LoggerAcquisition(second, channels, lambda state: manager.publish("b", state))
        a.start()
        b.start()
        try:
            meter = SimulatedMeter(ConnectionProfiles().meter, {"power": (1320., "W")}, lambda: datetime.now(UTC))
            manager.publish("meter", DeviceSnapshot(LinkState.RECEIVING, 1, tuple(meter.read().items())))
            wait_for(lambda: manager.snapshot("a").values and manager.snapshot("b").values)
            assert [dict(manager.snapshot(key).values)["CH1_1"].value for key in ("a", "b")] == [280., 300.]
            assert dict(manager.snapshot("meter").values)["power"].value == 1320.
        finally:
            a.close()
            b.close()


def test_single_timeout_invalidates_all_64_then_latches_fault_after_recovery():
    from datetime import UTC, datetime
    from threading import Event
    from types import SimpleNamespace

    from hp_atp.acquisition.circuit_readings import CircuitReadings
    from hp_atp.communication.circuit_logger import CircuitLogger
    from hp_atp.core.protection import circuit_protection
    from hp_atp.models.measurement import DataSource, Measurement, RunOrigin
    from hp_atp.simulation.config import SimulationConfig

    inject = Event()
    timed_out = Event()
    channels = tuple(Channel(f"CH1_{i}", "K", .08, 3., i <= 3) for i in range(1, 65))
    manager = DeviceManager()
    states = []

    def publish(snapshot):
        if snapshot.state == LinkState.TIMEOUT:
            states.append(snapshot)
        manager.publish("logger", snapshot)

    def response(channel, _):
        if channel == "CH1_1" and inject.is_set() and not timed_out.is_set():
            timed_out.set()

            def delayed():
                yield b":MEMORY:VREAL "
                sleep(.24)
                yield b"99999\r\n"
            return delayed()
        return (b"287.0\r\n",)

    with fixture_logger(response) as (profile, calls):
        worker = LoggerAcquisition(profile, channels, publish)
        logger = CircuitLogger(SimpleNamespace(load=lambda: None), CircuitReadings({}), manager=manager)
        logger.targets = channels
        worker.start()
        try:
            wait_for(lambda: len(manager.snapshot("logger").update_ms) == 64)
            logger.poll()
            inject.set()
            wait_for(lambda: bool(states))
            assert states[0].timeouts == 1 and len(states[0].values) == 64
            assert all(sample.value is None and sample.reason == "device_timeout" for _, sample in states[0].values)
            wait_for(lambda: manager.snapshot("logger").reconnects == 1 and
                     all(sample.value == 287.0 for _, sample in manager.snapshot("logger").values))
            logger.poll()  # Deliberately consume only the recovered snapshot.
            assert logger.new_fault.channel == "CH1_1" and logger.new_fault.stage == "query"
            assert calls["connect"] == 2 and manager.snapshot("logger").timeouts == 1
            now = datetime.now(UTC)
            config = SimulationConfig.load()
            roles = {key: Measurement(key, now, value, unit, RunOrigin.HARDWARE, DataSource.MEASURED)
                     for key, value, unit in (("high", 5e6, "Pa"), ("low", 2e6, "Pa"), ("discharge", 310, "K"))}
            assert circuit_protection(config, roles, roles, now, link_fault=logger.critical_link_fault)["stale"]
            logger.poll()
            assert not circuit_protection(config, roles, roles, now, link_fault=logger.critical_link_fault)["stale"]
        finally:
            worker.close()
