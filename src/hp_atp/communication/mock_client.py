"""In-process adapter with delayed acknowledgements and simulated faults."""

from collections import deque
from datetime import UTC, datetime
from time import monotonic
from typing import Callable

from hp_atp.communication.base import DeviceStatus
from hp_atp.models.command import CommandRequest, CommandStatus, CommandUpdate
from hp_atp.models.measurement import DataSource, Measurement, RunOrigin
from hp_atp.simulation.config import SimulationConfig, load_channels
from hp_atp.simulation.heat_pump import HeatPump


class MockClient:
    def __init__(
        self, config: SimulationConfig, clock: Callable[[], float] = monotonic,
        utcnow: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.model = HeatPump(config)
        self.running = False
        self.channels = load_channels()
        self.clock = clock
        self.utcnow = utcnow if utcnow is not None else lambda: datetime.now(UTC)
        self.connected = False
        self.fault: str | None = None
        self.pending: tuple[CommandRequest, float] | None = None
        self.updates: deque[CommandUpdate] = deque(maxlen=128)
        self.last_tick = clock()

    def connect(self) -> None:
        self.connected = True
        self.last_tick = self.clock()

    def disconnect(self) -> None:
        self.cancel_pending()
        self.set_running(False, immediate=True)
        self.connected = False

    def get_status(self) -> DeviceStatus:
        alarm = self.fault if self.fault in {"high", "hot", "sensor"} else None
        return DeviceStatus(self.connected, self.model.feedback.copy(), alarm)

    def set_running(self, running: bool, *, immediate: bool = False) -> None:
        self.running = running
        if not running:
            self.model.targets = {key: spec.initial for key, spec in self.config.actuators.items()}
        if immediate:
            for key in self.model.feedback:
                self.model.feedback[key] = 0.0

    def inject_fault(self, fault: str | None) -> None:
        self.fault = fault

    def get_measurements(self) -> dict[str, Measurement]:
        if not self.connected:
            return {}
        stamp = self.utcnow()
        return {
            key: Measurement(
                key, stamp, None if invalid else value, self.channels[key].unit_si,
                RunOrigin.SIMULATION, DataSource.SIMULATED, "sensor" if invalid else None,
            )
            for key, value in self.model.sample().items()
            if key in self.channels
            for invalid in (self.fault == "sensor" and key == "high",)
        }

    def send_command(self, request: CommandRequest) -> None:
        if not self.connected or not self.running or self.pending:
            raise ValueError("Mock adapter is unavailable for dispatch")
        self.pending = request, self.clock()

    def cancel_pending(self) -> None:
        if self.pending:
            request, _ = self.pending
            self.updates.append(CommandUpdate(request.request_id, CommandStatus.CANCELLED, self.utcnow()))
            self.pending = None

    def poll_updates(self) -> tuple[CommandUpdate, ...]:
        if self.pending:
            request, sent = self.pending
            elapsed = self.clock() - sent
            if (self.config.execution_delay_s <= elapsed < self.config.timeout_s
                    and self.fault != "ack"):
                self.model.targets[request.actuator_id] = float(request.setpoint)
                self.updates.append(CommandUpdate(
                    request.request_id, CommandStatus.ACKNOWLEDGED, self.utcnow(), request.setpoint,
                ))
                self.pending = None
        updates = tuple(self.updates)
        self.updates.clear()
        return updates

    def advance(self) -> None:
        now = self.clock()
        self.model.advance(max(0, now - self.last_tick), self.connected and self.running)
        self.last_tick = now
