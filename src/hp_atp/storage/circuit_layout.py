"""Editable schematic and read-only sensor source assignments."""

from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path
from uuid import uuid4

from hp_atp.core.config_manager import ConfigError, backup_invalid_file, write_json
from hp_atp.models.circuit_analysis import CircuitAnalysis

COMPONENTS = (
    "compressor", "exchanger", "eev", "evaporator", "accumulator", "valve",
    "circuit_receiver", "circuit_filter", "circuit_pump", "circuit_separator", "circuit_junction",
    "circuit_component",
)
LINES = ("pipe", "high", "low", "tap")
AIR_SENSORS = ("air_temperature", "air_humidity", "air_flow", "air_speed")
TAP_SENSORS = ("sensor", "pressure_sensor", "temperature_sensor", *AIR_SENSORS)
INSTRUMENTS = (*TAP_SENSORS, "flow_meter")


@dataclass(frozen=True, slots=True)
class SensorBinding:
    display_channel: str = ""
    source: str = ""
    board_id: str = ""
    input_channel: str = ""
    input_unit: str = ""
    scale: float = 1.0
    offset: float = 0.0
    measurement_id: str = ""

    def __post_init__(self) -> None:
        if self.source not in ("", "logger", "board", "meter") or not all(
            isinstance(value, str) and len(value) <= 80
            for value in (self.display_channel, self.board_id, self.input_channel, self.input_unit, self.measurement_id)
        ):
            raise ConfigError("circuit_invalid")
        if self.board_id and self.source != "board":
            raise ConfigError("circuit_invalid")
        if not all(type(value) in (int, float) and isfinite(value) for value in (self.scale, self.offset)) or self.scale == 0:
            raise ConfigError("circuit_invalid")


@dataclass(frozen=True, slots=True)
class CircuitNode:
    id: str
    kind: str
    x: float
    y: float
    name: str = ""
    sensor: SensorBinding | None = None

    def __post_init__(self) -> None:
        if (not isinstance(self.id, str) or not self.id
                or self.kind not in (*COMPONENTS, *INSTRUMENTS)
                or not isinstance(self.name, str) or len(self.name) > 64
                or not all(type(value) in (int, float) and isfinite(value) and abs(value) <= 1e6
                           for value in (self.x, self.y))
                or (not isinstance(self.sensor, SensorBinding) if self.kind in INSTRUMENTS else self.sensor is not None)):
            raise ConfigError("circuit_invalid")
        if self.kind == "flow_meter" and self.sensor.source != "logger":
            raise ConfigError("circuit_invalid")


@dataclass(frozen=True, slots=True)
class CircuitLink:
    start: str
    end: str
    kind: str = "pipe"


@dataclass(frozen=True, slots=True)
class CircuitLayout:
    nodes: tuple[CircuitNode, ...]
    links: tuple[CircuitLink, ...]
    schema_version: int = 1

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ConfigError("circuit_version")
        by_id = {node.id: node for node in self.nodes}
        if len(by_id) != len(self.nodes):
            raise ConfigError("circuit_invalid")
        connections = set()
        for link in self.links:
            if (not isinstance(link.start, str) or not isinstance(link.end, str)
                    or link.start not in by_id or link.end not in by_id or link.start == link.end
                    or link.kind not in LINES):
                raise ConfigError("circuit_invalid_link")
            sensors = sum(by_id[endpoint].kind in TAP_SENSORS for endpoint in (link.start, link.end))
            ends = frozenset((link.start, link.end))
            if ends in connections or sensors != (1 if link.kind == "tap" else 0):
                raise ConfigError("circuit_invalid_link")
            connections.add(ends)

    @classmethod
    def template(cls):
        return cls(
            (
                CircuitNode("compressor", "compressor", 155, 125),
                CircuitNode("rejector", "exchanger", 675, 125),
                CircuitNode("expansion", "eev", 675, 320),
                CircuitNode("evaporator", "evaporator", 155, 320),
            ),
            (
                CircuitLink("compressor", "rejector", "high"), CircuitLink("rejector", "expansion", "high"),
                CircuitLink("expansion", "evaporator", "low"), CircuitLink("evaporator", "compressor", "low"),
            ),
        )

    @classmethod
    def from_json(cls, content: str):
        try:
            document = json.loads(content)
            nodes = []
            for entry in document["nodes"]:
                fields = dict(entry)
                sensor = fields.pop("sensor", None)
                nodes.append(CircuitNode(**fields, sensor=SensorBinding(**sensor) if sensor is not None else None))
            return cls(tuple(nodes), tuple(CircuitLink(**entry) for entry in document["links"]),
                       document["schema_version"])
        except ConfigError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError("circuit_invalid") from exc


class CircuitStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self):
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return CircuitLibrary()
        except (OSError, ValueError) as exc:
            raise ConfigError(f"{self.path}: {exc}") from exc
        try:
            layouts = tuple(
                SavedCircuit(entry["id"], entry["name"], CircuitLayout.from_json(json.dumps(entry["layout"])),
                             CircuitAnalysis.from_dict(entry.get("analysis", {})))
                for entry in document["circuits"]
            )
            return CircuitLibrary(layouts, document["default_id"], document["schema_version"])
        except (KeyError, TypeError) as exc:
            raise ConfigError("circuit_invalid") from exc

    def save(self, library) -> None:
        write_json(self.path, asdict(library))

    def reset_to_template(self):
        """Replace an unreadable library with the packaged basic circuit."""
        backup_invalid_file(self.path)
        diagram = SavedCircuit(uuid4().hex, "Default", CircuitLayout.template())
        self.save(CircuitLibrary((diagram,), diagram.id))
        return diagram


@dataclass(frozen=True, slots=True)
class SavedCircuit:
    id: str
    name: str
    layout: CircuitLayout
    analysis: CircuitAnalysis = CircuitAnalysis()

    def __post_init__(self) -> None:
        if (not isinstance(self.id, str) or not self.id or not isinstance(self.name, str)
                or not self.name.strip() or len(self.name) > 80):
            raise ConfigError("circuit_name_required")
        if not any(link.kind != "tap" for link in self.layout.links):
            raise ConfigError("circuit_pipe_required")
        for node in self.layout.nodes:
            if node.kind == "flow_meter":
                incoming = sum(link.end == node.id and link.kind != "tap" for link in self.layout.links)
                outgoing = sum(link.start == node.id and link.kind != "tap" for link in self.layout.links)
                if (incoming, outgoing) != (1, 1):
                    raise ConfigError("circuit_flow_inline")


@dataclass(frozen=True, slots=True)
class CircuitLibrary:
    circuits: tuple[SavedCircuit, ...] = ()
    default_id: str = ""
    schema_version: int = 1

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ConfigError("circuit_version")
        ids = {diagram.id for diagram in self.circuits}
        names = {diagram.name.strip().casefold() for diagram in self.circuits}
        if len(ids) != len(self.circuits) or (self.default_id not in ids if ids else self.default_id != ""):
            raise ConfigError("circuit_invalid")
        if len(names) != len(self.circuits):
            raise ConfigError("circuit_duplicate_name")

    @property
    def active(self) -> SavedCircuit | None:
        return next((diagram for diagram in self.circuits if diagram.id == self.default_id), None)

    def put(self, diagram: SavedCircuit):
        exists = any(existing.id == diagram.id for existing in self.circuits)
        entries = tuple(diagram if existing.id == diagram.id else existing for existing in self.circuits)
        if not exists:
            entries = (*entries, diagram)
        return CircuitLibrary(entries, self.default_id or diagram.id)

    def bind_active(self, sensor_id: str, binding: SensorBinding):
        from dataclasses import replace

        diagram = self.active
        if diagram is None or not any(node.id == sensor_id and node.sensor for node in diagram.layout.nodes):
            raise ConfigError("analysis_sensor_missing")
        nodes = tuple(replace(node, sensor=binding) if node.id == sensor_id else node for node in diagram.layout.nodes)
        return self.put(replace(diagram, layout=replace(diagram.layout, nodes=nodes)))
