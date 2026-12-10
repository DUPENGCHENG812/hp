"""Persistent measurement definitions, independent of schematic geometry."""

from dataclasses import asdict, dataclass
import json
from types import SimpleNamespace

from hp_atp.core.config_manager import ConfigError, write_json
from hp_atp.models.circuit_analysis import CircuitAnalysis, SENSOR_UNITS
from hp_atp.storage.circuit_layout import SensorBinding


@dataclass(frozen=True, slots=True)
class MeasurementItem:
    id: str
    name: str
    unit: str
    binding: SensorBinding
    group: str = ""
    visible: bool = True
    period: float = 1.0
    display_unit: str = ""
    kind: str = "sensor"

    @property
    def unit_si(self):
        return self.unit

    @property
    def sensor(self):
        return self.binding


class MeasurementRegistry:
    def __init__(self, path, channels, translate, actuators=None):
        self.path = path
        self.channels = channels
        self.defaults = tuple(
            MeasurementItem(key, translate(key), channel.unit_si, SensorBinding(display_channel=key),
                            display_unit=channel.display_unit)
            for key, channel in channels.items()
        )
        self.defaults += tuple(
            MeasurementItem(f"{prefix}_{key}", f"{translate(key)} · {translate(label)}",
                            spec.unit or "1", SensorBinding(display_channel=f"{prefix}_{key}"),
                            visible=False, group=translate("actuators"))
            for key, spec in (actuators or {}).items()
            for prefix, label in (("set", "setpoint"), ("fb", "feedback"))
        )
        self.items = self.defaults
        self.analysis = CircuitAnalysis(displayed_metrics=("sh", "sc", "te", "tc"))

    def load(self, legacy=()):
        if self.path.exists():
            self.read(self.path)
            return
        items = {item.id: item for item in self.defaults}
        for diagram in legacy:
            for node in diagram.layout.nodes:
                if node.sensor is None or node.sensor.measurement_id:
                    continue
                if node.id in items and (items[node.id].binding.source or not node.sensor.source):
                    continue
                channel = self.channels.get(node.sensor.display_channel)
                unit = SENSOR_UNITS.get(node.kind) or (channel.unit_si if channel else "")
                items[node.id] = MeasurementItem(
                    node.id, node.name or (next((item.name for item in self.defaults
                                                       if item.id == node.sensor.display_channel), node.id)), unit, node.sensor, kind=node.kind,
                    display_unit=channel.display_unit if channel else unit,
                )
        self.items = tuple(items.values())
        if legacy:
            self.analysis = legacy[0].analysis
        self.save()

    def save(self, path=None):
        write_json(path or self.path, {
            "version": 1, "items": [asdict(item) for item in self.items],
            "analysis": asdict(self.analysis),
        })

    def read(self, path):
        document = json.loads(path.read_text(encoding="utf-8"))
        if document["version"] != 1:
            raise ConfigError("circuit_version")
        items = tuple(MeasurementItem(**{**row, "binding": SensorBinding(**row["binding"])})
                      for row in document["items"])
        if len({item.id for item in items}) != len(items):
            raise ConfigError("circuit_invalid")
        analysis = CircuitAnalysis.from_dict(document["analysis"])
        self.items, self.analysis = items, analysis

    def set_item(self, item):
        if (not item.id or len(item.id) > 80 or not item.name or len(item.name) > 64
                or not item.unit or type(item.visible) is not bool or not 0.1 <= item.period <= 3600):
            raise ConfigError("circuit_invalid")
        from hp_atp.acquisition.circuit_readings import UNITS

        binding = item.binding
        if item.display_unit and UNITS.get(item.display_unit, (item.display_unit,))[0] != item.unit:
            raise ConfigError("analysis_units_invalid")
        if binding.source:
            expected = UNITS.get(binding.input_unit, (binding.input_unit,))[0]
            if expected != item.unit and (binding.input_unit in UNITS or (binding.scale, binding.offset) == (1, 0)):
                raise ConfigError("analysis_units_invalid")
            address = binding.source, binding.board_id, binding.input_channel
            if not binding.input_channel or not binding.input_unit:
                raise ConfigError("circuit_invalid")
            if any((old.binding.source, old.binding.board_id, old.binding.input_channel) == address
                   for old in self.items if old.id != item.id):
                raise ConfigError("circuit_duplicate_binding")
        by_id = {old.id: old for old in self.items}
        by_id[item.id] = item
        self.items = tuple(by_id.values())

    def view(self, visible=False):
        """Expose the definitions to existing formula and measurement presenters."""
        return SimpleNamespace(layout=SimpleNamespace(
            nodes=tuple(item for item in self.items if item.visible or not visible),
        ), analysis=self.analysis)
