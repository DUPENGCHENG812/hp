"""Read-only LR8450 LAN acquisition with one in-flight query on a persistent TCP connection."""

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import socket
from threading import Event, Thread
from time import perf_counter as monotonic

from hp_atp.communication.devices import DeviceSample, DeviceSnapshot, LinkState, LoggerFault
from hp_atp.communication.logger_console import HIOKI_READ_QUERY, MAX_RESPONSE, parse_value, read_command


log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Channel:
    address: str
    unit: str
    period: float
    expires_in: float
    critical: bool = False


class Schedule:
    """Choose the earliest released channel with a bounded critical burst."""

    def __init__(self, channels):
        self.channels = channels
        self.due = dict.fromkeys((channel.address for channel in channels), 0.0)
        self.burst = 0

    def next(self, now):
        ready = [channel for channel in self.channels if self.due[channel.address] <= now]
        if not ready:
            return None
        priority = [channel for channel in ready if channel.critical]
        normal = [channel for channel in ready if not channel.critical]
        if priority and (not normal or self.burst < 3):
            candidates = priority
            self.burst += 1
        else:
            candidates = normal
            self.burst = 0
        channel = min(candidates, key=lambda item: self.due[item.address])
        self.due[channel.address] = now + channel.period
        return channel


class LoggerAcquisition:
    def __init__(self, profile, channels, publish, received=None):
        self.profile, self.channels, self.publish = profile, channels, publish
        self.received = received
        self.stop = Event()
        self.thread = Thread(target=self.run, name="lr8450-acquisition", daemon=True)
        self.values = {}
        self.revision = self.timeouts = self.reconnects = 0
        self.response_ms = self.sweep_ms = None
        self.updates = {}
        self.last_received = {}
        self.sweep = set()
        self.sweep_started = None
        self.last_fault = None
        self.delimiter = b"\r\n" if profile.delimiter == "crlf" else b"\n"

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join()

    def emit(self, state, error=None):
        self.revision += 1
        self.publish(DeviceSnapshot(state, self.revision, tuple(self.values.items()), self.timeouts,
                                    self.reconnects, self.response_ms, self.sweep_ms,
                                    tuple(self.updates.items()), error, self.last_fault))

    def query(self, connection, channel):
        command = read_command(HIOKI_READ_QUERY, channel.address).encode("ascii")
        started = monotonic()
        deadline = started + self.profile.timeout_ms / 1000
        connection.sendall(command + self.delimiter)
        buffer = bytearray()
        while not self.stop.is_set() and monotonic() < deadline:
            try:
                chunk = connection.recv(min(4096, MAX_RESPONSE + 1 - len(buffer)))
            except socket.timeout:
                continue
            if monotonic() >= deadline:
                raise TimeoutError("device_timeout")
            if not chunk:
                raise ConnectionError("logger_link_lost")
            buffer.extend(chunk)
            end = buffer.find(self.delimiter)
            if end >= 0:
                if end + len(self.delimiter) != len(buffer) or len(buffer) > MAX_RESPONSE:
                    raise ValueError("logger_value_format")
                self.response_ms = (monotonic() - started) * 1000
                try:
                    return buffer[:end].decode("ascii")
                except UnicodeError as exc:
                    raise ValueError("logger_value_format") from exc
            if len(buffer) > MAX_RESPONSE:
                raise ValueError("logger_response_too_long")
        if self.stop.is_set():
            raise InterruptedError
        raise TimeoutError("device_timeout")

    def run(self):
        schedule = Schedule(self.channels)
        reconnecting = False
        failures = 0
        while not self.stop.is_set():
            self.emit(LinkState.RECONNECTING if reconnecting else LinkState.CONNECTING)
            target = None
            operation_started = monotonic()
            try:
                with socket.create_connection((self.profile.host, self.profile.port),
                                              timeout=min(1, self.profile.timeout_ms / 1000)) as connection:
                    connection.settimeout(min(.1, self.profile.timeout_ms / 1000))
                    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    self.emit(LinkState.CONNECTED)
                    while not self.stop.is_set():
                        target = schedule.next(monotonic())
                        if target is None:
                            self.stop.wait(min(.1, max(0, min(schedule.due.values()) - monotonic())))
                            continue
                        if self.sweep_started is None:
                            self.sweep_started = monotonic()
                        operation_started = monotonic()
                        raw = self.query(connection, target)
                        stamp = datetime.now(UTC)
                        try:
                            value, unit = parse_value(raw, target.unit, hioki=True)
                        except ValueError as exc:
                            self.values[target.address] = DeviceSample(None, target.unit, stamp, target.expires_in,
                                                                      reason=str(exc))
                            self.emit(LinkState.ERROR, str(exc))
                        else:
                            tick = monotonic()
                            if target.address in self.last_received:
                                self.updates[target.address] = (tick - self.last_received[target.address]) * 1000
                            self.last_received[target.address] = tick
                            self.values[target.address] = DeviceSample(value, unit, stamp, target.expires_in)
                            self.emit(LinkState.RECEIVING)
                        if self.received:
                            self.received(target.address, self.values[target.address])
                        self.sweep.add(target.address)
                        if len(self.sweep) == len(self.channels):
                            self.sweep_ms = (monotonic() - self.sweep_started) * 1000
                            self.sweep.clear()
                            self.sweep_started = None
                        failures = 0
            except InterruptedError:
                break
            except (OSError, ValueError) as exc:
                timed_out = isinstance(exc, TimeoutError)
                reason = "device_timeout" if timed_out else str(exc) if isinstance(exc, ValueError) else "logger_link_lost"
                self.timeouts += int(timed_out)
                stamp = datetime.now(UTC)
                stage = "query" if target else "connect"
                channel = target.address if target else None
                self.last_fault = LoggerFault(stamp, reason, stage, channel)
                log.warning("LR8450 %s at %s (stage=%s, channel=%s, elapsed_ms=%.1f, deadline_ms=%d, affected=%d)",
                            reason, stamp.isoformat(), stage, channel, (monotonic() - operation_started) * 1000,
                            self.profile.timeout_ms, len(self.channels))
                self.sweep.clear()
                self.sweep_started = None
                # Close the stream on framing / network errors. A late reply on
                # that stream can never be interpreted as another channel.
                self.values = {channel.address: DeviceSample(None, channel.unit, stamp, channel.expires_in,
                                                            reason=reason) for channel in self.channels}
                self.emit(LinkState.TIMEOUT if timed_out else LinkState.ERROR, reason)
                failures = min(failures + 1, 5)
                if self.stop.wait(min(4, .25 * 2 ** (failures - 1))):
                    break
                self.reconnects += 1
                reconnecting = True
        self.values.clear()
        self.emit(LinkState.DISCONNECTED)
