"""Protocol boundaries for future P-board and WT1806R integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from hp_atp.communication.base import DeviceClient
from hp_atp.communication.devices import DeviceSample
from hp_atp.communication.profiles import BoardProfile, InstrumentProfile
from hp_atp.models.command import CommandRequest, CommandUpdate


class BoardAdapter(Protocol):
    """The session's arbiter owns scheduling, retries and safety authorization."""

    profile: BoardProfile

    def send(self, request: CommandRequest) -> None: ...
    def feedback(self) -> dict[str, float]: ...
    def updates(self) -> tuple[CommandUpdate, ...]: ...
    def cancel(self) -> None: ...


class MeterAdapter(Protocol):
    """Separate read-only telemetry from heat-pump commands."""

    profile: InstrumentProfile

    def read(self) -> dict[str, DeviceSample]: ...


@dataclass(slots=True)
class SimulatedBoard:
    profile: BoardProfile
    device: DeviceClient

    def send(self, request: CommandRequest) -> None:
        self.device.send_command(request)

    def feedback(self) -> dict[str, float]:
        return self.device.get_status().feedback

    def updates(self) -> tuple[CommandUpdate, ...]:
        return self.device.poll_updates()

    def cancel(self) -> None:
        self.device.cancel_pending()


@dataclass(slots=True)
class SimulatedMeter:
    profile: InstrumentProfile
    fixture: dict[str, tuple[float, str]]
    clock: Callable[[], datetime]
    expires_in: float = 3.0

    def read(self) -> dict[str, DeviceSample]:
        received: datetime = self.clock()
        return {channel: DeviceSample(value, unit, received, self.expires_in)
                for channel, (value, unit) in self.fixture.items()}
