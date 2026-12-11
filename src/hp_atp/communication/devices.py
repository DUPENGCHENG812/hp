"""Thread-safe device status and latest-value exchange across acquisition workers."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from threading import Lock


class LinkState(StrEnum):
    UNCONFIGURED = "unconfigured"
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECEIVING = "receiving"
    TIMEOUT = "timeout"
    ERROR = "error"
    RECONNECTING = "reconnecting"


@dataclass(frozen=True, slots=True)
class DeviceSample:
    value: float | None
    unit: str
    received_at: datetime
    expires_in: float
    measured_at: datetime | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class LoggerFault:
    observed_at: datetime
    reason: str
    stage: str
    channel: str | None


@dataclass(frozen=True, slots=True)
class DeviceSnapshot:
    state: LinkState
    revision: int
    values: tuple[tuple[str, DeviceSample], ...] = ()
    timeouts: int = 0
    reconnects: int = 0
    response_ms: float | None = None
    sweep_ms: float | None = None
    update_ms: tuple[tuple[str, float], ...] = ()
    error: str | None = None
    last_fault: LoggerFault | None = None


class DeviceManager:
    """Acquisition workers publish snapshots. Consumers cannot mutate the cache."""

    def __init__(self):
        self._lock = Lock()
        self._devices: dict[str, DeviceSnapshot] = {}

    def publish(self, key: str, snapshot: DeviceSnapshot):
        with self._lock:
            self._devices[key] = snapshot

    def configure_passive(self, profiles):
        """Register planned endpoints without treating a profile as a live link."""
        endpoints = {f"board:{board.identifier}": bool(board.port) for board in profiles.boards}
        endpoints["meter"] = bool(profiles.meter.host and profiles.meter.port or profiles.meter.resource)
        with self._lock:
            for key in tuple(self._devices):
                if key.startswith("board:") and key not in endpoints:
                    del self._devices[key]
            for key, configured in endpoints.items():
                self._devices[key] = DeviceSnapshot(LinkState.DISCONNECTED if configured else LinkState.UNCONFIGURED, 0)

    def snapshot(self, key: str) -> DeviceSnapshot:
        with self._lock:
            return self._devices.get(key, DeviceSnapshot(LinkState.UNCONFIGURED, 0))

    def all(self):
        with self._lock:
            return dict(self._devices)
