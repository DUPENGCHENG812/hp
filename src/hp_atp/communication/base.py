"""Device operations used by the session and implemented by the mock adapter."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from hp_atp.models.command import CommandRequest, CommandUpdate
from hp_atp.models.measurement import Measurement
from hp_atp.simulation.config import SimulationConfig


@dataclass(frozen=True, slots=True)
class DeviceStatus:
    connected: bool
    feedback: dict[str, float]
    alarm: str | None = None


class DeviceClient(Protocol):
    """Report transport state and cached device feedback without exposing a plant model."""

    config: SimulationConfig
    clock: Callable[[], float]
    utcnow: Callable[[], datetime]

    def connect(self) -> None: ...
    def disconnect(self) -> None: ...
    def advance(self) -> None: ...
    def get_measurements(self) -> dict[str, Measurement]: ...
    def get_status(self) -> DeviceStatus: ...
    def set_running(self, running: bool, *, immediate: bool = False) -> None: ...
    def send_command(self, request: CommandRequest) -> None: ...
    def cancel_pending(self) -> None: ...
    def poll_updates(self) -> tuple[CommandUpdate, ...]: ...


@runtime_checkable
class FaultInjection(Protocol):
    def inject_fault(self, fault: str | None) -> None: ...
