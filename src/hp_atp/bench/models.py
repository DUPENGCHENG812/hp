"""Phase 3J device bench models and capabilities."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class DeviceKind(StrEnum):
    SA_FAN = "sa_fan"
    EA_FAN = "ea_fan"
    LOGGER = "logger"
    METER = "meter"
    PBOARD = "pboard"
    FLOW = "flow"
    COMPRESSOR = "compressor"
    EEV = "eev"
    VALVE = "valve"
    RELAY = "relay"


class BenchState(StrEnum):
    UNCONFIGURED = "unconfigured"
    UNSUPPORTED = "unsupported"
    PROTOCOL_MISSING = "protocol_missing"
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    IDENTIFIED = "identified"
    COMMUNICATION_ERROR = "communication_error"
    INVALID = "invalid"
    SIMULATION_ONLY = "simulation_only"
    RUNNING = "running"
    FAULT = "fault"


class SimFault(StrEnum):
    NONE = "none"
    DELAY = "delay"
    TIMEOUT = "timeout"
    DISCONNECT = "disconnect"
    FREEZE = "freeze"
    DEVIATION = "deviation"
    FAULT = "fault"


@dataclass(frozen=True, slots=True)
class DeviceCapability:
    simulation: bool = True
    read_once: bool = False
    continuous: bool = False
    write: bool = False
    identify: bool = False
    protocol: str = ""


@dataclass(frozen=True, slots=True)
class BenchDevice:
    kind: DeviceKind
    name: str
    model: str
    transport: str
    capability: DeviceCapability
    note: str = ""


@dataclass(frozen=True, slots=True)
class FanReading:
    target_rpm: float | None = None
    sent_rpm: float | None = None
    acknowledged: bool = False
    feedback_rpm: float | None = None
    airflow_m3h: float | None = None
    response_ms: float | None = None
    updated_at: datetime | None = None
    refreshed_at: datetime | None = None
    last_success_at: datetime | None = None
    valid: bool = False
    reason: str = ""
    state: BenchState = BenchState.DISCONNECTED
    source: str = "SIMULATED"
    fault: SimFault = SimFault.NONE
    run_requested: bool = False


@dataclass(frozen=True, slots=True)
class DeviceSnapshot:
    kind: DeviceKind
    state: BenchState
    connected: bool = False
    identified: bool = False
    response_ms: float | None = None
    timeouts: int = 0
    errors: int = 0
    last_error: str = ""
    last_communication: datetime | None = None
    reads: int = 0
    last_valid_at: datetime | None = None
    read_period_s: float = 1.0
    read_interval_s: float | None = None
    continuous: bool = False
    fan: FanReading | None = None
    serial: dict = field(default_factory=dict)
    note: str = ""


@dataclass(frozen=True, slots=True)
class LogEntry:
    timestamp: datetime
    kind: DeviceKind
    direction: str
    text: str
    detail: str = ""
    error: bool = False


@dataclass(frozen=True, slots=True)
class SessionInfo:
    session_id: str
    started_at: datetime
    device: DeviceKind
    mode: str = "SIMULATION"
    note: str = ""


FAN_DEVICES = (DeviceKind.SA_FAN, DeviceKind.EA_FAN)
SIMULATED_READONLY = (DeviceKind.LOGGER, DeviceKind.METER, DeviceKind.FLOW, DeviceKind.PBOARD)
RESERVED_ACTUATORS = (DeviceKind.COMPRESSOR, DeviceKind.EEV, DeviceKind.VALVE, DeviceKind.RELAY)
