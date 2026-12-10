"""Versioned connection profiles kept apart from the simulation session."""

from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from hp_atp.core.config_manager import ConfigError, backup_invalid_file, write_json
from hp_atp.models.signal_conversion import Conversion

DATA_BITS = (5, 6, 7, 8)
PARITIES = ("N", "E", "O", "M", "S")
STOP_BITS = (1.0, 1.5, 2.0)
FLOW_CONTROLS = ("none", "rtscts", "xonxoff")
LOGGER_PROTOCOLS = {"tcp": ("hioki", "logger_utility"), "usb": ("hioki",)}
METER_PROTOCOLS = {"tcp": ("modbus_tcp", "vxi11"), "usb": ("tmctl",), "gpib": ("tmctl",)}
TCP_PORTS = {"hioki": 8802, "logger_utility": 8800, "modbus_tcp": 502, "vxi11": 11024}


def _text(value, max_length: int = 255) -> bool:
    return isinstance(value, str) and len(value) <= max_length and not any(ord(char) < 32 for char in value)


def _integer(value, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


@dataclass(frozen=True, slots=True)
class BoardProfile:
    name: str
    port: str = ""
    baudrate: int = 9600
    bytesize: int = 8
    parity: str = "N"
    stopbits: float = 1.0
    flow_control: str = "none"
    timeout_ms: int = 2000
    protocol_reference: str = ""
    identifier: str = ""

    def __post_init__(self) -> None:
        if not _text(self.name, 80) or not self.name.strip():
            raise ConfigError("device_board_name_required")
        if not _text(self.identifier, 80):
            raise ConfigError("device_invalid_profile")
        if not self.identifier:
            object.__setattr__(self, "identifier", uuid5(NAMESPACE_URL, f"hp-atp:board:{self.name.casefold()}").hex)
        if not _text(self.port) or not _text(self.protocol_reference):
            raise ConfigError("device_invalid_profile")
        if not (_integer(self.baudrate, 50, 4_000_000) and type(self.bytesize) is int
                and self.bytesize in DATA_BITS and self.parity in PARITIES
                and type(self.stopbits) in (float, int) and self.stopbits in STOP_BITS
                and self.flow_control in FLOW_CONTROLS and _integer(self.timeout_ms, 100, 30_000)):
            raise ConfigError("device_invalid_serial")


@dataclass(frozen=True, slots=True)
class InstrumentProfile:
    transport: str
    protocol: str
    host: str = ""
    port: int = 0
    timeout_ms: int = 2000
    resource: str = ""
    unit_id: int = 255
    delimiter: str = "crlf"

    def __post_init__(self) -> None:
        if not all(_text(field) for field in (self.transport, self.protocol, self.host, self.resource)):
            raise ConfigError("device_invalid_profile")
        if (any(char.isspace() or char in "/\\[]@" for char in self.host)
                or not _integer(self.port, 0, 65535) or not _integer(self.timeout_ms, 100, 30_000)
                or not _integer(self.unit_id, 0, 255) or self.delimiter not in ("lf", "crlf")):
            raise ConfigError("device_invalid_network")

    def validate_for(self, protocols: dict[str, tuple[str, ...]]) -> None:
        if self.protocol not in protocols.get(self.transport, ()):
            raise ConfigError("device_invalid_profile")

    def require_tcp_endpoint(self) -> None:
        if self.transport != "tcp" or not self.host or not self.port:
            raise ConfigError("device_endpoint_required")


@dataclass(frozen=True, slots=True)
class AnalogProfile:
    channel: str = ""
    low_v: float = 1.0
    high_v: float = 5.0
    low_flow: float | None = None
    high_flow: float | None = None
    unit: str = ""

    def __post_init__(self) -> None:
        if not _text(self.channel, 80) or self.unit not in ("", "kg/h", "kg/min", "kg/s"):
            raise ConfigError("device_invalid_analog")
        if not (type(self.low_v) in (float, int) and type(self.high_v) in (float, int)
                and isfinite(self.low_v) and isfinite(self.high_v) and self.low_v < self.high_v):
            raise ConfigError("device_invalid_analog")
        for endpoint in (self.low_flow, self.high_flow):
            if endpoint is not None and (type(endpoint) not in (float, int) or not isfinite(endpoint)):
                raise ConfigError("device_invalid_analog")
        if self.low_flow is not None and self.high_flow is not None and self.low_flow == self.high_flow:
            raise ConfigError("device_invalid_analog")

    def scale_voltage(self, voltage_v: float) -> float:
        if not self.channel or not self.unit or self.low_flow is None or self.high_flow is None:
            raise ConfigError("device_analog_mapping_required")
        return Conversion("V", self.unit, self.low_v, self.high_v, self.low_flow, self.high_flow).convert(voltage_v, "V")


@dataclass(frozen=True, slots=True)
class ConnectionProfiles:
    boards: tuple[BoardProfile, ...] = (BoardProfile("P1"),)
    logger: InstrumentProfile = InstrumentProfile("tcp", "hioki", port=8802)
    meter: InstrumentProfile = InstrumentProfile("tcp", "modbus_tcp", port=502)
    flow: AnalogProfile = AnalogProfile()
    schema_version: int = 1

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ConfigError("device_profile_version")
        if len({board.name.casefold() for board in self.boards}) != len(self.boards):
            raise ConfigError("device_duplicate_board")
        if len({board.identifier for board in self.boards}) != len(self.boards):
            raise ConfigError("device_invalid_profile")
        self.logger.validate_for(LOGGER_PROTOCOLS)
        self.meter.validate_for(METER_PROTOCOLS)


class ConnectionProfileStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> ConnectionProfiles:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return ConnectionProfiles()
        except (OSError, ValueError) as exc:
            raise ConfigError(f"{self.path}: {exc}") from exc
        try:
            if not isinstance(document, dict) or not isinstance(document.get("boards"), list):
                raise TypeError("Expected a connection-profile object containing a list of boards")
            return ConnectionProfiles(
                boards=tuple(BoardProfile(**board) for board in document["boards"]),
                logger=InstrumentProfile(**document["logger"]),
                meter=InstrumentProfile(**document["meter"]),
                flow=AnalogProfile(**document["flow"]),
                schema_version=document["schema_version"],
            )
        except (KeyError, TypeError) as exc:
            raise ConfigError(f"{self.path}: {exc}") from exc

    def save(self, settings: ConnectionProfiles) -> None:
        write_json(self.path, asdict(settings))

    def reset(self) -> ConnectionProfiles:
        """Preserve an invalid profile file and write the packaged defaults."""
        backup_invalid_file(self.path)
        settings = ConnectionProfiles()
        self.save(settings)
        return settings
