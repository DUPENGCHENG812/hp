"""Persistent measurement definitions, independent of schematic geometry."""

from dataclasses import asdict, dataclass, replace
import json
from math import isfinite
from types import SimpleNamespace

from hp_atp.acquisition.airflow import AIRFLOW_CHANNELS, OUTPUT_UNIT, RETIRED_AIRFLOW_CHANNELS, SI_UNIT
from hp_atp.core.config_manager import ConfigError, write_json
from hp_atp.core.control_inputs import CONTROL_UNITS, DEFAULT_CONTROL_INPUTS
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
                            group=translate("home_actuators"))
            for key, spec in (actuators or {}).items()
            for prefix, label in (("set", "setpoint"), ("sent", "command"), ("fb", "feedback"))
        )
        self.defaults += tuple(
            MeasurementItem(key, translate(key), SI_UNIT, SensorBinding(display_channel=key),
                            group=translate("home_actuators"), display_unit=OUTPUT_UNIT, kind="fan_airflow")
            for key in AIRFLOW_CHANNELS.values()
        )
        self.control_inputs = DEFAULT_CONTROL_INPUTS.copy()
        self.items = self.defaults
        self.analysis = CircuitAnalysis(displayed_metrics=("sh", "sc", "te", "tc"))

    def load(self, legacy=()):
        if self.path.exists():
            self.read(self.path, upgrade=True)
            return
        items = {item.id: item for item in self.defaults}
        for diagram in legacy:
            for node in diagram.layout.nodes:
                if (node.sensor is None or node.sensor.measurement_id
                        or node.id in RETIRED_AIRFLOW_CHANNELS or node.sensor.display_channel in RETIRED_AIRFLOW_CHANNELS):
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
        self.items, self.control_inputs = self.migrate(tuple(items.values()))
        if legacy:
            self.analysis = legacy[0].analysis
        self.save()

    def save(self, path=None):
        write_json(path or self.path, {
            "version": 2, "control_inputs": self.control_inputs, "items": [asdict(item) for item in self.items],
            "analysis": asdict(self.analysis),
        })

    def read(self, path, *, upgrade=False):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            version = document["version"]
            if type(version) is not int or version not in (1, 2):
                raise ConfigError("circuit_version")
            items = tuple(MeasurementItem(**{**row, "binding": SensorBinding(**row["binding"])})
                          for row in document["items"]
                          if row["id"] not in RETIRED_AIRFLOW_CHANNELS
                          and row["binding"].get("display_channel") not in RETIRED_AIRFLOW_CHANNELS)
            analysis = CircuitAnalysis.from_dict(document["analysis"])
            if len({item.id for item in items}) != len(items):
                raise ConfigError("circuit_invalid")
            if version == 1 and upgrade:
                items, mapping = self.migrate(items)
            elif version == 1:
                mapping = DEFAULT_CONTROL_INPUTS.copy()
                ids = {item.id for item in items}
                items += tuple(item for item in self.defaults if item.id not in ids)
            else:
                mapping = document["control_inputs"]
            ids = {item.id for item in items}
            items += tuple(item for item in self.defaults if item.id not in ids
                           and (upgrade or item.id in AIRFLOW_CHANNELS.values()))
            self.replace_items(items, mapping)
        except (KeyError, TypeError, AttributeError) as exc:
            raise ConfigError("circuit_invalid") from exc
        self.analysis = analysis

    def migrate(self, items):
        # Retain old IDs (formula and schematic references), but bind each physical input once.
        # Conflicting legacy bindings are left unbound. An ambiguous critical role requires review.
        default_items = {item.id: item for item in self.defaults}
        all_items = {item.id: item for item in items}
        counts = {}
        roles = {role: [] for role in CONTROL_UNITS}
        for item in items:
            binding = item.binding
            if binding.source and binding.input_channel:
                address = (binding.source, binding.board_id, binding.input_channel)
                counts[address] = counts.get(address, 0) + 1
                if binding.display_channel in roles:
                    roles[binding.display_channel].append(item.id)
        mapping = DEFAULT_CONTROL_INPUTS.copy()
        for role, candidates in roles.items():
            if candidates:
                mapping[role] = candidates[0] if len(candidates) == 1 else ""
        for key, item in tuple(all_items.items()):
            binding = item.binding
            address = (binding.source, binding.board_id, binding.input_channel)
            if binding.source and (counts.get(address, 0) != 1 or not binding.input_unit):
                all_items[key] = replace(item, visible=False, binding=SensorBinding(display_channel=binding.display_channel))
                for role, selected in mapping.items():
                    if selected == key:
                        mapping[role] = ""
            if not item.unit:
                all_items[key] = replace(all_items[key], unit="1", display_unit="")
            try:
                self.validate_item(all_items[key])
            except ConfigError:
                all_items[key] = replace(all_items[key], display_unit="",
                                         binding=SensorBinding(display_channel=binding.display_channel))
                for role, selected in mapping.items():
                    if selected == key:
                        mapping[role] = ""
        for role, key in tuple(mapping.items()):
            if key in all_items and all_items[key].unit != CONTROL_UNITS[role]:
                mapping[role] = ""
        return tuple({**default_items, **all_items}.values()), mapping

    @staticmethod
    def validate_item(item):
        from hp_atp.acquisition.circuit_readings import GAUGE_SCALES, UNITS

        if (not all(isinstance(value, str) for value in
                    (item.id, item.name, item.unit, item.display_unit, item.group, item.kind))
                or not item.id.strip() or len(item.id) > 80 or not item.name.strip() or len(item.name) > 64
                or not item.unit.strip() or type(item.visible) is not bool
                or type(item.period) not in (int, float) or not isfinite(item.period)
                or not 0.1 <= item.period <= 3600):
            raise ConfigError("circuit_invalid")
        binding = item.binding
        if item.id in RETIRED_AIRFLOW_CHANNELS:
            raise ConfigError("airflow_derived_only")
        if item.id in AIRFLOW_CHANNELS.values() and (
            item.unit != SI_UNIT or binding.source or binding.display_channel != item.id
        ):
            raise ConfigError("airflow_derived_only")
        if item.display_unit and UNITS.get(item.display_unit, (item.display_unit,))[0] != item.unit:
            raise ConfigError("analysis_units_invalid")
        if binding.source:
            if not binding.input_channel.strip() or not binding.input_unit.strip():
                raise ConfigError("circuit_invalid")
            if binding.source == "board" and not binding.board_id.strip():
                raise ConfigError("circuit_invalid")
            if binding.input_unit in GAUGE_SCALES:
                if item.unit != "Pa" or binding.scale != GAUGE_SCALES[binding.input_unit] or binding.offset <= 0:
                    raise ConfigError("gauge_reference_required")
            elif UNITS.get(binding.input_unit, (binding.input_unit,))[0] != item.unit and (
                binding.input_unit in UNITS or (binding.scale, binding.offset) == (1, 0)
            ):
                raise ConfigError("analysis_units_invalid")

    def replace_items(self, items, mapping):
        by_id = {}
        addresses = set()
        for item in items:
            self.validate_item(item)
            if item.id in by_id:
                raise ConfigError("circuit_invalid")
            by_id[item.id] = item
            binding = item.binding
            if binding.source:
                address = (binding.source, binding.board_id, binding.input_channel)
                if address in addresses:
                    raise ConfigError("circuit_duplicate_binding")
                addresses.add(address)
        if not isinstance(mapping, dict) or set(mapping) != set(CONTROL_UNITS):
            raise ConfigError("control_role_invalid")
        assigned = set()
        for role, key in mapping.items():
            if not isinstance(key, str):
                raise ConfigError("control_role_invalid")
            if not key or (role == "sh" and key == "metric:sh"):
                continue
            if key in assigned:
                raise ConfigError("control_role_duplicate")
            if key not in by_id or by_id[key].unit != CONTROL_UNITS[role]:
                raise ConfigError("control_role_invalid")
            assigned.add(key)
        self.items, self.control_inputs = tuple(items), mapping.copy()

    def set_item(self, item):
        by_id = {old.id: old for old in self.items}
        by_id[item.id] = item
        self.replace_items(tuple(by_id.values()), self.control_inputs)

    def view(self, visible=False):
        """Expose the definitions to existing formula and measurement presenters."""
        return SimpleNamespace(layout=SimpleNamespace(
            nodes=tuple(item for item in self.items if item.visible or not visible),
        ), analysis=self.analysis, control_inputs=self.control_inputs.copy())
